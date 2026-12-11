"""Synthetic offline probes; no real supplier credentials or network."""
import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
import api_core as ac
import security_policy as sp

class DeepSecurity(unittest.TestCase):
    def test_token_canonical(self):
        token=ac.issue_token('a','admin',secret='synthetic',now=10)
        self.assertEqual(ac.decode_token(token,secret='synthetic',now=11)['sub'],'a')
        for bad in (token+'!',token+'=',token.replace('.', '!.'),token+'\n'):
            with self.subTest(case=repr(bad[-4:])):
                with self.assertRaises(ac.ApiError): ac.decode_token(bad,secret='synthetic',now=11)
    def test_token_claims_and_size(self):
        base={'sub':'a','role':'admin','iat':10,'exp':100,'jti':'a'}
        for update in ({'iat':True},{'iat':-1},{'iat':200},{'exp':10},{'exp':False},{'role':[]},{'sub':''},{'jti':'x'*5000}):
            raw=json.dumps(base|update).encode(); token=ac._b64e(raw)+'.'+ac._b64e(hmac.new(b'synthetic',raw,hashlib.sha256).digest())
            with self.subTest(update=list(update)):
                with self.assertRaises(ac.ApiError): ac.decode_token(token,secret='synthetic',now=11)
    def test_policy_invalid_global(self):
        for policy in ('{"ocs":["env:OCS_API_KEY"],"other":"bad"}', '{"ocs":["env:OCS_API_KEY"],"other":["env:OCS_API_KEY"]}', '{"ocs":["env:OCS_API_KEY"],"bad key":[]}', '{"ocs":["env:OCS_API_KEY","env:API_TOKEN_SECRET"]}', '{"ocs":["env:OCS_API_KEY"],"ocs":["env:OCS_API_KEY"]}'):
            with self.subTest(policy=policy):
                with self.assertRaises(ValueError): sp.allowed_ref('ocs','env:OCS_API_KEY',{'ITPROVISION_SUPPLIER_SECRET_POLICY':policy})
    def test_policy_file_isolation(self):
        env={'ITPROVISION_SUPPLIER_SECRET_POLICY':'{"ocs":["file:/run/secrets/ocs_api_key"],"other":["file:/run/secrets/other_key"]}'}
        with patch.object(sp.os,'open') as op:
            for ref in ('file:/run/secrets/other_key','file:/run/secrets/../ocs_api_key','file:/etc/passwd','env:OCS_API_KEY',None):
                with self.assertRaises(ValueError): sp.read_supplier_secret('ocs',ref,env)
            op.assert_not_called()
    def test_file_real_and_symlink(self):
        # Real POSIX descriptors, temporary synthetic directory, no /run mutation.
        original=os.open
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); (root/'secrets').mkdir(); (root/'secrets'/'ocs_api_key').write_text('synthetic')
            def mapped(path,*args,**kwargs): return original(d if path=='/run' else path,*args,**kwargs)
            with patch.object(sp.os,'open',side_effect=mapped):
                self.assertEqual(sp.read_supplier_secret('ocs','file:/run/secrets/ocs_api_key',{}),'synthetic')
                (root/'secrets'/'ocs_api_key').unlink(); (root/'outside').write_text('synthetic-other'); (root/'secrets'/'ocs_api_key').symlink_to(root/'outside')
                with self.assertRaises(ValueError): sp.read_supplier_secret('ocs','file:/run/secrets/ocs_api_key',{})
                (root/'secrets').rename(root/'real-secrets'); (root/'secrets').symlink_to(root/'real-secrets',target_is_directory=True)
                with self.assertRaises(ValueError): sp.read_supplier_secret('ocs','file:/run/secrets/ocs_api_key',{})
    def test_strict_config(self):
        import api
        for name,value in [('API_LOGIN_LIMIT','x'),('CREATIUM_RATE_LIMIT','0'),('CREATIUM_MAX_BODY_BYTES','-1'),('CREATIUM_CONCURRENCY','999999999')]:
            with patch.dict(os.environ,{name:value}):
                with self.assertRaises(ValueError): api.security_int(name,10)
    def test_hmac_body_boundary(self):
        import api
        from fastapi.testclient import TestClient
        token='synthetic-token'; secret='synthetic-hmac'; path='/creatium/connector/products'
        with patch.dict(os.environ,{'CREATIUM_CONNECTOR_TOKEN':token,'CREATIUM_CONNECTOR_HMAC_SECRET':secret,'CREATIUM_MAX_BODY_BYTES':'1000000'}),patch.object(api,'connector_limit',ac.RateLimiter(120,60)),patch.object(api,'_connector_db_response',return_value={'columns':[],'rows':[],'totalCount':0}) as db:
            client=TestClient(api.app)
            for size,status in [(999999,200),(1000000,200),(1000001,413)]:
                body=b'{}'+b' '*(size-2); sig=hmac.new(secret.encode(),body,hashlib.sha256).hexdigest(); headers={'X-ITProvision-Token':token,'X-ITProvision-Signature':sig}
                self.assertEqual(client.post(path,content=iter([body[:500000],body[500000:]]),headers=headers).status_code,status)
            self.assertEqual(db.call_count,2)
            self.assertEqual(client.post(path,content=b'{}',headers={'X-ITProvision-Token':token,'X-ITProvision-Signature':'wrong'}).status_code,401)
            self.assertEqual(db.call_count,2)
    def test_concurrency_and_recovery(self):
        import api
        from starlette.requests import Request
        async def run():
            started=asyncio.Event(); release=asyncio.Event()
            async def hold(*args): started.set(); await release.wait(); return {'ok':True}
            def request():
                async def receive(): return {'type':'http.request','body':b'{}','more_body':False}
                return Request({'type':'http','method':'POST','path':'/creatium/connector/products','headers':[(b'x-itprovision-token',b'synthetic')],'client':('local',1)},receive)
            with patch.dict(os.environ,{'CREATIUM_CONNECTOR_TOKEN':'synthetic','CREATIUM_CONNECTOR_HMAC_SECRET':''}),patch.object(api,'connector_limit',ac.RateLimiter(120,60)),patch.object(api,'connector_slots',asyncio.Semaphore(1)),patch.object(api,'run_in_threadpool',side_effect=hold):
                first=asyncio.create_task(api.creatium_table_connector('products',request())); await asyncio.wait_for(started.wait(),2)
                try:
                    with self.assertRaises(ac.ApiError) as err: await api.creatium_table_connector('products',request())
                    self.assertEqual(err.exception.status,429)
                finally: release.set(); await first
                self.assertEqual(await api.creatium_table_connector('products',request()),{'ok':True})
        asyncio.run(run())
    def test_safe_exception(self):
        import api
        from fastapi.testclient import TestClient
        marker='ITP_S7_SYNTHETIC_LOG_CANARY_20261208'
        with patch.dict(os.environ,{'CREATIUM_CONNECTOR_TOKEN':'synthetic','CREATIUM_CONNECTOR_HMAC_SECRET':''}),patch.object(api,'connector_limit',ac.RateLimiter(120,60)),patch.object(api,'_connector_db_response',side_effect=RuntimeError(marker)),self.assertLogs('itprovision.api',level='INFO') as logs:
            response=TestClient(api.app).post('/creatium/connector/products',content=b'{}',headers={'X-ITProvision-Token':'synthetic'})
            self.assertEqual(response.status_code,500); self.assertNotIn(marker,response.text)
        self.assertNotIn(marker,'\n'.join(logs.output)); self.assertIn('500','\n'.join(logs.output))
    def test_rate_window(self):
        for max_events in (10,120):
            r=ac.RateLimiter(max_events,60)
            self.assertTrue(all(r.allow('client',now=0) for _ in range(max_events)))
            self.assertFalse(r.allow('client',now=59.99)); self.assertTrue(r.allow('client',now=60))
    def test_media_adversarial(self):
        with patch.dict(os.environ,{'ITPROVISION_PUBLIC_MEDIA_PREFIXES':'https://img.example/public/'}):
            for url in ('https://img.example.evil/public/a','https://img.example/publicity/a','https://img.example/public//a','https://img.example/public/%252e%252e/a','https://img.example/public/a#secret','http://img.example/public/a','https://img.example:444/public/a'):
                self.assertIsNone(sp.media_url(url))
    def test_ocS_retry_log_canary(self):
        import urllib.error
        from ocs_client import OcsClient, OcsError
        marker='ITP_S7_SYNTHETIC_LOG_CANARY_20261208'
        with patch.dict(os.environ,{'ITPROVISION_ENVIRONMENT':'test'}),patch('urllib.request.urlopen',side_effect=urllib.error.URLError(marker)),patch('ocs_client.time.sleep'),self.assertLogs('ocs',level='WARNING') as logs:
            client=OcsClient('synthetic',base_url='http://mock-ocs:8099',retries=1)
            with self.assertRaises(OcsError): client.categories()
        self.assertNotIn(marker,'\n'.join(logs.output))
    def test_login_malformed_counts(self):
        import api
        from fastapi.testclient import TestClient
        with patch.object(api,'login_source',ac.RateLimiter(2,60)):
            client=TestClient(api.app)
            for i in range(2): self.assertEqual(client.post('/api/v1/auth/token',json={}).status_code,422)
            self.assertEqual(client.post('/api/v1/auth/token',json={}).status_code,429)
    def test_duplicate_claims(self):
        raw=b'{"sub":"a","sub":"b","role":"admin","iat":10,"exp":100,"jti":"a"}'
        token=ac._b64e(raw)+'.'+ac._b64e(hmac.new(b'synthetic',raw,hashlib.sha256).digest())
        with self.assertRaises(ac.ApiError): ac.decode_token(token,secret='synthetic',now=11)
    def test_current_role_from_database(self):
        import api, sys, types
        from fastapi.testclient import TestClient
        db=types.ModuleType('db'); db.connect=MagicMock()
        with patch.dict(sys.modules,{'db':db}),patch.dict(os.environ,{'API_TOKEN_SECRET':'synthetic'}),patch('api.api_service.get_user',return_value={'username':'a','role':'operator','is_active':True}):
            token=ac.issue_token('a','admin',secret='synthetic'); headers={'Authorization':'Bearer '+token}
            client=TestClient(api.app)
            self.assertEqual(client.get('/api/v1/me',headers=headers).json()['role'],'operator')
            self.assertEqual(client.post('/api/v1/suppliers',headers=headers,json={'code':'other','name':'Other'}).status_code,403)
    def test_secret_write_denied(self):
        import api_service
        conn=MagicMock(); conn.execute.return_value.fetchone.side_effect=[{'code':'other','environment':'production'},None]
        with patch.dict(os.environ,{'ITPROVISION_ENVIRONMENT':'production','ITPROVISION_SUPPLIER_SECRET_POLICY':''}):
            with self.assertRaises(ac.ApiError) as err: api_service.update_connection(conn,1,auth_type='api_key',secret_ref='env:OCS_API_KEY')
        self.assertEqual(err.exception.status,422); self.assertEqual(conn.execute.call_count,2)
    def test_malformed_policy_startup(self):
        from config_guard import assert_api_ready,assert_worker_ready
        from tests.test_production_audit6 import ENV
        with patch.dict(os.environ,{**ENV,'ITPROVISION_SUPPLIER_SECRET_POLICY':'{"ocs":"bad"}'},clear=True):
            for check in (assert_api_ready,assert_worker_ready):
                with self.assertRaises(ValueError): check()
