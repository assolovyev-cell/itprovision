"""Run ONLY inside the isolated synthetic production regression API container."""
import os, json, hmac, hashlib, http.client
from db import connect

MARKER = 'ITP_S7_SYNTHETIC_LOG_CANARY_20261208'


def require(condition, label):
    if not condition:
        raise AssertionError(label)


def post(path, body, headers=None, *, chunked=False):
    conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=15)
    try:
        conn.request('POST', path, body=body, headers=headers or {}, encode_chunked=chunked)
        response = conn.getresponse()
        raw = response.read()
        require(MARKER.encode() not in raw, 'response canary leak')
        return response.status, raw, response.getheader('Retry-After')
    finally:
        conn.close()


def count_requests():
    with connect() as conn:
        return conn.execute('SELECT count(*) AS n FROM connector_requests').fetchone()['n']


def main():
    # Never run against a live catalog or real credentials.
    require(os.getenv('ITPROVISION_ENVIRONMENT') == 'production', 'wrong environment')
    require(os.getenv('CREATIUM_CONNECTOR_TOKEN') == 'audit6-synthetic-connector', 'fixture token required')
    require(os.getenv('CREATIUM_CONNECTOR_HMAC_SECRET') == 'audit6-synthetic-hmac', 'fixture HMAC required')
    require(os.getenv('POSTGRES_PASSWORD') == 'audit6@:/#%synthetic', 'fixture DB required')
    require(os.getenv('API_LOGIN_LIMIT') == '10' and os.getenv('CREATIUM_RATE_LIMIT') == '120', 'fixture limits required')
    with connect() as conn:
        require(conn.execute('SELECT count(*) AS n FROM suppliers').fetchone()['n'] == 0, 'nonempty supplier DB')
        require(conn.execute('SELECT count(*) AS n FROM api_users').fetchone()['n'] == 0, 'nonempty user DB')
    token = os.environ['CREATIUM_CONNECTOR_TOKEN']; secret=os.environ['CREATIUM_CONNECTOR_HMAC_SECRET']
    def signed(body):
        return {'Content-Type':'application/json','X-ITProvision-Token':token,
                'X-ITProvision-Signature':hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()}
    path='/creatium/connector/products'; body=b'{}'
    initial=count_requests()
    require(post(path+'?probe='+MARKER, body, {'X-ITProvision-Token':MARKER})[0]==401,'wrong token')
    require(post(path,body,{'X-ITProvision-Token':token,'X-ITProvision-Signature':MARKER})[0]==401,'wrong signature')
    bad=('{"'+MARKER+'":').encode()
    require(post(path,bad,signed(bad))[0]==400,'invalid JSON')
    require(count_requests()==initial,'early rejects wrote DB journal')
    print('PASS S7-13/16: unauthorized and invalid JSON rejected before DB journal')
    for ds in ('products','categories','product_properties'):
        status,raw,_=post('/creatium/connector/'+ds,body,signed(body))
        require(status==200,'dataset HTTP failure')
        data=json.loads(raw);require(set(data)=={'columns','rows','totalCount'},'dataset contract')
        require(isinstance(data['columns'],list) and isinstance(data['rows'],list) and type(data['totalCount']) is int,'dataset types')
    print('PASS S7-12: live HTTP contracts for three datasets')
    for n,want in ((999999,200),(1000000,200),(1000001,413)):
        payload=b'{}'+b' '*(n-2)
        require(post(path,iter([payload[:500000],payload[500000:]]),signed(payload),chunked=True)[0]==want,'chunked HMAC size boundary')
    require(count_requests()==initial+5,'unexpected connector journal count')
    print('PASS S7-14/15: live chunked HMAC boundary')
    # 3 initial rejects + 3 datasets + 3 boundary requests = 9 connector attempts.
    # Send the remaining 111 rejected requests; the next must hit the source cap.
    for i in range(111):
        require(post(path,body,{'X-ITProvision-Token':MARKER,'X-Forwarded-For':f'192.0.2.{i%250+1}'})[0]==401,'connector early rate limit')
    status,_,retry=post(path,body,{'X-ITProvision-Token':MARKER,'X-Forwarded-For':'198.51.100.1'})
    require(status==429 and retry=='60','connector rate limit')
    require(count_requests()==initial+5,'denied requests wrote DB journal')
    print('PASS S7-18/19: live rate limit and forwarded header isolation')
    login='/api/v1/auth/token'; headers={'Content-Type':'application/json'}
    malformed=json.dumps({'password':MARKER}).encode()
    require(post(login,malformed,headers)[0]==422,'login validation')
    for i in range(9):
        payload=json.dumps({'username':MARKER,'password':MARKER}).encode()
        require(post(login,payload,headers)[0]==401,'login rejection')
    status,_,retry=post(login,payload,headers)
    require(status==429 and retry=='60','login rate limit')
    print('PASS S7-17: live login limit includes malformed requests')
    print('PASS S7-20: synthetic marker absent from HTTP responses')


if __name__ == '__main__':
    main()
