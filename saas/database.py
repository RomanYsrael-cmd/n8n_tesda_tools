from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


class SaaSDatabase:
    def __init__(self, url: str):
        self.pool = ConnectionPool(
            url, min_size=1, max_size=6,
            kwargs={"row_factory": dict_row, "options": "-c search_path=tesda_tools"},
        )

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self.pool.connection() as conn:
            yield conn

    def user_for_token(self, uid: str, email: str, name: str, admin_email: str) -> dict:
        role = "admin" if email.lower() == admin_email else "user"
        with self.connection() as conn:
            user = conn.execute("""
              INSERT INTO saas_users(firebase_uid,email,display_name,role) VALUES(%s,%s,%s,%s)
              ON CONFLICT(firebase_uid) DO UPDATE SET email=excluded.email, display_name=excluded.display_name,
                role=excluded.role,last_login_at=now() RETURNING *
            """, (uid, email.lower(), name or "", role)).fetchone()
            conn.execute("INSERT INTO saas_subscriptions(user_id) VALUES(%s) ON CONFLICT DO NOTHING", (user["id"],))
            return user

    def create_session(self, user_id: int, session_id: uuid.UUID, expires_at: datetime) -> None:
        with self.connection() as conn:
            conn.execute(
                "INSERT INTO saas_sessions(session_id,user_id,expires_at) VALUES(%s,%s,%s)",
                (session_id, user_id, expires_at),
            )
            conn.execute("DELETE FROM saas_sessions WHERE expires_at < now() OR revoked_at < now() - interval '30 days'")

    def session_user(self, session_id: uuid.UUID, user_id: int) -> dict | None:
        with self.connection() as conn:
            return conn.execute(
                "SELECT u.id,u.firebase_uid,u.email,u.display_name,u.role FROM saas_sessions s "
                "JOIN saas_users u ON u.id=s.user_id "
                "WHERE s.session_id=%s AND s.user_id=%s AND s.revoked_at IS NULL "
                "AND s.expires_at>now() AND u.status='active'",
                (session_id, user_id),
            ).fetchone()

    def revoke_session(self, session_id: uuid.UUID, user_id: int) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE saas_sessions SET revoked_at=now() "
                "WHERE session_id=%s AND user_id=%s AND revoked_at IS NULL",
                (session_id, user_id),
            )

    def jobs(self, user_id: int) -> list[dict]:
        with self.connection() as conn:
            return conn.execute("SELECT * FROM saas_jobs WHERE user_id=%s ORDER BY created_at DESC", (user_id,)).fetchall()

    def user_email(self, user_id: int) -> str:
        with self.connection() as conn:
            row = conn.execute("SELECT email FROM saas_users WHERE id=%s", (user_id,)).fetchone()
            return row["email"] if row else ""

    def job(self, job_id: str, user_id: int | None = None) -> dict | None:
        query, args = "SELECT * FROM saas_jobs WHERE id=%s", [job_id]
        if user_id is not None:
            query += " AND user_id=%s"; args.append(user_id)
        with self.connection() as conn:
            return conn.execute(query, args).fetchone()

    def create_job(self, job_id: str, user_id: int, tool: str, filename: str, key: str) -> None:
        with self.connection() as conn:
            conn.execute("INSERT INTO saas_jobs(id,user_id,tool,filename,input_key) VALUES(%s,%s,%s,%s,%s)",
                         (job_id, user_id, tool, filename, key))
            conn.execute("INSERT INTO saas_job_events(job_id,stage,message) VALUES(%s,'upload','Upload stored securely')", (job_id,))

    def events(self, job_id: str, after: int = 0) -> list[dict]:
        with self.connection() as conn:
            return conn.execute("SELECT * FROM saas_job_events WHERE job_id=%s AND id>%s ORDER BY id", (job_id, after)).fetchall()

    def cancel(self, job_id: str, user_id: int) -> bool:
        with self.connection() as conn:
            row = conn.execute("UPDATE saas_jobs SET cancel_requested=true,updated_at=now() WHERE id=%s AND user_id=%s AND status NOT IN ('success','failed','cancelled') RETURNING id", (job_id,user_id)).fetchone()
            return bool(row)

    def delete_job(self, job_id: str, user_id: int) -> bool:
        with self.connection() as conn:
            return bool(conn.execute("DELETE FROM saas_jobs WHERE id=%s AND user_id=%s RETURNING id",(job_id,user_id)).fetchone())

    def resume(self, job_id: str, user_id: int, mode: str = "saved") -> bool:
        if mode not in {"saved", "fresh"}:
            return False
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT payload FROM saas_jobs WHERE id=%s AND user_id=%s "
                "AND status IN ('paused','failed','cancelled') AND stage='generation'",
                (job_id, user_id),
            ).fetchone()
            if not existing:
                return False
            has_checkpoint = bool((existing.get("payload") or {}).get("checkpoint_available"))
            effective_mode = mode if mode == "fresh" or has_checkpoint else "fresh"
            if effective_mode == "fresh" and mode == "saved":
                message = "Queued to restart generation from the approved plan"
            elif effective_mode == "saved":
                message = "Queued to resume from the saved checkpoint"
            else:
                message = "Queued to regenerate everything from the approved plan"
            row = conn.execute("""UPDATE saas_jobs SET status='queued',cancel_requested=false,message=%s,error=NULL,finished_at=NULL,
              payload=jsonb_set(COALESCE(payload,'{}'::jsonb),'{generation_mode}',to_jsonb(%s::text),true),updated_at=now()
              WHERE id=%s AND user_id=%s AND status IN ('paused','failed','cancelled') AND stage='generation' RETURNING id""",(message,effective_mode,job_id,user_id)).fetchone()
            if row:
                # A fresh regeneration starts a new activity timeline. Remove the
                # prior LLM request/response/diagnostic events and detailed stage
                # snapshots; keep upload, planning, and generation history so the
                # job remains auditable.
                if effective_mode == "fresh":
                    conn.execute(
                        "DELETE FROM saas_job_events "
                        "WHERE job_id=%s AND (stage IN ('llm', 'llm_progress', 'stage') "
                        "OR detail->>'kind' IN ('llm', 'llm_progress', 'stage'))",
                        (job_id,),
                    )
                conn.execute("INSERT INTO saas_job_events(job_id,stage,message,detail) VALUES(%s,'generation',%s,%s)",
                             (job_id, message, json.dumps({"mode": effective_mode})))
            return bool(row)

    def return_to_plan(self, job_id: str, user_id: int) -> bool:
        with self.connection() as conn:
            return bool(conn.execute("""UPDATE saas_jobs SET status='review',stage='planning',progress=25,cancel_requested=true,
              message='Returned to planning',error=NULL,updated_at=now() WHERE id=%s AND user_id=%s AND status NOT IN ('success','finished') RETURNING id""",(job_id,user_id)).fetchone())

    def claim(self) -> dict | None:
        lease_token = uuid.uuid4()
        with self.connection() as conn:
            return conn.execute("""
              UPDATE saas_jobs SET status='running',worker_lease_token=%s,
                lease_expires_at=now()+interval '90 seconds',heartbeat_at=now(),
                message=CASE WHEN stage='generation' THEN 'Generating documents' ELSE 'Reading syllabus' END,updated_at=now()
              WHERE id=(SELECT id FROM saas_jobs
                WHERE status='queued'
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
              RETURNING *
            """, (lease_token,)).fetchone()

    def recover_expired_jobs(self) -> None:
        with self.connection() as conn:
            conn.execute("""
              UPDATE saas_jobs SET status='queued',worker_lease_token=NULL,lease_expires_at=NULL,heartbeat_at=NULL,
                message='Worker restarted; retrying the saved syllabus',updated_at=now()
              WHERE status='running' AND (lease_expires_at IS NULL OR lease_expires_at<now()) AND stage<>'generation'
            """)
            conn.execute("""
              UPDATE saas_jobs SET status='failed',worker_lease_token=NULL,lease_expires_at=NULL,heartbeat_at=NULL,
                message='Worker restarted during generation; choose how to continue',
                error='Generation was interrupted by worker replacement',finished_at=now(),updated_at=now(),
                payload=jsonb_set(COALESCE(payload,'{}'::jsonb),'{checkpoint_available}','false'::jsonb,true)
              WHERE status='running' AND (lease_expires_at IS NULL OR lease_expires_at<now()) AND stage='generation'
            """)

    def heartbeat_job(self, job_id: str, lease_token: uuid.UUID) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "UPDATE saas_jobs SET heartbeat_at=now(),lease_expires_at=now()+interval '90 seconds',updated_at=now() "
                "WHERE id=%s AND status='running' AND worker_lease_token=%s RETURNING id",
                (job_id, lease_token),
            ).fetchone()
            return bool(row)

    def release_job(self, job_id: str, lease_token: uuid.UUID) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE saas_jobs SET worker_lease_token=NULL,lease_expires_at=NULL,heartbeat_at=NULL "
                "WHERE id=%s AND worker_lease_token=%s",
                (job_id, lease_token),
            )

    def approve(self, job_id: str, user_id: int, payload: dict) -> bool:
        with self.connection() as conn:
            row = conn.execute("""UPDATE saas_jobs SET status='queued',stage='generation',progress=25,
              message='Approved and queued for generation',payload=%s,cancel_requested=false,error=NULL,finished_at=NULL,updated_at=now()
              WHERE id=%s AND user_id=%s AND status='review' RETURNING id""",
              (json.dumps(payload), job_id, user_id)).fetchone()
            if row: conn.execute("INSERT INTO saas_job_events(job_id,stage,message) VALUES(%s,'generation','Plan approved; generation queued')", (job_id,))
            return bool(row)

    def save_plan(self, job_id: str, user_id: int, payload: dict) -> bool:
        with self.connection() as conn:
            row = conn.execute("""UPDATE saas_jobs SET payload=%s,message='Plan saved. Review it, then approve when ready.',updated_at=now()
              WHERE id=%s AND user_id=%s AND status='review' RETURNING id""",
              (json.dumps(payload), job_id, user_id)).fetchone()
            if row:
                conn.execute("INSERT INTO saas_job_events(job_id,stage,message) VALUES(%s,'review','Planning changes saved')", (job_id,))
            return bool(row)

    def update(self, job_id: str, lease_token: uuid.UUID | None = None, **values: Any) -> bool:
        allowed = {"status","stage","progress","message","output_key","error","payload","finished_at"}
        clean = {k: v for k,v in values.items() if k in allowed}
        if not clean: return False
        parts, args = [], []
        for key, value in clean.items():
            parts.append(f"{key}=%s"); args.append(json.dumps(value) if key == "payload" else value)
        args.append(job_id)
        where = "id=%s"
        if lease_token is not None:
            where += " AND worker_lease_token=%s AND status='running'"
            args.append(lease_token)
        with self.connection() as conn:
            row = conn.execute(f"UPDATE saas_jobs SET {','.join(parts)},updated_at=now() WHERE {where} RETURNING id", args).fetchone()
            return bool(row)

    def event(self, job_id: str, stage: str, message: str, level: str="info", detail: dict | None=None,
              lease_token: uuid.UUID | None=None) -> None:
        with self.connection() as conn:
            if lease_token is not None and not conn.execute(
                "SELECT 1 FROM saas_jobs WHERE id=%s AND worker_lease_token=%s",
                (job_id, lease_token),
            ).fetchone():
                return
            conn.execute("INSERT INTO saas_job_events(job_id,level,stage,message,detail) VALUES(%s,%s,%s,%s,%s)",
                         (job_id, level, stage, message, json.dumps(detail or {})))
