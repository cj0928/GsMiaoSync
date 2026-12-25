import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import yaml

from GsMiaoSync.adapters import GsCoreAdapter, MiaoAdapter
from GsMiaoSync.engine import apply_gscore_to_miao, build_plan
from GsMiaoSync.storage import plan_id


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
            m.execute("insert into Users values('123456789','qq','','','42,99','{}','','','')")
            m.execute("insert into MysUsers values(42,'mys',?,'d','{}','','')",("ltuid=42;cookie_token_v2=v2_c42;account_mid_v2=m42",)); m.execute("insert into MysUsers values(99,'mys',?,'d','{}','','')",("ltuid=99;cookie_token_v2=v2_c99;account_mid_v2=m99",)); m.commit(); m.close()
            original99={"stuid":"99","stoken":"old99","ltoken":"lt99","mid":"m99","uid":"9","userId":"123456789"}
            (sk/"123456789.yaml").write_text(yaml.safe_dump({"1":{"stuid":"42","stoken":"old42","ltoken":"lt42","mid":"m42","uid":"1","userId":"123456789"},"9":original99}, allow_unicode=True), encoding="utf-8")
            gs=GsCoreAdapter(gp).snapshot(); ma=MiaoAdapter(mp,sk); miao=ma.snapshot(); self.assertEqual(ma.warnings,[])
            plan=build_plan(gs,miao,ma.warnings,{"123456789:42:gscore":True,"123456789:42:miao":False}); apply_gscore_to_miao(gs,mp,sk,plan)
            data=yaml.safe_load((sk/"123456789.yaml").read_text(encoding="utf-8")); self.assertEqual(data["1"]["stoken"],"new42"); self.assertEqual(data["9"],original99)


if __name__ == "__main__": unittest.main()
