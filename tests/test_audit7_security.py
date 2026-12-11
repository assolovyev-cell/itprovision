import os, unittest, json, hmac, hashlib
from unittest.mock import patch
import api_core as ac
import creatium_connector as cc

class Security7(unittest.TestCase):
    def test_blank_signing_key(self):
        raw=json.dumps({'sub':'a','role':'admin','iat':1,'exp':100,'jti':'a'}).encode()
        token=ac._b64e(raw)+'.'+ac._b64e(hmac.new(b'',raw,hashlib.sha256).digest())
        with self.assertRaises(ac.ApiError): ac.decode_token(token,secret='',now=2)
    def test_bad_claim(self):
        raw=json.dumps({'sub':'a','role':'admin','iat':1,'exp':{},'jti':'a'}).encode()
        token=ac._b64e(raw)+'.'+ac._b64e(hmac.new(b'key',raw,hashlib.sha256).digest())
        with self.assertRaises(ac.ApiError): ac.decode_token(token,secret='key',now=2)
    def test_unapproved_image(self):
        with patch.dict(os.environ,{'ITPROVISION_PUBLIC_MEDIA_PREFIXES':''}):
            self.assertIsNone(cc._image_payload('https://supplier.invalid/private.jpg?token=synthetic'))
    def test_bounded_limiter(self):
        r=ac.RateLimiter(2,60,max_keys=2)
        self.assertTrue(r.allow('a',now=0)); self.assertTrue(r.allow('b',now=0))
        self.assertFalse(r.allow('c',now=0)); self.assertTrue(r.allow('c',now=61))

    def test_allowed_media(self):
        with patch.dict(os.environ,{'ITPROVISION_PUBLIC_MEDIA_PREFIXES':'https://img.example/public/'}):
            self.assertEqual(cc._image_payload('https://img.example/public/a.jpg'),{'file':'https://img.example/public/a.jpg'})
            for url in ['https://img.example/private/a.jpg','https://img.example/public/../a.jpg','https://img.example/public/%2e%2e/a.jpg','https://img.example/public/a.jpg?token=x','https://img.example@evil.invalid/public/a.jpg']:
                self.assertIsNone(cc._image_payload(url))
    def test_secret_scope(self):
        from security_policy import read_supplier_secret, allowed_ref
        env={'OCS_API_KEY':'synthetic','API_TOKEN_SECRET':'canary'}
        self.assertEqual(read_supplier_secret('ocs','env:OCS_API_KEY',env),'synthetic')
        for supplier,ref in [('other','env:OCS_API_KEY'),('ocs','env:API_TOKEN_SECRET'),('ocs','file:/run/secrets/../key'),('ocs','vault:x'),('ocs',None)]:
            with self.assertRaises(ValueError): allowed_ref(supplier,ref,env)
    def test_no_fallback(self):
        from worker import _build_ocs_adapter
        with patch.dict(os.environ,{'ITPROVISION_ENVIRONMENT':'production','OCS_API_KEY':'synthetic'}):
            with self.assertRaises(ValueError): _build_ocs_adapter({'adapter_code':'ocs','supplier_code':'ocs','supplier_id':1})
    def test_http_early_rejections(self):
        import api,sys,types
        from fastapi.testclient import TestClient
        from unittest.mock import MagicMock
        db=types.ModuleType('db');db.connect=MagicMock()
        with patch.dict(sys.modules,{'db':db}), patch.dict(os.environ,{'CREATIUM_CONNECTOR_TOKEN':'synthetic','CREATIUM_CONNECTOR_HMAC_SECRET':'','CREATIUM_MAX_BODY_BYTES':'10'}), patch.object(api,'connector_limit',ac.RateLimiter(120,60)):
            client=TestClient(api.app)
            path='/creatium/connector/products'; headers={'X-ITProvision-Token':'synthetic'}
            self.assertEqual(client.post(path,content=b'{}').status_code,401)
            self.assertEqual(client.post(path,content=b'x'*11,headers=headers).status_code,413)
            self.assertEqual(client.post(path,content=iter([b'123456',b'78901']),headers=headers).status_code,413)
            self.assertEqual(client.post(path,content=b'{bad',headers=headers).status_code,400)
            db.connect.assert_not_called()
    def test_http_connector_limit(self):
        import api
        from fastapi.testclient import TestClient
        with patch.object(api,'connector_limit',ac.RateLimiter(2,60)):
            client=TestClient(api.app);path='/creatium/connector/products'
            for i in range(2): self.assertEqual(client.post(path,headers={'X-Forwarded-For':str(i)}).status_code,401)
            response=client.post(path,headers={'X-Forwarded-For':'different'})
            self.assertEqual(response.status_code,429);self.assertEqual(response.headers['Retry-After'],'60')
    def test_http_login_limit(self):
        import api,sys,types
        from fastapi.testclient import TestClient
        from unittest.mock import MagicMock
        db=types.ModuleType('db');db.connect=MagicMock()
        with patch.dict(sys.modules,{'db':db}),patch.object(api,'login_source',ac.RateLimiter(2,60)),patch.object(api,'login_account',ac.RateLimiter(2,60)),patch('api.api_service.authenticate_user',return_value=None):
            client=TestClient(api.app);payload={'username':'synthetic','password':'canary'}
            for i in range(2): self.assertEqual(client.post('/api/v1/auth/token',json=payload).status_code,401)
            self.assertEqual(client.post('/api/v1/auth/token',json=payload).status_code,429)
            self.assertEqual(db.connect.call_count,2)
