import json
import sqlite3
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import yaml

from GsMiaoSync.adapters import GsCoreAdapter, MiaoAdapter
from GsMiaoSync.engine import apply_gscore_to_miao, build_plan
from GsMiaoSync.storage import plan_id
from GsMiaoSync.consumer import process_once


def gs_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
    create table gsuser(id integer primary key autoincrement,bot_id text not null,user_id text not null,cookie text not null,stoken text,mys_id text,uid text,sr_uid text,zzz_uid text,device_id text,status text,push_switch text not null,sign_switch text not null,sr_sign_switch text not null,zzz_sign_switch text not null,sr_push_switch text not null,zzz_push_switch text not null,bbs_switch text not null,draw_switch text not null);
    create table gsbind(id integer primary key autoincrement,bot_id text not null,user_id text not null,group_id text,uid text,sr_uid text,zzz_uid text,mys_id text);
    create table gsuid(id integer primary key autoincrement,main_uid text,game_name text,uid_1 text,uid_2 text,uid_3 text,uid_4 text);
    """)
    return c


def miao_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
    create table Users(id text primary key,type text,name text,face text,ltuids text,games text,data text,createdAt text,updatedAt text);
    create table MysUsers(ltuid integer primary key,type text,ck text,device text,uids text,createdAt text,updatedAt text);
    """)
    return c


class IntegrationTests(unittest.TestCase):
    def test_plan_id_ignores_wall_clock(self):
        a = {"generated_at": "1", "actions": [{"kind": "x"}], "warnings": []}
        b = {"generated_at": "2", "actions": [{"kind": "x"}], "warnings": ["different display warning"]}
        self.assertEqual(plan_id(a), plan_id(b))

    def test_round_trip_is_idempotent_and_reads_gs_uid_column(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); gp, mp, sk = t/"g.db", t/"m.db", t/"yaml"; sk.mkdir()
            g = gs_db(gp); m = miao_db(mp)
            ck = "ltuid=42;account_mid_v2=mid;cookie_token_v2=v2_cookie;ltoken_v2=v2_lt"
            g.execute("insert into gsuser(bot_id,user_id,cookie,stoken,mys_id,uid,push_switch,sign_switch,sr_sign_switch,zzz_sign_switch,sr_push_switch,zzz_push_switch,bbs_switch,draw_switch) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("onebot","123456789",ck,"stuid=42;stoken=v2_sk;mid=mid","42","100000001","off","off","off","off","off","off","off","off"))
            g.execute("insert into gsbind(bot_id,user_id,uid) values('onebot','123456789','100000001')"); g.commit(); g.close(); m.close()
            before = GsCoreAdapter(gp).snapshot(); self.assertEqual(before["123456789"].primary["gs"], "100000001")
            plan = build_plan(before, MiaoAdapter(mp, sk).snapshot()); self.assertTrue(plan.changes)
            counts = apply_gscore_to_miao(before, mp, sk, plan); self.assertGreater(counts["credentials"], 0)
            after = GsCoreAdapter(gp).snapshot(); ma = MiaoAdapter(mp, sk); m2 = ma.snapshot(); again = build_plan(after, m2, ma.warnings)
            self.assertFalse([a for a in again.actions if a.kind not in {"conflict"}])

    def test_multi_ltuid_yaml_updates_only_matching_account(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); gp, mp, sk = t/"g.db", t/"m.db", t/"yaml"; sk.mkdir()
            g = gs_db(gp); m = miao_db(mp)
            ck42="ltuid=42;cookie_token_v2=v2_c42;account_mid_v2=m42"
            g.execute("insert into gsuser(bot_id,user_id,cookie,stoken,mys_id,uid,push_switch,sign_switch,sr_sign_switch,zzz_sign_switch,sr_push_switch,zzz_push_switch,bbs_switch,draw_switch) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("onebot","123456789",ck42,"stuid=42;stoken=new42;mid=m42","42","100000001","off","off","off","off","off","off","off","off")); g.commit(); g.close()
            g=sqlite3.connect(gp); g.execute("insert into gsuser(bot_id,user_id,cookie,stoken,mys_id,uid,push_switch,sign_switch,sr_sign_switch,zzz_sign_switch,sr_push_switch,zzz_push_switch,bbs_switch,draw_switch) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("onebot","123456789","ltuid=99;cookie_token_v2=v2_c99g;account_mid_v2=m99","stuid=99;stoken=new99;mid=m99","99","100000009","off","off","off","off","off","off","off","off")); g.commit(); g.close()
            m.execute("insert into Users values('123456789','qq','','','42,99','{}','','','')")
            m.execute("insert into MysUsers values(42,'mys',?,'d','{}','','')",("ltuid=42;cookie_token_v2=v2_c42;account_mid_v2=m42",)); m.execute("insert into MysUsers values(99,'mys',?,'d','{}','','')",("ltuid=99;cookie_token_v2=v2_c99;account_mid_v2=m99",)); m.commit(); m.close()
            original99={"stuid":"99","stoken":"old99","ltoken":"lt99","mid":"m99","uid":"9","userId":"123456789"}
            (sk/"123456789.yaml").write_text(yaml.safe_dump({"1":{"stuid":"42","stoken":"old42","ltoken":"lt42","mid":"m42","uid":"1","userId":"123456789"},"9":original99}, allow_unicode=True), encoding="utf-8")
            gs=GsCoreAdapter(gp).snapshot(); ma=MiaoAdapter(mp,sk); miao=ma.snapshot(); self.assertEqual(ma.warnings,[])
            plan=build_plan(gs,miao,ma.warnings,{"123456789:42:gscore":True,"123456789:42:miao":False}); apply_gscore_to_miao(gs,mp,sk,plan)
            data=yaml.safe_load((sk/"123456789.yaml").read_text(encoding="utf-8")); self.assertEqual(data["1"]["stoken"],"new42"); self.assertEqual(data["9"],original99)


class ConsumerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_v2_alias_directive_is_normalized_for_miao(self):
        from GsMiaoSync.canonical import Account, Credential
        from GsMiaoSync.consumer import _directive_for
        from GsMiaoSync.engine import Action
        cred=Credential("42",ck_fields={"ltuid_v2":"42","cookie_token_v2":"v2_c","account_mid_v2":"mid","ltoken_v2":"v2_l"},sk_fields={"stuid_v2":"42","stoken_v2":"v2_s","mid":"mid"})
        a=Account("gscore","123456789",credentials={"42":cred}); a.owned_by_credential={"42":{"gs":{"100000001"}}}
        d=_directive_for(Action("publish_sk_to_miao","miao","123456789",{"ltuid":"42"}),{"123456789":a},"a"*24)
        self.assertEqual(d["sk_fields"],{"stuid":"42","stoken":"v2_s","ltoken":"v2_l","mid":"mid"}); self.assertEqual(d["uids"],{"gs":["100000001"]})

    def test_miao_ck_without_sk_produces_no_phantom_create_actions(self):
        with tempfile.TemporaryDirectory() as td:
            t=Path(td); gp=t/"g.db"; mp=t/"m.db"; sk=t/"yaml"; sk.mkdir(); gs_db(gp).close(); m=miao_db(mp)
            m.execute("insert into Users values('123456789','qq','','','42','{\"gs\":{\"uid\":\"100000001\",\"data\":{}}}','','','')")
            m.execute("insert into MysUsers values(42,'mys',?,'d','{}','','')",("ltuid=42;cookie_token_v2=v2_c;account_mid_v2=mid",)); m.commit(); m.close()
            plan=build_plan(GsCoreAdapter(gp).snapshot(),MiaoAdapter(mp,sk).snapshot())
            self.assertFalse(any(a.kind in {"create_gscore_user","add_binding","set_primary","create_gscore_credential"} for a in plan.actions)); self.assertTrue(any(a.kind=="skip" for a in plan.actions)); self.assertFalse(plan.changes)

    def test_unsupported_target_columns_and_owned_bindings_do_not_create_ghost_actions(self):
        from GsMiaoSync.canonical import Account, Snapshot
        g=Snapshot(bind_games={"gs","sr","zzz"},primary_games={"gs","sr","zzz"})
        m=Snapshot()
        ga=Account("gscore","123456789"); ga.owned["gs"]={"100000001"}
        ma=Account("miao","123456789"); ma.binds["gs"]={"100000001"}; ma.owned["bbb"]={"500000001"}; ma.binds["bbb"]={"500000001"}; ma.primary["bbb"]="500000001"
        g["123456789"]=ga; m["123456789"]=ma
        plan=build_plan(g,m)
        self.assertFalse(any(a.kind=="add_binding" and a.detail.get("uid") in ("100000001","500000001") for a in plan.actions))
        self.assertFalse(any(a.kind=="set_primary" and a.detail.get("game")=="bbb" for a in plan.actions))
        self.assertFalse(plan.changes)

    async def test_miao_login_event_creates_gscore_and_is_archived(self):
        with tempfile.TemporaryDirectory() as td:
            t=Path(td); gp=t/"gs/data/GsData.db"; mp=t/"miao/data/db/data.db"; gp.parent.mkdir(parents=True); mp.parent.mkdir(parents=True)
            gp.write_bytes(b""); g=gs_db(gp); g.close()
            m=miao_db(mp); m.execute("insert into Users values('123456789','qq','','','42','{}','','','')")
            m.execute("insert into MysUsers values(42,'mys',?,'d',?,'','')",("ltuid=42;cookie_token_v2=v2_cookie;account_mid_v2=mid",json.dumps({'gs':['100000001']}))); m.commit(); m.close()
            xy=t/"miao/plugins/xiaoyao-cvs-plugin"; (xy/"apps").mkdir(parents=True); (xy/"index.js").write_text("",encoding="utf-8"); sk=xy/"data/yaml"; sk.mkdir(parents=True)
            (sk/"123456789.yaml").write_text(yaml.safe_dump({'100000001':{'stuid':'42','stoken':'v2_sk','ltoken':'v2_lt','mid':'mid','uid':'100000001'}}),encoding="utf-8")
            evdir=t/"miao/data/gsmiao-sync/events"; evdir.mkdir(parents=True)
            import uuid
            eid=uuid.uuid4().hex
            ev={"event_id":eid,"kind":"mys_login_success","source":"miao","qq":"123456789","ltuid":"42","uid":"100000001","result":"success","at":0,"detail_code":""}; (evdir/(eid+".json")).write_text(json.dumps(ev),encoding="utf-8")
            cfg={"enabled":True,"gsuid_core_dir":str(t/"gs"),"miao_yunzai_dir":str(t/"miao"),"gscore_db":str(gp),"miao_db":str(mp),"xiaoyao_dir":str(xy),"miao_sk_dir":str(sk),"gscore_bot_id":"onebot","event_max_attempts":3}
            with mock.patch("GsMiaoSync.storage.DATA_DIR", t/"runtime"):
                counts=await process_once(cfg)
            self.assertEqual(counts["processed"],1); self.assertEqual(list(evdir.glob("*.json")),[])
            snap=GsCoreAdapter(gp).snapshot(); self.assertIn("123456789",snap); self.assertEqual(snap["123456789"].primary["gs"],"100000001")
            self.assertTrue(any((evdir/"processed").iterdir()))

    async def test_malformed_event_goes_to_retry_not_applied(self):
        with tempfile.TemporaryDirectory() as td:
            t=Path(td); gp=t/"gs/data/GsData.db"; mp=t/"miao/data/db/data.db"; gp.parent.mkdir(parents=True); mp.parent.mkdir(parents=True); gp.write_bytes(b""); gs_db(gp).close(); miao_db(mp).close()
            xy=t/"miao/plugins/xiaoyao-cvs-plugin"; (xy/"apps").mkdir(parents=True); (xy/"index.js").write_text("",encoding="utf-8"); sk=xy/"data/yaml"; sk.mkdir(parents=True)
            evdir=t/"miao/data/gsmiao-sync/events"; evdir.mkdir(parents=True); (evdir/"bad.json").write_text("{not-json",encoding="utf-8")
            cfg={"enabled":True,"gsuid_core_dir":str(t/"gs"),"miao_yunzai_dir":str(t/"miao"),"gscore_db":str(gp),"miao_db":str(mp),"xiaoyao_dir":str(xy),"miao_sk_dir":str(sk),"gscore_bot_id":"onebot","event_max_attempts":3}
            with mock.patch("GsMiaoSync.storage.DATA_DIR", t/"runtime"):
                c=await process_once(cfg)
            self.assertEqual(c["retried"],1); self.assertTrue((evdir/"bad.retry1.json").exists()); self.assertFalse(any((evdir/"processed").glob("*")))


if __name__ == "__main__": unittest.main()
