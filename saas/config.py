from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class SaaSConfig:
    public_url: str
    admin_email: str
    session_secret: str
    firebase_project_id: str
    firebase_web_api_key: str
    firebase_service_account_path: str
    firebase_vapid_key: str
    database_url: str
    r2_endpoint: str
    r2_bucket: str
    r2_access_key: str
    r2_secret_key: str
    paymongo_public_key: str
    paymongo_secret_key: str
    paymongo_webhook_secret: str
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    from_email: str
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    metrics_token: str


def load_config() -> SaaSConfig:
    path = Path(os.getenv("TESDA_SAAS_CONFIG", "/run/secrets/saas.json"))
    if not path.is_file():
        raise RuntimeError(f"SaaS configuration is missing: {path}")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    app, pg, r2 = raw["application"], raw.get("postgres", {}), raw["r2"]
    firebase = raw.get("firebase", {}) or {}
    paymongo = raw.get("paymongo", {}) or {}
    email = raw.get("email", {}) or {}
    llm = raw.get("platform_llm", {}) or {}
    monitoring = raw.get("monitoring", {}) or {}
    role = os.getenv("TESDA_RUNTIME_COMPONENT", "web")
    if role not in {"web", "worker"}:
        raise RuntimeError("TESDA_RUNTIME_COMPONENT must be web or worker")
    required = {
        "application.public_base_url": app.get("public_base_url"),
        "postgres.database_url": os.getenv("TESDA_DATABASE_URL", pg.get("database_url")),
        "r2.account_id": r2.get("account_id"),
        "r2.bucket": r2.get("bucket"),
        "r2.access_key_id": r2.get("access_key_id"),
        "r2.secret_access_key": r2.get("secret_access_key"),
    }
    if role == "web":
        required.update({
            "application.admin_email": app.get("admin_email"),
            "application.session_secret": os.getenv("TESDA_SESSION_SECRET", app.get("session_secret")),
            "firebase.project_id": firebase.get("project_id"),
            "firebase.web_api_key": firebase.get("web_api_key"),
            "firebase.service_account_json_path": firebase.get("service_account_json_path"),
            "monitoring.metrics_token": os.getenv("TESDA_METRICS_TOKEN", monitoring.get("metrics_token")),
        })
    else:
        required.update({
            "platform_llm.base_url": llm.get("base_url"),
            "platform_llm.model": llm.get("model"),
            "platform_llm.api_key": llm.get("api_key"),
        })
    missing = [name for name, value in required.items() if not value or value == "later"]
    if missing:
        raise RuntimeError("Incomplete SaaS configuration: " + ", ".join(missing))
    public_url = app["public_base_url"].rstrip("/")
    parsed_url = urlsplit(public_url)
    if parsed_url.scheme != "https" or parsed_url.hostname != "tools.romanlms.com" or parsed_url.path:
        raise RuntimeError("application.public_base_url must be the HTTPS production origin")
    session_secret = os.getenv("TESDA_SESSION_SECRET", app.get("session_secret", ""))
    if role == "web" and len(session_secret.encode("utf-8")) < 32:
        raise RuntimeError("application.session_secret must contain at least 32 bytes")
    metrics_token = os.getenv("TESDA_METRICS_TOKEN", monitoring.get("metrics_token", ""))
    if role == "web" and len(str(metrics_token).encode("utf-8")) < 32:
        raise RuntimeError("monitoring.metrics_token must contain at least 32 bytes")
    return SaaSConfig(
        public_url=public_url, admin_email=app.get("admin_email", "").lower(),
        session_secret=session_secret, firebase_project_id=firebase.get("project_id", ""),
        firebase_web_api_key=firebase.get("web_api_key", ""),
        firebase_service_account_path=os.getenv("GOOGLE_APPLICATION_CREDENTIALS", firebase.get("service_account_json_path", "")),
        firebase_vapid_key=firebase.get("web_push_vapid_public_key", ""),
        database_url=os.getenv("TESDA_DATABASE_URL") or pg.get("database_url", ""),
        r2_endpoint=f"https://{r2['account_id']}.r2.cloudflarestorage.com", r2_bucket=r2["bucket"],
        r2_access_key=r2["access_key_id"], r2_secret_key=r2["secret_access_key"],
        paymongo_public_key=paymongo.get("public_key", ""), paymongo_secret_key=paymongo.get("secret_key", ""),
        paymongo_webhook_secret=paymongo.get("webhook_secret", ""), smtp_host=email.get("smtp_host", ""),
        smtp_port=int(email.get("smtp_port", 465)), smtp_username=email.get("smtp_username", ""),
        smtp_password=email.get("smtp_password", ""), from_email=email.get("from_email", ""),
        llm_base_url=llm.get("base_url", ""), llm_model=llm.get("model", ""), llm_api_key=llm.get("api_key", ""),
        metrics_token=metrics_token,
    )
