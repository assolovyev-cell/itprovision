"""Trusted deployment policy. No supplier-controlled policy or secret values."""
import os, re, stat
from urllib.parse import urlsplit
from pathlib import PurePosixPath


# Shared application credentials are not supplier credentials.
_RESERVED_ENV = {"DATABASE_URL", "DATABASE_URL_FILE", "DATABASE_ADMIN_URL", "POSTGRES_PASSWORD", "POSTGRES_PASSWORD_FILE",
                 "ITPROVISION_DB_CLUSTER_ID", "ITPROVISION_MIGRATION_APPROVAL_FILE", "API_TOKEN_SECRET",
                 "CREATIUM_CONNECTOR_TOKEN", "CREATIUM_CONNECTOR_HMAC_SECRET"}
_CODE = re.compile(r"[a-z][a-z0-9_-]{1,63}")
_ENV_REF = re.compile(r"env:[A-Z][A-Z0-9_]{0,127}")
_FILE_REF = re.compile(r"file:/run/secrets/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")


def _valid_ref(ref):
    return isinstance(ref, str) and bool(
        (_ENV_REF.fullmatch(ref) and ref[4:] not in _RESERVED_ENV)
        or _FILE_REF.fullmatch(ref))


def supplier_policy(environ=None):
    env = os.environ if environ is None else environ
    import json
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError()
            result[key] = value
        return result
    try:
        raw = env.get('ITPROVISION_SUPPLIER_SECRET_POLICY') or '{"ocs":["env:OCS_API_KEY","file:/run/secrets/ocs_api_key"]}'
        policy = json.loads(raw, object_pairs_hook=unique_keys)
        if not isinstance(policy, dict):
            raise ValueError()
        seen = set()
        for code, refs in policy.items():
            if not _CODE.fullmatch(code) or not isinstance(refs, list):
                raise ValueError()
            for ref in refs:
                if not _valid_ref(ref) or ref in seen:
                    raise ValueError()
                seen.add(ref)
        return policy
    except (ValueError, TypeError, RecursionError):
        raise ValueError('Invalid supplier secret policy') from None


def allowed_ref(supplier, ref, environ=None):
    if not isinstance(supplier, str) or not _CODE.fullmatch(supplier):
        raise ValueError('Supplier secret policy missing')
    policy = supplier_policy(environ)
    if not _valid_ref(ref) or ref not in policy.get(supplier, []):
        raise ValueError('Supplier secret reference denied')
    return ref


def read_supplier_secret(supplier,ref,environ=None):
    env=os.environ if environ is None else environ
    allowed_ref(supplier,ref,env)
    if ref.startswith('env:'):
        value=env.get(ref[4:])
    else:
        # Open each directory with NOFOLLOW; reject symlinks, including leaf.
        try:
            flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
            fd=os.open('/run',flags)
            try:
                root=os.open('secrets',flags,dir_fd=fd)
                try:
                    leaf=os.open(PurePosixPath(ref[5:]).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=root)
                    try:
                        if not stat.S_ISREG(os.fstat(leaf).st_mode): raise ValueError('Invalid secret file')
                        with os.fdopen(leaf,'rb',closefd=False) as f: raw=f.read(16385)
                        if len(raw)>16384: raise ValueError('Invalid secret file')
                        value=raw.decode('utf-8').strip()
                    finally: os.close(leaf)
                finally: os.close(root)
            finally: os.close(fd)
        except (OSError,UnicodeError,AttributeError):
            raise ValueError('Supplier secret unavailable') from None
    if not value or not value.strip(): raise ValueError('Supplier secret unavailable')
    return value


def media_url(url):
    if not isinstance(url,str) or len(url)>2048: return None
    # Strict ASCII URL paths; no credentials, query, fragments, escapes or traversal.
    def parse(value):
        if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::443)?/[A-Za-z0-9/_.-]*',value): return None
        p=urlsplit(value)
        if not p.hostname or any(s in ('.','..') for s in p.path.split('/')) or '//' in p.path: return None
        return p
    candidate=parse(url)
    if not candidate: return None
    for prefix in os.getenv('ITPROVISION_PUBLIC_MEDIA_PREFIXES','').split(','):
        approved=parse(prefix.strip())
        if approved and approved.path.endswith('/') and candidate.netloc.lower()==approved.netloc.lower() and candidate.path.startswith(approved.path): return url
    return None
