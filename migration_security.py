"""Independent, fail-closed PostgreSQL 16 privilege contract for migrations 001–010."""

APP = "itprovision_app"
MIGRATOR = "itprovision_migrator"

# NULL ACL means PostgreSQL defaults, not empty privileges (e.g. PUBLIC EXECUTE).
# Keep owner entries for public: the schema contract requires the new owner to
# retain its ordinary CREATE/USAGE privileges after ALTER SCHEMA ... OWNER TO.
OBJECTS = """
WITH objects(kind, name, owner, acl) AS (
    SELECT 'database'::text, datname::text, datdba, COALESCE(datacl, acldefault('d',datdba))
      FROM pg_database WHERE datname=current_database()
    UNION ALL
    SELECT 'schema', nspname, nspowner, COALESCE(nspacl, acldefault('n',nspowner))
      FROM pg_namespace WHERE nspname='public'
    UNION ALL
    SELECT CASE WHEN relkind='S' THEN 'sequence' WHEN relkind IN ('r','p','v','m','f')
                THEN 'table' ELSE 'relation' END, relname, relowner,
           COALESCE(relacl, CASE WHEN relkind='S' THEN acldefault('s',relowner)
                                WHEN relkind IN ('r','p','v','m','f') THEN acldefault('r',relowner)
                                ELSE '{}'::aclitem[] END)
      FROM pg_class WHERE relnamespace='public'::regnamespace
    UNION ALL
    SELECT 'column', c.relname || '.' || a.attname, c.relowner, a.attacl
      FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
     WHERE c.relnamespace='public'::regnamespace AND a.attnum>0 AND NOT a.attisdropped
           AND a.attacl IS NOT NULL
    UNION ALL
    SELECT 'routine', p.oid::regprocedure::text, proowner, COALESCE(proacl,acldefault('f',proowner))
      FROM pg_proc p WHERE pronamespace='public'::regnamespace
    UNION ALL
    SELECT 'control', p.oid::regprocedure::text, proowner, COALESCE(proacl,acldefault('f',proowner))
      FROM pg_proc p WHERE p.oid='pg_catalog.pg_control_system()'::regprocedure
    UNION ALL
    SELECT 'type', typname, typowner, COALESCE(typacl,acldefault('T',typowner))
      FROM pg_type WHERE typnamespace='public'::regnamespace AND typrelid=0
           AND (typelem=0 OR typacl IS NOT NULL)
)
SELECT kind, name, pg_get_userbyid(owner) AS owner,
       COALESCE((SELECT jsonb_agg(jsonb_build_array(
                             CASE WHEN grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee)::text END,
                             privilege_type,is_grantable,pg_get_userbyid(grantor)::text)
                             ORDER BY grantee,privilege_type,grantor)
                   FROM aclexplode(CASE WHEN cardinality(acl)>0 THEN acl END) x
                   WHERE kind='schema' OR grantee<>owner), '[]'::jsonb) AS grants
  FROM objects ORDER BY kind,name
"""

DEFAULTS = """
SELECT defaclrole::regrole::text AS owner, defaclnamespace=0 AS is_global,
       defaclobjtype::text AS kind,
       COALESCE((SELECT jsonb_agg(jsonb_build_array(grantee,privilege_type,is_grantable))
                   FROM aclexplode(CASE WHEN cardinality(defaclacl)>0 THEN defaclacl END) x
                        WHERE grantee<>defaclrole), '[]'::jsonb) AS grants
  FROM pg_default_acl
 WHERE defaclnamespace='public'::regnamespace OR defaclrole IN (
       SELECT oid FROM pg_roles WHERE rolname IN ('itprovision_app','itprovision_migrator'))
"""

PRINCIPALS = """
SELECT r.rolname,
       r.rolcanlogin AND NOT (r.rolinherit OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                             OR r.rolreplication OR r.rolbypassrls) AS permitted,
       EXISTS (SELECT 1 FROM pg_auth_members m WHERE r.oid IN (m.roleid,m.member)) AS memberships,
       EXISTS (SELECT 1 FROM pg_db_role_setting WHERE setrole=r.oid) AS role_settings,
       EXISTS (SELECT 1 FROM pg_database WHERE datdba=r.oid) AS owns_database,
       EXISTS (
          SELECT 1 FROM pg_database d WHERE d.datallowconn AND d.datname<>current_database()
             AND has_database_privilege(r.oid,d.oid,'CONNECT')
       ) AS has_other_database_connect,
       EXISTS (
          SELECT 1 FROM pg_namespace n WHERE n.nspname<>'public'
             AND (n.nspowner=r.oid OR has_schema_privilege(r.oid,n.oid,'CREATE'))
       ) AS has_other_schema_create
  FROM pg_roles r WHERE r.rolname IN ('itprovision_app','itprovision_migrator')
"""


def stop(reason):
    raise RuntimeError(f"Migration Gate: SECURITY_CONTRACT_MISMATCH ({reason})")


def verify_security(conn, *, table_rights, sequences):
    roles = conn.execute(PRINCIPALS).fetchall()
    if {r["rolname"] for r in roles} != {APP, MIGRATOR} or any(
        not r["permitted"] or any(r[k] for k in (
            "memberships", "role_settings", "owns_database", "has_other_database_connect",
            "has_other_schema_create",
        )) for r in roles
    ):
        stop("атрибуты, членство, настройки или внешние права ролей")
    defaults = conn.execute(DEFAULTS).fetchall()
    if (len(defaults) != 2 or {d["kind"] for d in defaults} != {"f", "T"}
        or any(d["owner"] != MIGRATOR or not d["is_global"] or d["grants"] for d in defaults)):
        stop("default privileges мигратора или схемы public")
    if conn.execute(
        """SELECT 1 FROM pg_proc WHERE pronamespace='public'::regnamespace AND prosecdef
           UNION ALL SELECT 1 FROM pg_namespace
            WHERE nspname NOT IN ('pg_catalog','pg_toast','information_schema','public')
              AND nspname !~ '^pg_(toast_)?temp_[0-9]+$'"""
    ).fetchone():
        stop("неутверждённая схема или SECURITY DEFINER routine")
    expected = {
        ("database", "itprovision"): {(APP, "CONNECT"), (MIGRATOR, "CONNECT")},
        ("schema", "public"): {(MIGRATOR, "CREATE"), (MIGRATOR, "USAGE"), (APP, "USAGE")},
    }
    expected.update({("table", table): {(APP, grant) for grant in rights} for table, rights in table_rights.items()})
    expected.update({("sequence", name): {(APP, "USAGE")} for name in sequences})
    seen = set()
    for row in conn.execute(OBJECTS).fetchall():
        kind, name, owner = row["kind"], row["name"], row["owner"]
        key = (kind, name)
        if kind == "control":
            key = ("control", "pg_control_system")
            expected[key] = {(MIGRATOR, "EXECUTE")}
        seen.add(key)
        expected_owner = "itprovision" if kind in {"control", "database"} else MIGRATOR
        # The cluster bootstrap owner can be a different approved administrator on an
        # existing deployment, but such a cluster is outside this fresh profile.
        if owner != expected_owner:
            stop(f"владелец объекта {kind}")
        if (kind == "table" and key not in expected) or (kind == "column" and row["grants"]):
            stop(f"неутверждённые права {kind}")
        actual = {(grantee, privilege) for grantee, privilege, _, _ in row["grants"]}
        # Match the raw schema ACL, including the owner's stored rights.
        # PostgreSQL grants the owner implicit grant options separately.
        if (kind == "schema" and len(row["grants"]) != len(actual)) or actual != expected.get(key, set()) or any(
            grantable or grantor != owner for _, _, grantable, grantor in row["grants"]
        ):
            stop(f"ACL {kind}: отсутствующее или избыточное право")
    if not expected.keys() <= seen or ("control", "pg_control_system") not in seen:
        stop("не найдены обязательные объекты")
