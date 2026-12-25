import unittest

from GsMiaoSync.canonical import Account, Credential
from GsMiaoSync.events import NativeEvent, classify_refresh_error, plan_for_event, stable_event_id


def accounts(stoken_g="gsk", stoken_m="msk", m=True):
    g = {"123456789": Account("gscore", "123456789", "onebot", credentials={"42": Credential("42", ck_fields={"ltuid": "42", "cookie_token_v2": "gck"}, sk_fields={"stuid": "42", "stoken": stoken_g, "mid": "m"})})}
    mm = {} if not m else {"123456789": Account("miao", "123456789", credentials={"42": Credential("42", ck_fields={"ltuid": "42", "cookie_token_v2": "mck"}, sk_fields={"stuid": "42", "stoken": stoken_m, "mid": "m"})})}
    return g, mm


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_is_scoped_to_one_qq_and_one_ltuid(self):
        g, m = accounts()
        # Same QQ gets a second ltuid conflict; another QQ is also different.
        g["123456789"].credentials["99"] = Credential("99", ck_fields={"ltuid":"99","cookie_token_v2":"gck"}, sk_fields={"stuid":"99","stoken":"g99","mid":"m"})
        m["123456789"].credentials["99"] = Credential("99", ck_fields={"ltuid":"99","cookie_token_v2":"mck"}, sk_fields={"stuid":"99","stoken":"m99","mid":"m"})
        g["987654321"] = Account("gscore", "987654321", credentials={"77":Credential("77", ck_fields={"ltuid":"77","cookie_token_v2":"g"}, sk_fields={"stuid":"77","stoken":"g77","mid":"m"})})
        m["987654321"] = Account("miao", "987654321", credentials={"77":Credential("77", ck_fields={"ltuid":"77","cookie_token_v2":"m"}, sk_fields={"stuid":"77","stoken":"m77","mid":"m"})})
        async def valid(c): return True
        ev = NativeEvent("e"*24, "mys_login_success", "miao", "123456789", "42")
        plan = await plan_for_event(ev, g, m, valid)
        self.assertTrue(all(a.qq == "123456789" for a in plan.actions))
        self.assertFalse(any(a.detail.get("ltuid") not in (None, "42") for a in plan.actions))

    async def test_login_creates_missing_peer_without_validating_fresh_side(self):
        g, m = accounts(m=False); called = []
        async def validator(c): called.append(c); return None
        ev = NativeEvent("a"*24, "mys_login_success", "gscore", "123456789", "42", "100000001")
        plan = await plan_for_event(ev, g, m, validator)
        self.assertTrue(any(a.kind == "create_miao_credential" for a in plan.actions)); self.assertEqual(called, [])

    async def test_new_login_replaces_only_confirmed_invalid_peer(self):
        g, m = accounts(); calls = []
        async def invalid(c): calls.append(c.ltuid); return False
        ev = NativeEvent("b"*24, "mys_login_success", "gscore", "123456789", "42")
        plan = await plan_for_event(ev, g, m, invalid)
        self.assertTrue(any(a.kind == "publish_sk_to_miao" for a in plan.actions)); self.assertEqual(calls, ["42"])

    async def test_both_valid_or_unknown_never_overwrite(self):
        ev = NativeEvent("c"*24, "mys_login_success", "gscore", "123456789", "42")
        for answer in (True, None):
            g, m = accounts()
            async def check(c, value=answer): return value
            plan = await plan_for_event(ev, g, m, check)
            self.assertFalse(any(a.kind.startswith("publish_sk") for a in plan.actions))

    async def test_auth_failed_refresh_pulls_confirmed_valid_peer(self):
        g, m = accounts(); seen = []
        async def check(c): seen.append(c.semantic()["stoken"]); return c.semantic()["stoken"] == "gsk"
        ev = NativeEvent("d"*24, "panel_refresh_auth_failed", "miao", "123456789", "42", result="auth_failed", detail_code="-100")
        plan = await plan_for_event(ev, g, m, check)
        self.assertTrue(any(a.kind == "publish_sk_to_miao" for a in plan.actions)); self.assertEqual(set(seen), {"gsk", "msk"})

    async def test_timeout_and_rate_limit_are_not_auth_failures(self):
        self.assertEqual(classify_refresh_error("timeout"), "other_failed")
        self.assertEqual(classify_refresh_error("too many requests 429"), "other_failed")
        self.assertEqual(classify_refresh_error("retcode=-100 登录失效"), "auth_failed")
        self.assertEqual(stable_event_id("mys_login_success", "gscore", "123456789", "42", "h"), stable_event_id("mys_login_success", "gscore", "123456789", "42", "h"))


if __name__ == "__main__": unittest.main()
