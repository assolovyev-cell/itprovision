"""Regression: safe route identity for early authentication denial."""
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
import api
from api_core import RateLimiter

class EarlyDenialLogging(unittest.TestCase):
    def test_login_rate_denial_named_without_query(self):
        marker = 'ITP_S7_SYNTHETIC_LOG_CANARY_20261208'
        with patch.object(api, 'login_source', RateLimiter(1, 60)), self.assertLogs('itprovision.api', level='INFO') as logs:
            client = TestClient(api.app)
            self.assertEqual(client.post('/api/v1/auth/token', json={}).status_code, 422)
            self.assertEqual(client.post('/api/v1/auth/token?secret='+marker, json={}).status_code, 429)
        output = '\n'.join(logs.output)
        self.assertIn('POST /api/v1/auth/token -> 429', output)
        self.assertNotIn(marker, output)

    def test_unknown_path_not_logged(self):
        marker = 'ITP_S7_SYNTHETIC_LOG_CANARY_20261208'
        with self.assertLogs('itprovision.api', level='INFO') as logs:
            self.assertEqual(TestClient(api.app).post('/'+marker).status_code, 404)
        self.assertNotIn(marker, '\n'.join(logs.output))

    def test_connector_denials_remain_visible(self):
        import os
        marker = 'ITP_S7_SYNTHETIC_LOG_CANARY_20261208'
        with patch.dict(os.environ, {'CREATIUM_CONNECTOR_TOKEN':'synthetic','CREATIUM_CONNECTOR_HMAC_SECRET':'','CREATIUM_MAX_BODY_BYTES':'10'}), patch.object(api,'connector_limit',RateLimiter(2,60)), self.assertLogs('itprovision.api',level='INFO') as logs:
            client=TestClient(api.app)
            path='/creatium/connector/products?secret='+marker
            self.assertEqual(client.post(path,content=b'{}').status_code,401)
            self.assertEqual(client.post(path,content=b' '*11,headers={'X-ITProvision-Token':'synthetic'}).status_code,413)
            self.assertEqual(client.post(path,content=b'{}').status_code,429)
        output='\n'.join(logs.output)
        for status in (401,413,429):
            self.assertIn(f'POST /creatium/connector/{{dataset}} -> {status}',output)
        self.assertNotIn(marker,output)
