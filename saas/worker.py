from __future__ import annotations

import json
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import shutil
import signal
import sys
import threading
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from app.extraction import extract_syllabus
from app.config import Settings
from app.database import Database
from app.providers import OpenAICompatibleProvider
from app.schemas import JobStatus, NormalizedSyllabus
from app.services import GenerationService
from app.storage import ensure_layout, job_dir

from .config import load_config
from .database import SaaSDatabase
from .email import send_completed
from .storage import ObjectStore

if "/cblm" not in sys.path:
    sys.path.insert(0, "/cblm")


class WorkerLeaseLost(RuntimeError):
    pass


class WorkerState:
    def __init__(self):
        self.lock = threading.Lock()
        self.active: tuple[str, object] | None = None
        self.lease_lost = False
        self.last_db_ok = 0.0
        self.last_storage_ok = 0.0
        self.storage_checked_at = 0.0
        self.stopping = threading.Event()

    def set_active(self, job_id: str, token: object) -> None:
        with self.lock:
            self.active = (job_id, token)
            self.lease_lost = False

    def clear_active(self) -> None:
        with self.lock:
            self.active = None
            self.lease_lost = False

    def active_job(self):
        with self.lock:
            return self.active

    def mark_lease_lost(self) -> None:
        with self.lock:
            self.lease_lost = True

    def has_lost_lease(self) -> bool:
        with self.lock:
            return self.lease_lost

    def database_is_ready(self) -> bool:
        return time.monotonic() - self.last_db_ok < 30

    def storage_is_ready(self) -> bool:
        return self.last_storage_ok > 0 and time.monotonic() - self.last_storage_ok < 90


def _worker_watchdog(db: SaaSDatabase, store: ObjectStore, state: WorkerState) -> None:
    while not state.stopping.wait(10):
        try:
            with db.connection() as conn:
                conn.execute("SELECT 1 FROM saas_jobs LIMIT 0")
            state.last_db_ok = time.monotonic()
            if time.monotonic() - state.storage_checked_at >= 60:
                state.storage_checked_at = time.monotonic()
                state.last_storage_ok = time.monotonic() if store.health() else 0.0
            active = state.active_job()
            if active and not db.heartbeat_job(*active):
                state.mark_lease_lost()
        except Exception:
            continue


def _start_worker_health_server(state: WorkerState) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/health/worker":
                self.send_error(404)
                return
            healthy = state.database_is_ready() and state.storage_is_ready() and not state.has_lost_lease()
            body = b"worker-ok\n" if healthy else b"worker-unavailable\n"
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    address = os.getenv("TESDA_BIND_ADDRESS", "127.0.0.1")
    port = int(os.getenv("TESDA_PORT", "8080"))
    server = ThreadingHTTPServer((address, port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="tesda-worker-health", daemon=True)
    thread.start()
    return server


async def run_with_live_sync(coro, db: SaaSDatabase, local_db, job_id: str, runtime: Path, tool: str,
                             lease_token, worker_state: WorkerState, cancel_active=None, live_for=None) -> None:
    """Run a local engine while copying its safe progress and JSON logs to SaaS."""
    task = asyncio.create_task(coro); stage_state: dict[str, tuple] = {}; seen_logs: set[str] = set(); live_state: dict[str, dict] = {}; cancel_sent = False
    while not task.done():
        local_job = local_db.get_job(job_id) or {}; stages = local_db.stages(job_id)
        local_message = local_job.get("message") or "Generating documents"
        # Surface the long, non-LLM part of a run instead of leaving the UI at
        # “generation” while DOCX files are assembled, rendered, and packaged.
        assembly_words = ("assembling", "validating", "packaging", "rendering")
        cloud_stage = "assembly" if any(word in local_message.lower() for word in assembly_words) else "generation"
        if not worker_state.has_lost_lease():
            if not db.update(job_id, lease_token=lease_token, stage=cloud_stage,
                             progress=max(25, int(local_job.get("progress") or 0)), message=local_message):
                worker_state.mark_lease_lost()
        cloud_job = db.job(job_id)
        if not cloud_job or cloud_job.get("cancel_requested") or worker_state.has_lost_lease():
            local_db.set_control(job_id, cancel=True)
            if not cancel_sent and cancel_active:
                cancel_sent = True
                try:
                    results = await cancel_active()
                    db.event(job_id, "generation", "Cancellation requested for active provider requests", detail={"kind": "cancellation", "results": results}, lease_token=lease_token)
                except Exception as exc:
                    db.event(job_id, "generation", "Provider cancellation request failed", "warning", lease_token=lease_token)
        for stage in stages:
            key = ":".join(str(stage.get(k, 0)) for k in (("lesson_number","lo_number")[tool=="cblm"], ("actual_week","topic_number")[tool=="cblm"], "stage"))
            value = (stage.get("status"), stage.get("attempts"), stage.get("message"))
            if stage_state.get(key) != value:
                stage_state[key] = value; db.event(job_id, "stage", stage.get("message") or stage.get("stage", "Stage updated"), detail={"kind":"stage","tool":tool, **stage}, lease_token=lease_token)
        # Relay compact streaming telemetry while a request is active. Store
        # only new text since the previous tick so the SaaS event log does not
        # repeatedly persist the complete response body.
        if live_for:
            active_ids: set[str] = set()
            for live in live_for(job_id):
                live_id = str(live.get("id") or "")
                if not live_id:
                    continue
                active_ids.add(live_id)
                previous = live_state.get(live_id, {})
                content = str(live.get("content") or "")
                previous_length = int(previous.get("content_length", 0))
                delta = content[previous_length:] if previous_length <= len(content) else content
                snapshot = {
                    "kind": "llm_progress", "id": live_id,
                    "label": "response", "status": live.get("status", "receiving"),
                    "lesson": live.get("lesson"), "week": live.get("week"),
                    "lo": live.get("lo"), "topic": live.get("topic"),
                    "stage": live.get("stage"), "attempt": live.get("attempt"),
                    "request_id": live.get("request_id", ""),
                    "content_delta": delta,
                    "output_characters": live.get("output_characters", len(content)),
                    "output_tokens_estimate": live.get("output_tokens_estimate", 0),
                    "prompt_characters": live.get("prompt_characters", 0),
                    "prompt_tokens_estimate": live.get("prompt_tokens_estimate", 0),
                    "reasoning_characters": live.get("reasoning_characters", 0),
                    "elapsed_seconds": live.get("elapsed_seconds", 0),
                    "tokens_per_second": live.get("tokens_per_second", 0),
                    "usage": live.get("usage"),
                }
                signature = tuple(snapshot.get(key) for key in ("status", "output_characters", "output_tokens_estimate", "elapsed_seconds", "tokens_per_second", "request_id", "usage"))
                if delta or signature != previous.get("signature"):
                    db.event(job_id, "llm_progress", f"Live LLM output: {live.get('stage', 'request')}", detail=snapshot, lease_token=lease_token)
                live_state[live_id] = {"content_length": len(content), "signature": signature}
        for folder in (runtime / "JSON Dump" / "Success", runtime / "JSON Dump" / "Failed"):
            if not folder.exists(): continue
            for path in folder.glob(f"{job_id}*.json"):
                marker=str(path)
                if marker in seen_logs: continue
                seen_logs.add(marker)
                try: content=path.read_text(encoding="utf-8")[:250000]
                except Exception: continue
                label="response" if "response" in path.name else "request" if "request" in path.name else "diagnostic"
                db.event(job_id, "llm", f"LLM {label}: {path.name}", detail={"kind":"llm","label":label,"filename":path.name,"content":content}, lease_token=lease_token)
        await asyncio.sleep(1)
    await task


def process(db: SaaSDatabase, store: ObjectStore, cfg, job: dict, worker_state: WorkerState) -> None:
    job_id, user_id = str(job["id"]), job["user_id"]
    lease_token = job["worker_lease_token"]
    worker_state.set_active(job_id, lease_token)
    def update(**values):
        if worker_state.has_lost_lease() or not db.update(job_id, lease_token=lease_token, **values):
            raise WorkerLeaseLost("Worker lease was lost")
    def event(stage: str, message: str, level: str="info", detail: dict | None=None):
        if worker_state.has_lost_lease():
            raise WorkerLeaseLost("Worker lease was lost")
        db.event(job_id, stage, message, level, detail, lease_token=lease_token)
    # Checkpoints are disposable worker-local state. Database recovery clears
    # the checkpoint flag after container loss and resumes from the saved plan.
    checkpoint_root = Path(os.getenv("TESDA_CHECKPOINT_ROOT", "/var/lib/tesda/checkpoints"))
    work = checkpoint_root / job_id
    work.mkdir(parents=True, exist_ok=True)
    successful = False
    try:
        generation_mode = (job.get("payload") or {}).get("generation_mode", "saved")
        if job["stage"] == "generation" and generation_mode == "fresh":
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)
        source = work / job["filename"]
        store.download(job["input_key"], source)
        cloud_job = db.job(job_id)
        if not cloud_job:
            raise WorkerLeaseLost("Job was removed while processing")
        if cloud_job["cancel_requested"]:
            update(status="cancelled", stage="cancelled", message="Cancelled", finished_at=datetime.now(UTC)); return
        if job["stage"] == "generation":
            successful = generate(db, store, cfg, job, source, work, lease_token, worker_state)
            return
        if job["tool"] == "cblm":
            from cblm_app.extraction import extract_cblm_plan
            plan = extract_cblm_plan(source)
        else:
            plan = extract_syllabus(source)
        plan_path = work / "normalized-syllabus.json"
        plan_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        output_key = f"users/{user_id}/jobs/{job_id}/normalized-syllabus.json"
        store.upload(output_key, plan_path, "application/json")
        update(status="review", stage="planning", progress=25,
                  message="Syllabus normalized and ready for review", output_key=output_key,
                  payload={"normalized": plan.model_dump(mode="json")})
        event("planning", "Normalization complete; awaiting your approval")
    except WorkerLeaseLost:
        return
    except Exception as exc:
        failed_stage = "generation" if job.get("stage") == "generation" else "normalization"
        try:
            update(status="failed", stage=failed_stage,
                   message="Generation failed" if failed_stage == "generation" else "Syllabus could not be normalized",
                   error=f"Processing failed: {type(exc).__name__}", finished_at=datetime.now(UTC))
            event(failed_stage, f"Processing failed: {type(exc).__name__}", "error")
        except WorkerLeaseLost:
            return
        recipient = db.user_email(user_id)
        if recipient:
            try: send_completed(cfg, recipient, job["filename"], f"{cfg.public_url}/app/jobs/{job_id}", False)
            except Exception: event("notification", "Email notification failed", "warning")
    finally:
        # Normalization is disposable; successful generation checkpoints are
        # also no longer needed. Failed generation checkpoints are retained.
        if successful or job["stage"] != "generation":
            shutil.rmtree(work, ignore_errors=True)
        worker_state.clear_active()
        db.release_job(job_id, lease_token)


def generate(db: SaaSDatabase, store: ObjectStore, cfg, job: dict, source: Path, work: Path,
             lease_token, worker_state: WorkerState) -> bool:
    if not cfg.llm_base_url or not cfg.llm_model:
        raise RuntimeError("The platform-managed LLM is not configured")
    job_id, user_id = str(job["id"]), job["user_id"]
    checkpoint_payload = dict(job.get("payload") or {})
    checkpoint_payload["checkpoint_available"] = True
    if worker_state.has_lost_lease() or not db.update(job_id, lease_token=lease_token, payload=checkpoint_payload):
        raise WorkerLeaseLost("Worker lease was lost")
    runtime = work / "runtime"; provider = lambda: OpenAICompatibleProvider(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model)
    if job["tool"] == "module":
        ensure_layout(runtime); local_db = Database(runtime / "module-builder.sqlite3"); local_db.migrate()
        if not local_db.get_job(job_id):
            local_db.create_job(job_id, job["filename"])
        plan = NormalizedSyllabus.model_validate(job["payload"]["normalized"])
        local_db.update_job(job_id, status=JobStatus.APPROVED, normalized_json=plan.model_dump_json(), control_json='{"post_call_concurrency":1}')
        folder = job_dir(runtime, job_id, JobStatus.APPROVED); folder.mkdir(parents=True, exist_ok=True)
        if not (folder / source.name).exists(): shutil.copy2(source, folder / source.name)
        settings = Settings(data_root=runtime, template=Path("/templates/Module Template.docx"), use_n8n=False).resolved()
        service = GenerationService(settings, local_db, provider)
        asyncio.run(run_with_live_sync(service.run_auto(job_id), db, local_db, job_id, runtime, "module", lease_token,
                                       worker_state, lambda: service.cancel_active_requests(job_id), service.live_for))
        result = local_db.get_job(job_id)
        if result["status"] in {JobStatus.CANCELLED, JobStatus.PAUSED}:
            db_status = "cancelled" if result["status"] == JobStatus.CANCELLED else "paused"
            if not db.update(job_id, lease_token=lease_token, status=db_status, stage="generation", message="Stopped after the current request; completed work was preserved", error=None):
                raise WorkerLeaseLost("Worker lease was lost")
            db.event(job_id, "generation", "Generation stopped by the user; completed work was preserved", detail={"status": db_status}, lease_token=lease_token)
            return False
        if result["status"] != JobStatus.SUCCESS: raise RuntimeError(result.get("error") or "Module generation failed")
        result_dir = job_dir(runtime, job_id, JobStatus.SUCCESS)
    else:
        from cblm_app.database import CBLMDatabase
        from cblm_app.schemas import CBLMPlan
        from cblm_app.service import CBLMGenerationService
        from cblm_app.storage import ensure_layout as ensure_cblm, job_dir as cblm_dir
        ensure_cblm(runtime); local_db=CBLMDatabase(runtime / "cblm.sqlite3"); local_db.migrate()
        if not local_db.get_job(job_id): local_db.create_job(job_id,job["filename"])
        # Key Facts is complete before the topic follow-up calls begin. Allow
        # the independent Self Check and Task Sheet requests to overlap, with
        # a bounded global limit of four provider calls.
        plan=CBLMPlan.model_validate(job["payload"]["normalized"]); local_db.update_job(job_id,status="approved",plan_json=plan.model_dump_json(),control_json='{"concurrency":4}')
        folder=cblm_dir(runtime,job_id,"approved"); folder.mkdir(parents=True, exist_ok=True)
        if not (folder/source.name).exists(): shutil.copy2(source,folder/source.name)
        service=CBLMGenerationService(runtime,Path("/cblm/Templates"),Path("/cblm/Prompts.xlsx"),local_db,provider)
        asyncio.run(run_with_live_sync(service.run(job_id), db, local_db, job_id, runtime, "cblm", lease_token,
                                       worker_state, lambda: service.cancel_active_requests(job_id), service.live_for)); result=local_db.get_job(job_id)
        if result["status"] in {"paused", "cancelled"}:
            db_status = result["status"]
            if not db.update(job_id, lease_token=lease_token, status=db_status, stage="generation", message="Stopped after the current request; completed work was preserved", error=None):
                raise WorkerLeaseLost("Worker lease was lost")
            db.event(job_id, "generation", "Generation stopped by the user; completed work was preserved", detail={"status": db_status}, lease_token=lease_token)
            return False
        if result["status"] != "success": raise RuntimeError(result.get("error") or "CBLM generation failed")
        result_dir=cblm_dir(runtime,job_id,"success")
    archives=list(result_dir.glob("*.zip"))
    if not archives: raise RuntimeError("Generation completed without a deliverable ZIP")
    output_key=f"users/{user_id}/jobs/{job_id}/output/{archives[0].name}"
    store.upload(output_key,archives[0],"application/zip")
    if worker_state.has_lost_lease() or not db.update(job_id, lease_token=lease_token, status="success",stage="complete",progress=100,message="Documents are ready",output_key=output_key,finished_at=datetime.now(UTC)):
        raise WorkerLeaseLost("Worker lease was lost")
    db.event(job_id,"complete","Generation and document validation completed", lease_token=lease_token)
    recipient = db.user_email(user_id)
    if recipient:
        try: send_completed(cfg, recipient, job["filename"], f"{cfg.public_url}/app/jobs/{job_id}", True)
        except Exception: db.event(job_id, "notification", "Email notification failed", "warning", lease_token=lease_token)
    return True


def run() -> None:
    cfg = load_config(); db = SaaSDatabase(cfg.database_url); store = ObjectStore(cfg); state = WorkerState()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: state.stopping.set())
    signal.signal(signal.SIGINT, lambda _signum, _frame: state.stopping.set())
    state.storage_checked_at = time.monotonic()
    state.last_storage_ok = time.monotonic() if store.health() else 0.0
    health_server = _start_worker_health_server(state)
    watchdog = threading.Thread(target=_worker_watchdog, args=(db, store, state), name="tesda-worker-watchdog", daemon=True)
    watchdog.start()
    try:
        while not state.stopping.is_set():
            try:
                with db.connection() as conn:
                    conn.execute("SELECT 1 FROM saas_jobs LIMIT 0")
                state.last_db_ok = time.monotonic()
                db.recover_expired_jobs()
                job = db.claim()
                if job:
                    process(db, store, cfg, job, state)
                else:
                    state.stopping.wait(2)
            except Exception:
                state.stopping.wait(5)
    finally:
        state.stopping.set()
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    run()
