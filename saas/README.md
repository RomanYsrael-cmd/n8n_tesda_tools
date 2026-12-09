# SaaS deployment

The SaaS runtime is released as two components through the Roman Infrastructure
release controller: the FastAPI web application and the background worker. The
production service uses its own PostgreSQL database and role on RomanLMS's
PostgreSQL 18 host, its own Docker bridge network, Firebase authentication, and
private Cloudflare R2 storage. It does not use the RomanLMS application database
or credentials.

## Application behavior

- `/login` signs users in through Firebase. The server verifies token revocation
  and verified-email status before issuing a secure, HTTP-only session cookie.
- `/app` and all job routes require a live database-backed session. Logout
  revokes the session server-side.
- Uploaded DOCX files and generated ZIP files are stored under user-scoped R2
  keys. The database stores job records, progress events, worker leases, and
  session state. Downloads use short-lived signed URLs.
- Worker claims use PostgreSQL row locks and expiring leases. Interrupted
  normalization jobs are retried from the stored source. Interrupted generation
  jobs become visible failures so the user can choose how to continue.
- Flyway versioned SQL under `saas/migrations/` owns the SaaS schema. Web and
  worker startup never creates or alters production tables.
- PayMongo webhook events are accepted only after signature verification and
  are stored idempotently. No payment transaction is required for acceptance.

## Production secret references

Production values are managed outside Git under the protected application
directory `/etc/roman-platform/tesda-tools/`. The release registry references
these root-managed files by path; it contains no values:

- `web.env` and `worker.env`: the app's PostgreSQL URL; the web file also
  carries the private metrics token and generated session signing key.
- `database.env`: controller-owned PostgreSQL database verification credentials.
- `migration.env`: dedicated Flyway login, separate from the runtime role.
- `writer-observer.env`: read-only role used to verify application writers.
- `web.json`: Firebase web configuration, R2 credentials, and optional
  PayMongo settings.
- `worker.json`: R2, LLM, and optional SMTP settings. It does not contain the
  Firebase service account or web session signing key.
- `firebase-service-account.json`: Firebase Admin SDK service account.
- `monitoring.env`: the private application metrics token used by the
  host-side Prometheus textfile collector.

The files are root-owned with restrictive permissions. They must not be copied
into the repository, Docker build context, image, or CI logs. The application
expects Firebase, PostgreSQL, and R2 settings at startup. SMTP and PayMongo are
optional until their production configuration is approved.

`web.json` contains `application.public_base_url`, `application.admin_email`,
Firebase `project_id`, `web_api_key`, and
`service_account_json_path`, plus R2 `account_id`, `bucket`, `access_key_id`,
and `secret_access_key`. The service-account path is
`/run/secrets/firebase-service-account.json`. `worker.json` contains the same
public URL and R2 settings plus `platform_llm.base_url`, `model`, and `api_key`.
The runtime PostgreSQL URL and metrics token come from the protected env files,
not these JSON files.

## Release and rollback

The `main` branch CI runs the full Python test suite, compiles the application,
checks Compose syntax, and builds the production application and Flyway images. Production builds
publish immutable image digests through the Roman Infrastructure reusable
workflow. The manual release workflow is restricted to the registered owner,
the `main` branch, the pinned infrastructure workflow SHA, and the exact
registered confirmation phrase. The server controller stages both components,
checks database and route readiness, then switches the managed Nginx include in
one reload. It retains the prior release for the registered rollback action.

The current Cloudflare Tunnel continues to route `tools.romanlms.com` to the
private loopback Nginx listener at `127.0.0.1:7080`. No application port is
published to the public network. Database migrations are forward-only; an app
rollback does not reverse SQL.

## Local container smoke run

Create local-only `./.secrets/web.json`, `./.secrets/worker.json`, and the
Firebase service-account file,
then run:

```sh
docker compose -f docker-compose.saas.yml config --quiet
docker compose -f docker-compose.saas.yml up --build
```

The compose file is for local smoke runs. Production deployments use the
Roman Infrastructure controller and do not read local `.secrets` files.
