import sys
import types
import unittest
from unittest import mock

from GsMiaoSync import gscore_hooks as hooks
from GsMiaoSync.canonical import Account, Credential


def sample():
    acc=Account("gscore","123456789","onebot")
    acc.credentials={"42":Credential("42",ck_fields={"ltuid":"42","cookie_token_v2":"v2_c"},sk_fields={"stuid":"42","stoken":"v2_s","mid":"m"})}
    acc.owned_by_credential={"42":{"gs":set(),"sr":{"200000001"},"zzz":set()}}
    return acc


class GsCoreHookTests(unittest.IsolatedAsyncioTestCase):
    def test_by_parser_supports_insert_positional_and_keyword_by(self):
        self.assertEqual(hooks._by_from_call(("123456789","onebot"),{"cookie":"x"},"insert_data")["user_id"],"123456789")
        self.assertEqual(hooks._by_from_call((),{"by":{"mys_id":"42"},"cookie":"x"},"update_data_by_xx")["mys_id"],"42")

    async def test_sr_uid_matches_only_owning_credential(self):
        acc=sample(); other=Credential("99",ck_fields={"ltuid":"99","cookie_token_v2":"o"},sk_fields={"stuid":"99"})
        acc.credentials["99"]=other; acc.owned_by_credential["99"]={"sr":{"299999999"}}
        def snap(): return {}, {"123456789":acc}
        with mock.patch.object(hooks,"_snapshot_sync",snap):
            got=await hooks._accounts_for_credential({"user_id":"123456789","sr_uid":"200000001"})
        self.assertEqual([c.ltuid for _,c in got],["42"])

    async def test_panel_auth_exception_is_re_raised_unchanged_and_reported(self):
        acc=sample(); cred=acc.credentials["42"]; original=RuntimeError("retcode=-100 original登录失效")
        class AuthError(Exception): pass
        original=AuthError("retcode=-100 original登录失效")
        mod=types.ModuleType("Fake.GenshinUID.genshinuid_enka.to_data_by_mys")
        async def boom(uid,*a,**k): raise original
        mod.mys_to_data=boom; sys.modules[mod.__name__]=mod; captured=[]
        async def owners(uid): return [(acc,cred)]
        async def emit(*a,**k): captured.append(k)
        try:
            with mock.patch.object(hooks,"_accounts_owning_uid",owners), mock.patch.object(hooks,"_emit",emit):
                self.assertTrue(hooks._install_panel_hook())
                with self.assertRaises(AuthError) as caught: await mod.mys_to_data("100000001")
            self.assertIs(caught.exception,original); self.assertIn("retcode=-100",captured[0]["detail"])
        finally: sys.modules.pop(mod.__name__,None)


if __name__ == "__main__": unittest.main()
