import hashlib
import hmac
import unittest

from webhook_auth import verify_signature, verify_token


class WebhookAuthTests(unittest.TestCase):
    def test_github_signature_accepts_valid_digest(self):
        body = b'{"ref":"refs/heads/master"}'
        digest = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_signature(body, f"sha256={digest}", "secret"))

    def test_github_signature_rejects_missing_or_invalid_values(self):
        self.assertFalse(verify_signature(b"body", "", "secret"))
        self.assertFalse(verify_signature(b"body", "sha256=bad", "secret"))
        self.assertFalse(verify_signature(b"body", "sha256=anything", ""))

    def test_shared_token_rejects_missing_or_invalid_values(self):
        self.assertTrue(verify_token("secret", "secret"))
        self.assertFalse(verify_token("", "secret"))
        self.assertFalse(verify_token("secret", ""))
        self.assertFalse(verify_token("wrong", "secret"))


if __name__ == "__main__":
    unittest.main()
