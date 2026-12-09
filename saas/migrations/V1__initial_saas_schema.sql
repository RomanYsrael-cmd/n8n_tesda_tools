CREATE SCHEMA IF NOT EXISTS tesda_tools AUTHORIZATION tesda_tools_owner;

CREATE TABLE tesda_tools.saas_users (
  id BIGSERIAL PRIMARY KEY,
  firebase_uid TEXT UNIQUE NOT NULL,
  email TEXT UNIQUE NOT NULL,
  display_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_login_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tesda_tools.saas_subscriptions (
  user_id BIGINT PRIMARY KEY REFERENCES tesda_tools.saas_users(id) ON DELETE CASCADE,
  plan TEXT NOT NULL DEFAULT 'free',
  status TEXT NOT NULL DEFAULT 'active',
  paymongo_customer_id TEXT,
  paymongo_subscription_id TEXT,
  current_period_end TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tesda_tools.saas_jobs (
  id UUID PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES tesda_tools.saas_users(id) ON DELETE CASCADE,
  tool TEXT NOT NULL CHECK (tool IN ('module','cblm')),
  filename TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  stage TEXT NOT NULL DEFAULT 'upload',
  progress INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT '',
  input_key TEXT NOT NULL,
  output_key TEXT,
  error TEXT,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  cancel_requested BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
CREATE INDEX saas_jobs_user_created ON tesda_tools.saas_jobs(user_id, created_at DESC);
CREATE INDEX saas_jobs_claim ON tesda_tools.saas_jobs(status, created_at) WHERE status='queued';

CREATE TABLE tesda_tools.saas_job_events (
  id BIGSERIAL PRIMARY KEY,
  job_id UUID NOT NULL REFERENCES tesda_tools.saas_jobs(id) ON DELETE CASCADE,
  level TEXT NOT NULL DEFAULT 'info',
  stage TEXT NOT NULL,
  message TEXT NOT NULL,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX saas_events_job_id ON tesda_tools.saas_job_events(job_id, id);

CREATE TABLE tesda_tools.saas_webhook_events (
  provider TEXT NOT NULL,
  external_id TEXT NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  payload JSONB NOT NULL,
  PRIMARY KEY(provider, external_id)
);

GRANT USAGE ON SCHEMA tesda_tools TO tesda_tools_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
  tesda_tools.saas_users,
  tesda_tools.saas_subscriptions,
  tesda_tools.saas_jobs,
  tesda_tools.saas_job_events,
  tesda_tools.saas_webhook_events
TO tesda_tools_app;
GRANT USAGE, SELECT ON SEQUENCE
  tesda_tools.saas_users_id_seq,
  tesda_tools.saas_job_events_id_seq
TO tesda_tools_app;
