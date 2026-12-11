"""Mock catalog rows. This module does not open a PostgreSQL connection."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

import migration_security as security


def item(kind, name, owner, *grants):
    return {"kind": kind, "name": name, "owner": owner,
            "grants": [[role, right, False, owner] for role, right in grants]}


class SecurityContractMockTests(TestCase):
    def setUp(self):
        app, migrator = security.APP, security.MIGRATOR
        self.roles = [
            {"rolname": name, "permitted": True, "memberships": False, "role_settings": False,
             "owns_database": False, "has_other_database_connect": False, "has_other_schema_create": False}
            for name in (app, migrator)
        ]
        self.defaults = [
            {"owner": migrator, "is_global": True, "kind": kind, "grants": []} for kind in ("f", "T")
        ]
        self.objects = [
            item("database", "itprovision", "itprovision", (app, "CONNECT"), (migrator, "CONNECT")),
            item("schema", "public", migrator, (migrator, "CREATE"), (migrator, "USAGE"),
                 (app, "USAGE")),
            item("control", "pg_control_system()", "itprovision", (migrator, "EXECUTE")),
            item("table", "sync_jobs", migrator, (app, "SELECT"), (app, "INSERT"), (app, "UPDATE")),
            item("table", "schema_migrations", migrator, (app, "SELECT")),
            item("sequence", "sync_jobs_id_seq", migrator, (app, "USAGE")),
            item("routine", "trigger_callback()", migrator),
        ]
        self.conn = Mock()
        self.conn.execute.side_effect = self.execute
        self.unexpected_catalog = None

    def execute(self, query):
        cursor = Mock()
        items = {security.PRINCIPALS: self.roles, security.DEFAULTS: self.defaults, security.OBJECTS: self.objects}
        if query in items:
            cursor.fetchall.return_value = deepcopy(items[query])
        else:
            assert "prosecdef" in query
            cursor.fetchone.return_value = self.unexpected_catalog
        return cursor

    def verify(self):
        security.verify_security(
            self.conn,
            table_rights={"sync_jobs": ["SELECT", "INSERT", "UPDATE"], "schema_migrations": ["SELECT"]},
            sequences=["sync_jobs_id_seq"],
        )

    def assert_rejected(self, reason):
        with self.assertRaisesRegex(RuntimeError, "SECURITY_CONTRACT_MISMATCH.*" + reason):
            self.verify()

    def test_exact_contract_passes(self):
        self.verify()

    def test_public_privileges_are_rejected(self):
        for index, right in ((0, "TEMPORARY"), (1, "CREATE"), (5, "USAGE"), (6, "EXECUTE")):
            with self.subTest(object=self.objects[index]["kind"]):
                grants = self.objects[index]["grants"]
                grants.append(["PUBLIC", right, False, self.objects[index]["owner"]])
                try:
                    self.assert_rejected("ACL")
                finally:
                    grants.pop()

    def test_previous_owner_is_not_allowed_as_grantee_or_grantor(self):
        acl = self.objects[1]["grants"]
        for altered in (
            acl + [["pg_database_owner", "USAGE", False, security.MIGRATOR]],
            acl + [["pg_database_owner", "CREATE", False, security.MIGRATOR]],
            acl[:-1] + [[security.APP, "USAGE", False, "pg_database_owner"]],
        ):
            with self.subTest(acl=altered), patch.dict(self.objects[1], grants=altered):
                self.assert_rejected("ACL schema")

    def test_old_schema_owner_is_rejected_even_with_matching_grants(self):
        self.objects[1]["owner"] = "pg_database_owner"
        self.assert_rejected("владелец объекта schema")

    def test_both_ordinary_owner_privileges_must_survive_transfer(self):
        acl = self.objects[1]["grants"]
        for altered in (acl[1:], acl[:1] + acl[2:], acl + [acl[0]]):
            with self.subTest(acl=altered), patch.dict(self.objects[1], grants=altered):
                self.assert_rejected("ACL schema")

    def test_outsider_has_no_schema_privilege(self):
        self.objects[1]["grants"].append(["outsider", "USAGE", False, security.MIGRATOR])
        self.assert_rejected("ACL schema")

    def test_migrator_membership_blocks_even_with_correct_public_acl(self):
        self.roles[1]["memberships"] = True
        self.assert_rejected("членство")

    def test_application_owner_is_rejected(self):
        self.objects[3]["owner"] = security.APP
        self.assert_rejected("владелец")

    def test_wrong_role_and_membership_are_rejected(self):
        for change in ({"rolname": "other"}, {"permitted": False}, {"memberships": True},
                       {"role_settings": True}, {"owns_database": True}, {"has_other_database_connect": True}):
            with self.subTest(change=change), patch.dict(self.roles[0], change):
                self.assert_rejected("членство")

    def test_ddl_and_grant_option_are_rejected(self):
        app, migrator = security.APP, security.MIGRATOR
        for index, entry in (
            (0, [app, "CREATE", False, "itprovision"]),
            (1, [app, "CREATE", False, migrator]),
            (3, [app, "TRUNCATE", False, migrator]),
            (3, [app, "SELECT", True, migrator]),
        ):
            with self.subTest(entry=entry):
                original = self.objects[index]["grants"]
                with patch.dict(self.objects[index], grants=original + [entry]):
                    self.assert_rejected("ACL")

    def test_worker_missing_update_or_sequence_usage_is_rejected(self):
        for index, right in ((3, "UPDATE"), (5, "USAGE")):
            with self.subTest(right=right):
                grants = [g for g in self.objects[index]["grants"] if g[1] != right]
                with patch.dict(self.objects[index], grants=grants):
                    self.assert_rejected("ACL")

    def test_ledger_writes_and_column_grants_are_rejected(self):
        for right in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            with self.subTest(right=right):
                with patch.dict(self.objects[4], grants=self.objects[4]["grants"] +
                                [[security.APP, right, False, security.MIGRATOR]]):
                    self.assert_rejected("ACL")
        self.objects.append(item("column", "schema_migrations.version", security.MIGRATOR,
                                 (security.APP, "UPDATE")))
        self.assert_rejected("права column")

    def test_unsafe_defaults_and_definer_routine_are_rejected(self):
        with patch.dict(self.defaults[0], grants=[[0, "EXECUTE", False]]):
            self.assert_rejected("default privileges")
        self.unexpected_catalog = (1,)
        self.assert_rejected("SECURITY DEFINER")
