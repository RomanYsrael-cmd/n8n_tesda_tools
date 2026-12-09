from pathlib import Path

from saas.database import SaaSDatabase


ROOT = Path(__file__).resolve().parents[2]


def test_flyway_migrations_are_versioned_and_grant_runtime_only_data_access():
    migrations = sorted((ROOT / "saas" / "migrations").glob("V*__*.sql"))
    assert [path.name for path in migrations] == [
        "V1__initial_saas_schema.sql",
        "V2__durable_sessions_and_worker_leases.sql",
    ]
    initial = migrations[0].read_text(encoding="utf-8")
    sessions = migrations[1].read_text(encoding="utf-8")
    assert "CREATE SCHEMA IF NOT EXISTS tesda_tools AUTHORIZATION tesda_tools_owner" in initial
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" in initial
    assert "TO tesda_tools_app" in initial
    assert "CREATE TABLE tesda_tools.saas_sessions" in sessions
    assert "worker_lease_token UUID" in sessions


def test_job_claims_use_expiring_leases_and_skip_locked_rows():
    source = (ROOT / "saas" / "database.py").read_text(encoding="utf-8")
    assert "FOR UPDATE SKIP LOCKED" in source
    assert "lease_expires_at=now()+interval '90 seconds'" in source
    assert "worker_lease_token=%s AND status='running'" in source
    assert "def recover_expired_jobs" in source
    assert "db.migrate()" not in source
