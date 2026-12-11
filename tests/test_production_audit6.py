import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, unquote
from config_guard import db_problems, database_dsn, supplier_problems, assert_api_ready, assert_worker_ready, environment
from ocs_client import OcsClient
from worker import _build_ocs_adapter

ENV = {"ITPROVISION_ENVIRONMENT":"production", "DATABASE_URL":"postgresql://itprovision_app:synthetic%40%3A%2F%23%25password@postgres:5432/itprovision", "API_TOKEN_SECRET":"synthetic-only-"*4}
class ProductionAuditTests(unittest.TestCase):
    def test_db_without_ocs(self):
        self.assertEqual(db_problems(environ=ENV), [])
    def test_password_encoding(self):
        self.assertEqual(unquote(urlsplit(database_dsn(ENV)).password), "synthetic@:/#%password")
    def test_empty_db(self):
        self.assertTrue(db_problems("", ENV))
    def test_test_password(self):
        self.assertTrue(db_problems(environ={**ENV,"DATABASE_URL":"postgresql://itprovision_app:itprovision_test_only@postgres:5432/itprovision"}))
    def test_unknown_mode(self):
        with self.assertRaises(ValueError): environment({"ITPROVISION_ENVIRONMENT":"prodution"})
    def test_api_without_ocs(self):
        with patch.dict("os.environ",ENV,clear=True): assert_api_ready()
    def test_api_missing_secret(self):
        with patch.dict("os.environ",{**ENV,"API_TOKEN_SECRET":""},clear=True), self.assertRaises(ValueError): assert_api_ready()
    def test_valid_supplier(self):
        self.assertEqual(supplier_problems("https://connector.b2b.ocs.ru","synthetic",environ=ENV),[])
    def test_insecure_supplier(self):
        for url,tls in [("http://connector.b2b.ocs.ru",True),("https://example.invalid",True),("https://connector.b2b.ocs.ru",False),("https://connector.b2b.ocs.ru@evil.invalid",True)]:
            self.assertTrue(supplier_problems(url,"synthetic",tls,ENV))
    def test_placeholder(self):
        self.assertTrue(supplier_problems("https://connector.b2b.ocs.ru","CHANGE_ME_key",environ=ENV))
    def test_worker_starts_without_global_key(self):
        with patch.dict("os.environ",ENV,clear=True): assert_worker_ready()
    def test_invalid_quota(self):
        with patch.dict("os.environ",{**ENV,"OCS_RATE_LIMIT_PER_HOUR":"0"},clear=True),self.assertRaises(ValueError): assert_worker_ready()
    def test_effective_endpoint(self):
        with patch.dict("os.environ",{**ENV,"OCS_API_KEY":"synthetic"},clear=True),self.assertRaises(ValueError):
            _build_ocs_adapter({"adapter_code":"ocs","supplier_id":1,"base_url":"http://mock-ocs:8099","extra_config":{"shipment_city":"Москва"}})
    def test_redirect_disabled(self):
        from ocs_client import NoRedirect
        self.assertIsNone(NoRedirect().redirect_request(None,None,302,"",{},"https://example.invalid"))
    def test_file_only_and_env(self):
        # File runtime is verified with actual mounted Docker secret by production kit.
        for ref,extra in [("file:/run/secrets/ocs_api_key",{}),("env:OCS_API_KEY",{"OCS_API_KEY":"synthetic"})]:
            with patch.dict("os.environ",{**ENV,**extra},clear=True):
                with patch("security_policy.read_supplier_secret",return_value="synthetic") as read:
                    adapter,city=_build_ocs_adapter({"adapter_code":"ocs","supplier_code":"ocs","supplier_id":1,"secret_ref":ref,"extra_config":{"shipment_city":"Москва"}})
                    read.assert_called_once_with("ocs",ref)
                    self.assertEqual(city,"Москва")

    def test_missing_test_dsn_fails_closed(self):
        with self.assertRaises(ValueError): database_dsn({"ITPROVISION_ENVIRONMENT":"test"})
        with self.assertRaises(ValueError): database_dsn({"ITPROVISION_ENVIRONMENT":"test", "DATABASE_URL":""})
