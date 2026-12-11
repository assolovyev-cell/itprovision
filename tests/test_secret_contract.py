import unittest

from supplier_validation import validate_secret_ref
from worker import resolve_secret


class SecretRefContractTests(unittest.TestCase):
    """Контракт ссылок на секреты (ADR-018): только env: и file:."""

    def test_env_reference_is_accepted(self):
        self.assertEqual(validate_secret_ref("env:OCS_TOKEN", "bearer"), "env:OCS_TOKEN")

    def test_file_reference_is_accepted(self):
        value = "file:/run/secrets/ocs_api_key"
        self.assertEqual(validate_secret_ref(value, "api_key"), value)

    def test_vault_reference_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "ADR-018"):
            validate_secret_ref("vault:prod/ocs", "bearer")

    def test_plaintext_secret_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_secret_ref("plain-secret", "bearer")

    def test_plaintext_secret_is_rejected_even_without_auth(self):
        with self.assertRaises(ValueError):
            validate_secret_ref("plain-secret", "none")

    def test_empty_reference_tail_is_rejected(self):
        for value in ("env:", "env:   ", "file:", "file:   "):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_secret_ref(value, "bearer")

    def test_auth_none_does_not_require_reference(self):
        self.assertIsNone(validate_secret_ref(None, "none"))
        self.assertIsNone(validate_secret_ref("", "none"))

    def test_worker_rejects_vault_reference(self):
        with self.assertRaisesRegex(ValueError, "ADR-018"):
            resolve_secret("vault:prod/ocs")

    def test_worker_still_supports_env_and_file(self):
        self.assertEqual(resolve_secret("env:OCS_TOKEN", {"OCS_TOKEN": "secret"}), "secret")


if __name__ == "__main__":
    unittest.main()
