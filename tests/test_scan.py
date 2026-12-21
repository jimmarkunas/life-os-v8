import unittest

from scripts.scan import allowed_email, rules


class ScanPatternTests(unittest.TestCase):
    def test_secret_patterns(self):
        rule_map = dict(rules()["secrets"])
        samples = {
            "aws_access_key_id": ("AK" + "IA" + "A" * 16, "ordinary identifier"),
            "github_token": (["gh" + prefix + "_" + "A" * 24 for prefix in ("p", "o", "u", "s", "r")] + ["github" + "_pat_" + "A" * 24], "ordinary identifier"),
            "pem_private_key": ("-" * 5 + "BEGIN " + "PRIVATE" + " KEY-----", "BEGIN PUBLIC KEY"),
            "slack_token": ("xox" + "b-" + "A" * 16, "chat message"),
            "openai_style_key": ("sk-" + "A" * 24, "skillful"),
        }
        for name, (bad, clean) in samples.items():
            with self.subTest(pattern=name):
                clean_match = rule_map[name].search(clean)
                if name == "email_address" and clean_match:
                    self.assertTrue(allowed_email(clean_match.group(0)))
                else:
                    self.assertIsNone(clean_match)
                for violation in bad if isinstance(bad, list) else [bad]:
                    self.assertIsNotNone(rule_map[name].search(violation))

    def test_privacy_patterns(self):
        rule_map = dict(rules()["privacy"])
        samples = {
            "email_address": ("person" + "@" + "private" + ".net", "person@example.com"),
            "notion_hex_id": ("a" * 32, "short identifier"),
            "uuid": ("a" * 8 + "-" + "b" * 4 + "-" + "c" * 4 + "-" + "d" * 4 + "-" + "e" * 12, "not a UUID"),
            "absolute_home_path": ("/Users/" + "sample" + "/docs", "relative/docs"),
            "tailscale_ipv4": ("100." + "64.1.2", "192.168.1.2"),
            "phone_number": ("212" + "-555-" + "0123", "call support"),
        }
        for name, (bad, clean) in samples.items():
            with self.subTest(pattern=name):
                match = rule_map[name].search(bad)
                self.assertIsNotNone(match)
                if name == "email_address":
                    self.assertFalse(allowed_email(match.group(0)))
                clean_match = rule_map[name].search(clean)
                if name == "email_address" and clean_match:
                    self.assertTrue(allowed_email(clean_match.group(0)))
                else:
                    self.assertIsNone(clean_match)

    def test_allowed_email_domains(self):
        self.assertTrue(allowed_email("person@example.com"))
        self.assertTrue(allowed_email("person@example.org"))
        self.assertTrue(allowed_email("id@users.noreply.github.com"))


if __name__ == "__main__":
    unittest.main()
