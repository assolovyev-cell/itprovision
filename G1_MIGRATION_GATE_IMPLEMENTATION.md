# G1-MIG-01 — Centralized Migration Gate

**Candidate archive:** ITProvision_0.7.1-dev_g1-mig-01_candidate.zip  
**Candidate SHA256:** 5f0e79417f1191401b7617feb9224cd6ca9103e1ee06e1ca8722a768c0b29627  
**Base archive SHA256:** f954c4a7428b4229bde23a2aa6c81abda96120cbe39e430a0a5fd6f035564487  
**Status:** implementation candidate prepared; not runtime-tested; not accepted for production.

## Implemented changes

- Added an explicit active migration allowlist for 001–010. Missing or extra SQL files fail closed before opening a database connection.
- Added read-only `assert_schema_ready()`: checks the migration ledger and existing schema-drift guards; it never applies SQL.
- Removed `migrate()` from Worker and import/matching/pricing CLI startup paths.
- Added the dedicated `python -m run_migrations` entrypoint.
- Added a one-shot migration service to the development/app Compose profile; API, Scheduler, Worker and importer wait for successful completion.
- Standardized the production migration service on the dedicated entrypoint.
- Added migration-gate contract tests (not executed).

## Boundaries preserved

- Migrations 001–010 are byte-for-byte unchanged.
- No migrations 011–014 were created or placed in `migrations/`.
- No SQL, Docker, PostgreSQL, tests, production services, external provider or Creatium were run or accessed.
- No production configuration, tax methodology, public API or business rules were changed.

## Static preflight

- ZIP integrity and base SHA256: PASS.
- Python AST parse for changed Python files: PASS.
- YAML parse for both Compose files: PASS.
- Compose dependency inspection: PASS; each app service depends on the one-shot migration service.
- Source-level checks: PASS; Worker and CLI entrypoints no longer call `migrate()`.
- Migration SQL byte comparison: PASS for all ten files.

## Remaining verification before acceptance

Run the new tests, existing unit suite and isolated PostgreSQL integration suite on a disposable test database. Inspect PostgreSQL role separation independently; the previously observed superuser privileges of role `itprovision` are not remediated by this change.

## Repository note

The repository currently stores the original Backend as a single ZIP archive. This commit records the candidate and its checks on `feature/g1-mig-01`; the updated candidate ZIP and unified patch are supplied as separate downloadable artifacts in the project conversation. The `main` branch is untouched.
