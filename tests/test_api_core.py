"""Unit-тесты базового слоя HTTP API (0.6.4).

Модуль api_core не зависит от FastAPI и psycopg, поэтому тесты выполняются
в любой среде: аутентификация, роли, маскирование секретов, пагинация,
единый формат ошибок и ограничение частоты.

Связанные тесты плана: T-01, T-02, T-04 (частично).
"""
import time
import unittest

from api_core import (ApiError, RateLimiter, decode_token, hash_password, has_role,
                      issue_token, page_payload, parse_pagination, secret_type,
                      validate_role, verify_password)


class PasswordTests(unittest.TestCase):
    def test_hash_is_verifiable(self):
        encoded = hash_password("correct-horse-battery")
        self.assertTrue(encoded.startswith("pbkdf2_sha256$"))
        self.assertEqual(encoded.count("$"), 3)
        self.assertTrue(verify_password("correct-horse-battery", encoded))

    def test_different_passwords_give_different_hashes(self):
        first = hash_password("correct-horse-battery")
        second = hash_password("correct-horse-battery")
        self.assertNotEqual(first, second, "соль должна быть случайной")

    def test_wrong_password_is_rejected(self):
        encoded = hash_password("correct-horse-battery")
        self.assertFalse(verify_password("wrong-password", encoded))

    def test_short_password_is_rejected(self):
        with self.assertRaises(ApiError) as ctx:
            hash_password("short")
        self.assertEqual(ctx.exception.status, 422)

    def test_broken_hash_is_not_verifiable(self):
        self.assertFalse(verify_password("correct-horse-battery", "garbage"))


class TokenTests(unittest.TestCase):
    def test_token_round_trip(self):
        token = issue_token("operator", "operator", secret="top-secret")
        payload = decode_token(token, secret="top-secret")
        self.assertEqual(payload["sub"], "operator")
        self.assertEqual(payload["role"], "operator")

    def test_token_signed_with_another_secret_is_rejected(self):
        token = issue_token("operator", "operator", secret="top-secret")
        with self.assertRaises(ApiError) as ctx:
            decode_token(token, secret="other-secret")
        self.assertEqual(ctx.exception.status, 401)

    def test_expired_token_is_rejected(self):
        token = issue_token("operator", "operator", secret="top-secret", ttl_seconds=60)
        with self.assertRaises(ApiError) as ctx:
            decode_token(token, secret="top-secret", now=time.time() + 120)
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(ctx.exception.code, "token_expired")

    def test_malformed_token_is_rejected(self):
        for value in ("", "abc", "abc.def"):
            with self.subTest(value=value), self.assertRaises(ApiError):
                decode_token(value, secret="top-secret")

    def test_missing_secret_is_a_server_error(self):
        with self.assertRaises(ApiError) as ctx:
            issue_token("operator", "operator", secret="")
        self.assertEqual(ctx.exception.status, 500)


class RoleTests(unittest.TestCase):
    def test_admin_satisfies_operator_requirement(self):
        self.assertTrue(has_role("admin", "operator"))

    def test_operator_does_not_satisfy_admin_requirement(self):
        self.assertFalse(has_role("operator", "admin"))

    def test_invalid_role_is_rejected(self):
        with self.assertRaises(ApiError) as ctx:
            validate_role("superuser")
        self.assertEqual(ctx.exception.status, 422)


class SecretMaskingTests(unittest.TestCase):
    def test_type_is_known_without_the_value(self):
        self.assertEqual(secret_type("env:OCS_API_KEY"), "env")
        self.assertEqual(secret_type("file:/run/secrets/ocs_api_key"), "file")

    def test_unknown_and_missing_references(self):
        self.assertEqual(secret_type("vault:prod/ocs"), "unknown")
        self.assertIsNone(secret_type(None))
        self.assertIsNone(secret_type(""))


class PaginationTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(parse_pagination(None, None), (50, 0))

    def test_explicit_values(self):
        self.assertEqual(parse_pagination(10, 20), (10, 20))

    def test_limit_above_maximum_is_rejected(self):
        with self.assertRaises(ApiError) as ctx:
            parse_pagination(1000, 0)
        self.assertEqual(ctx.exception.status, 422)

    def test_negative_offset_is_rejected(self):
        with self.assertRaises(ApiError) as ctx:
            parse_pagination(10, -1)
        self.assertEqual(ctx.exception.status, 422)

    def test_page_payload_reports_more(self):
        payload = page_payload([1, 2, 3], 10, 3, 0)
        self.assertEqual(payload["total"], 10)
        self.assertTrue(payload["has_more"])
        self.assertFalse(page_payload([1], 1, 1, 0)["has_more"])


class RateLimiterTests(unittest.TestCase):
    def test_limit_is_enforced_per_key(self):
        limiter = RateLimiter(2, 60)
        self.assertTrue(limiter.allow("user-a"))
        self.assertTrue(limiter.allow("user-a"))
        self.assertFalse(limiter.allow("user-a"))
        self.assertTrue(limiter.allow("user-b"))

    def test_events_expire_with_the_window(self):
        limiter = RateLimiter(1, 10)
        self.assertTrue(limiter.allow("user-a", now=100.0))
        self.assertFalse(limiter.allow("user-a", now=105.0))
        self.assertTrue(limiter.allow("user-a", now=111.0))

    def test_reset_clears_the_bucket(self):
        limiter = RateLimiter(1, 60)
        limiter.allow("user-a")
        limiter.reset("user-a")
        self.assertTrue(limiter.allow("user-a"))


if __name__ == "__main__":
    unittest.main()
