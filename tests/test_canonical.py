import unittest

from GsMiaoSync.canonical import Credential, digest, parse_cookie
from GsMiaoSync.engine import choose_sk_source


class CanonicalTests(unittest.TestCase):
    def test_parse_ignores_malformed_duplicates_and_preserves_equals(self):
        raw = " ltuid=42; broken; cookie_token_v2=v2_a==b; ltuid=99;;"
        self.assertEqual(parse_cookie(raw), {"ltuid": "42", "cookie_token_v2": "v2_a==b"})

    def test_v2_alias_serialization_and_v1_fallback(self):
        c = Credential("42", ck_fields={"ltuid": "42", "cookie_token_v2": "v2_a==b", "cookie_token": "old", "account_mid_v2": "mid", "ltoken_v2": "lt"})
        self.assertEqual(c.semantic()["cookie_token"], "v2_a==b")
        self.assertIn("cookie_token_v2=v2_a==b", c.miao_cookie())
        self.assertIn("cookie_token_v2=v2_a==b", c.gscore_cookie())
        self.assertNotIn("old", c.miao_cookie())

    def test_redaction_never_contains_secret(self):
        secret = "v2_do_not_leak"
        c = Credential("42", ck_fields={"ltuid": "42", "cookie_token_v2": secret}, sk_fields={"stuid": "42", "stoken": secret})
        text = repr(c.redacted()) + repr(c.fingerprint())
        self.assertNotIn(secret, text)
        self.assertEqual(len(c.fingerprint()["cookie_token"]), len(digest("x")))

    def test_sk_is_account_scoped_without_uid_field(self):
        c = Credential("42", ck_fields={"ltuid": "42"}, sk_fields={"stuid": "42", "stoken": "skt", "mid": "m"})
        self.assertEqual(c.gscore_stoken(), "stuid=42;stoken=skt;mid=m")
        self.assertEqual(c.account_id, "42")

    def test_sk_health_selection(self):
        self.assertEqual(choose_sk_source(True, False), "gscore")
        self.assertEqual(choose_sk_source(False, True), "miao")
        self.assertEqual(choose_sk_source(True, True), None)
        self.assertEqual(choose_sk_source(False, False), None)
        self.assertEqual(choose_sk_source(None, True), None)
        self.assertEqual(choose_sk_source(None, False), None)
        self.assertEqual(choose_sk_source(True, None), None)


if __name__ == "__main__":
    unittest.main()
