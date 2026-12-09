CREATE TABLE tesda_tools.saas_sessions (
  session_id UUID PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES tesda_tools.saas_users(id) ON DELETE CASCADE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ
);
CREATE INDEX saas_sessions_user_expiry ON tesda_tools.saas_sessions(user_id, expires_at);

ALTER TABLE tesda_tools.saas_jobs
  ADD COLUMN worker_lease_token UUID,
  ADD COLUMN lease_expires_at TIMESTAMPTZ,
  ADD COLUMN heartbeat_at TIMESTAMPTZ;
CREATE INDEX saas_jobs_expired_lease ON tesda_tools.saas_jobs(lease_expires_at)
  WHERE status='running';

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE tesda_tools.saas_sessions TO tesda_tools_app;
