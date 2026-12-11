import unittest
import tempfile
from pathlib import Path
from worker import resolve_secret, is_retryable
from ocs_client import OcsError

class WorkerSecretTests(unittest.TestCase):
    def test_resolves_environment_reference(self):
        self.assertEqual(resolve_secret("env:OCS_TOKEN", {"OCS_TOKEN":"secret"}), "secret")

    def test_missing_environment_secret_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_secret("env:OCS_TOKEN", {})

    def test_resolves_file_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            secret_file = Path(directory) / "ocs-token"
            secret_file.write_text("file-secret\n", encoding="utf-8")
            self.assertEqual(resolve_secret(f"file:{secret_file}"), "file-secret")

    def test_vault_reference_is_rejected_with_adr_018_hint(self):
        with self.assertRaisesRegex(ValueError, "ADR-018"):
            resolve_secret("vault:prod/ocs")

    def test_vault_rejection_points_to_docker_secrets_path(self):
        with self.assertRaisesRegex(ValueError, "/run/secrets"):
            resolve_secret("vault:prod/ocs")

    def test_plaintext_secret_reference_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_secret("plain-secret", {})

class WorkerRetryPolicyTests(unittest.TestCase):
    def test_transient_http_errors_are_retryable(self):
        for status in (0, 429, 500, 503):
            with self.subTest(status=status):
                self.assertTrue(is_retryable(OcsError(status, "test")))

    def test_auth_and_client_errors_are_not_retryable(self):
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                self.assertFalse(is_retryable(OcsError(status, "test")))

    def test_configuration_errors_are_not_retryable(self):
        self.assertFalse(is_retryable(ValueError("bad config")))

    def test_unknown_runtime_errors_are_retryable(self):
        self.assertTrue(is_retryable(RuntimeError("temporary failure")))

if __name__ == "__main__":
    unittest.main()
