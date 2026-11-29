"""Local web service for the pinned Nextflow QC workflow."""

import argparse
import base64
import csv
import fcntl
import hmac
import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from box_export import export_report
from failure_diagnosis import MISSING_INPUTS, diagnose, log_evidence
from incident_search import find_incident, incident_evidence
from literature import research_flag
from qc_summary import DEFAULT_MODEL, InvalidReview, chat_completion, read_qc_facts, request_airway_review, request_review
from recovery_graph import recorded_recovery, recovery_graph
from recovery_memory import (
    ACTION as AIRWAY_PREFLIGHT, AUTHORISED_RECOVERY, BOOTSTRAP, airway_inputs_present,
    check_manifest_recovery, rebuild_airway_manifest,
)
from showcase.public import ASSETS as DEMO_ASSETS, send_asset
from sprite_tasks import hold

ROOT = Path(__file__).resolve().parent
JOB_ROUTE = re.compile(r"/api/jobs/([0-9a-f]{32})(?:/(report|resume|counts|effects|pca|box|similar-incident|recovery-graph))?")
REPORT = Path("results/multiqc_report.html")
FACTS = Path("results/multiqc_data/multiqc_data.json")
AIRWAY_ARTIFACTS = {
    "counts": ("gene-counts.tsv", "text/tab-separated-values"),
    "effects": ("differential-expression.tsv", "text/tab-separated-values"),
    "pca": ("pca.png", "image/png"),
}
MAX_ATTEMPTS = 3
SUBMITTED_TASK = re.compile(r"\[[a-f0-9]+/[a-f0-9]+\] Submitted process > (.+)")
AIRWAY_STRATEGIES = {"quality_control", "paired_differential_expression"}
GOAL_WORKFLOWS = {
    "yeast_quality_control": "qc",
    "quality_control": "airway",
    "paired_differential_expression": "airway",
}
PLANNING_INSTRUCTIONS = (
    "Plan an analysis of the pinned eight-sample public airway RNA-seq dataset. "
    "Choose quality_control for read quality and mapping summaries, or paired_differential_expression "
    "for those summaries plus the treated versus untreated comparison with a cell-line blocking term. "
    "Return a JSON object with exactly strategy and reason. "
    "If the goal falls outside either strategy, set strategy to unsupported and give a short reason. "
    "Do not propose other datasets, commands, or tools."
)
GOAL_PLANNING_INSTRUCTIONS = (
    "Return one JSON workflow plan for the goal. The only datasets are the pinned public yeast and airway reads. "
    "Strategy values: yeast_quality_control for yeast FastQC/MultiQC; quality_control for airway FastQC/Salmon; "
    "paired_differential_expression for airway treated versus untreated; unsupported for anything else. "
    "The goal decides the strategy. Use check_staged_inputs only for airway and only when the request contains "
    "a relevant verified_recovery object. Copy its id into lesson_used. Otherwise use standard and lesson_used null. "
    "Example: {\"strategy\":\"quality_control\",\"reason\":\"Check airway reads and mapping\","
    "\"preflight\":\"standard\",\"lesson_used\":null}. "
    "Return only strategy, reason, preflight, and lesson_used."
)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def interrupt(*_):
    raise KeyboardInterrupt


class Runner:
    def __init__(self, state, timeout):
        self.state = state
        self.timeout = timeout
        self.stopping = threading.Event()
        self.ready = threading.Event()
        self.model_url = os.getenv("QC_MODEL_BASE_URL")
        self.model_id = os.getenv("QC_MODEL_ID", DEFAULT_MODEL)
        self.model_key = os.getenv("QC_MODEL_API_KEY")
        self.decisions_url = os.getenv("QC_DECISIONS_URL")
        self.pinecone_url = os.getenv("QC_PINECONE_RERANK_URL")
        self.openresearch = os.getenv("QC_OPENRESEARCH_BIN")
        self.box_url = os.getenv("QC_BOX_GATEWAY_URL")
        self.box_folder = os.getenv("QC_BOX_FOLDER_ID", "")
        self.box_enabled = bool(self.box_url and re.fullmatch(r"[1-9][0-9]*", self.box_folder))
        self.task_socket = os.getenv("QC_SPRITE_TASK_SOCKET")
        airway_data = os.getenv("QC_AIRWAY_DATA")
        self.airway_data = Path(airway_data).resolve() if airway_data else None
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt INTEGER NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT,
                    facts TEXT, review TEXT, workflow TEXT NOT NULL DEFAULT 'qc'
                )
            """)
            columns = {column["name"] for column in db.execute("PRAGMA table_info(jobs)")}
            if "workflow" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN workflow TEXT NOT NULL DEFAULT 'qc'")
            for field in ("goal", "plan", "diagnosis", "literature", "box_export"):
                if field not in columns:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {field} TEXT")
            if "autonomous" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN autonomous INTEGER NOT NULL DEFAULT 0")
            db.execute("""
                CREATE TABLE IF NOT EXISTS job_events (
                    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, attempt INTEGER NOT NULL,
                    kind TEXT NOT NULL, occurred_at TEXT NOT NULL, detail TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS job_events_run ON job_events(job_id)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS verified_recoveries (
                    job_id TEXT PRIMARY KEY, action TEXT NOT NULL, recorded_at TEXT NOT NULL
                )
            """)
            recovered = db.execute("""
                UPDATE jobs SET status='queued', attempt=attempt+1, updated_at=?, error=NULL, diagnosis=NULL
                WHERE ((workflow='airway' AND ?) OR
                       (autonomous=1 AND workflow IN ('qc', 'auto')))
                AND attempt < ?
                AND (status='running' OR (status='interrupted' AND error='The worker stopped.'))
                RETURNING id, attempt, autonomous
            """, (timestamp(), bool(self.airway_data), MAX_ATTEMPTS)).fetchall()
            for job_id, attempt, autonomous in recovered:
                if autonomous:
                    self.event(db, job_id, attempt, "worker_recovered")
            db.execute("""
                UPDATE jobs SET status='interrupted', updated_at=?, error=?
                WHERE status='running'
            """, (timestamp(), "The worker stopped. Resume to reuse completed steps."))

    @staticmethod
    def event(db, job_id, attempt, kind, detail=None):
        db.execute("""
            INSERT INTO job_events (job_id, attempt, kind, occurred_at, detail)
            VALUES (?, ?, ?, ?, ?)
        """, (job_id, attempt, kind, timestamp(), json.dumps(detail) if detail else None))

    def connect(self):
        db = sqlite3.connect(self.state / "jobs.sqlite3")
        db.row_factory = sqlite3.Row
        return db

    def list_jobs(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT id, status, attempt, created_at, updated_at, error, workflow
                FROM jobs ORDER BY rowid DESC LIMIT 50
            """)]

    def get(self, job_id):
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT id, status, attempt, created_at, updated_at, error,
                       facts, review, workflow, goal, plan, diagnosis, autonomous, literature,
                       box_export
                FROM jobs WHERE id=?
            """, (job_id,)).fetchone()
            events = db.execute("""
                SELECT attempt, kind, occurred_at, detail FROM job_events WHERE job_id=? ORDER BY id
            """, (job_id,)).fetchall() if row and row["autonomous"] else []
        if not row:
            return None
        job = dict(row)
        for field in ("facts", "review", "plan", "diagnosis", "literature"):
            if job[field]:
                job[field] = json.loads(job[field])
        if job["status"] == "succeeded":
            job["report_url"] = f"/api/jobs/{job_id}/report"
            if self.box_enabled:
                job["box_export_url"] = f"/api/jobs/{job_id}/box"
                receipt = json.loads(job["box_export"] or "null")
                if receipt and receipt.get("folder_id") == self.box_folder and receipt.get("gateway") == self.box_url:
                    job["box_files"] = receipt["files"]
            if job["workflow"] == "airway" and self.has_differential(job["plan"]):
                job["artifacts"] = {
                    key: f"/api/jobs/{job_id}/{key}" for key in AIRWAY_ARTIFACTS
                }
        del job["box_export"]
        job["can_resume"] = job["status"] in ("failed", "interrupted") and job["attempt"] < MAX_ATTEMPTS
        if self.pinecone_url and job["status"] in ("failed", "interrupted"):
            job["similar_incident_url"] = f"/api/jobs/{job_id}/similar-incident"
        job["autonomous"] = bool(job["autonomous"])
        if job["autonomous"]:
            job["history"] = [
                {**event, "detail": json.loads(event["detail"]) if event["detail"] else None}
                for event in map(dict, events)
            ]
        if (self.pinecone_url or self.decisions_url) and (
            job["status"] in ("failed", "interrupted") or recorded_recovery(job)
        ):
            job["recovery_graph_url"] = f"/api/jobs/{job_id}/recovery-graph"
        if job["workflow"] == "airway" or job["autonomous"]:
            job["progress"] = self.airway_progress(job)
        return job

    def similar_incident(self, job):
        log = self.state / job["id"] / f"attempt-{job['attempt']}.log"
        return find_incident(self.pinecone_url, incident_evidence(job, log))

    def save_to_box(self, job):
        directory = self.state / job["id"]
        with (directory / "box-export.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = self.get(job["id"])
            if "box_files" in current:
                return current
            artifacts = [
                (key, directory / "results/differential" / name, media_type)
                for key, (name, media_type) in AIRWAY_ARTIFACTS.items()
                if key in current.get("artifacts", {})
            ]
            files = export_report(self.box_url, self.box_folder, current, directory / REPORT, artifacts)
            receipt = {"folder_id": self.box_folder, "gateway": self.box_url, "files": files}
            with closing(self.connect()) as db, db:
                db.execute("UPDATE jobs SET box_export=? WHERE id=?", (json.dumps(receipt), job["id"]))
            return {**current, "box_files": files}

    @staticmethod
    def has_differential(plan):
        return plan is None or plan["strategy"] == "paired_differential_expression"

    def airway_progress(self, job):
        directory = self.state / job["id"]
        attempt = job["attempt"]
        tasks = {}
        log = directory / f"attempt-{attempt}.log"
        if log.is_file():
            with log.open(encoding="utf-8", errors="replace") as source:
                for line in source:
                    match = SUBMITTED_TASK.match(line.rstrip())
                    if match:
                        tasks[match[1]] = "submitted"
        trace = directory / f"trace-{attempt}.tsv"
        if trace.is_file():
            with trace.open(encoding="utf-8") as source:
                for row in csv.DictReader(source, delimiter="\t"):
                    if row.get("name") and row.get("status"):
                        tasks[row["name"]] = row["status"].lower()
        events = directory / f"worker-{attempt}.log"
        return {
            "tasks": tasks,
            "events": events.read_text().splitlines() if events.is_file() else [],
        }

    def record_airway_event(self, job_id, attempt, event):
        directory = self.state / job_id
        directory.mkdir(exist_ok=True)
        with (directory / f"worker-{attempt}.log").open("a", encoding="utf-8") as log:
            log.write(f"{event}\n")

    def create(self, workflow="qc", goal=None):
        job_id = uuid.uuid4().hex
        now = timestamp()
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO jobs (id, status, attempt, created_at, updated_at, workflow, goal, autonomous)
                VALUES (?, 'queued', 1, ?, ?, ?, ?, ?)
            """, (job_id, now, now, workflow, goal, workflow == "auto"))
        self.ready.set()
        return self.get(job_id)

    def resume(self, job_id, *, automatic=False):
        with closing(self.connect()) as db, db:
            updated = db.execute("""
                UPDATE jobs SET status='queued', attempt=attempt+1, updated_at=?,
                                error=NULL, facts=NULL, review=NULL, diagnosis=NULL, literature=NULL
                WHERE id=? AND status IN ('failed', 'interrupted') AND attempt < ?
                RETURNING attempt, autonomous
            """, (timestamp(), job_id, MAX_ATTEMPTS)).fetchone()
            if updated and updated["autonomous"]:
                self.event(db, job_id, updated["attempt"], "hold_recovered" if automatic else "resume_requested")
        if updated:
            self.ready.set()
        return bool(updated)

    def finish(self, job_id, status, error=None, facts=None, review=None, evidence=None, literature=None):
        with closing(self.connect()) as db, db:
            row = db.execute("""
                UPDATE jobs SET status=?, updated_at=?, error=?, facts=?, review=?, literature=?
                WHERE id=? AND status='running' RETURNING attempt, autonomous
            """, (status, timestamp(), error, json.dumps(facts), json.dumps(review),
                  json.dumps(literature), job_id)).fetchone()
            if row and row["autonomous"] and status == "succeeded":
                self.event(db, job_id, row["attempt"], "report_ready")
                db.execute("""
                    INSERT OR IGNORE INTO verified_recoveries (job_id, action, recorded_at)
                    SELECT ?, ?, ? WHERE EXISTS (
                        SELECT 1 FROM job_events WHERE job_id=? AND kind='inputs_restored'
                    )
                """, (job_id, AUTHORISED_RECOVERY, timestamp(), job_id))
        if row and evidence and self.decisions_url and not self.stopping.is_set():
            try:
                diagnosis = diagnose(self.decisions_url, evidence)
            except (OSError, ValueError, TypeError, KeyError):
                logging.warning("Jev diagnosis unavailable for job %s", job_id)
                return
            with closing(self.connect()) as db, db:
                db.execute("""
                    UPDATE jobs SET diagnosis=? WHERE id=? AND attempt=? AND status=?
                """, (json.dumps(diagnosis), job_id, row["attempt"], status))
                if row["autonomous"]:
                    self.event(db, job_id, row["attempt"], "failure_classified", {**diagnosis, "evidence": evidence})

    def recovery_lesson(self):
        with closing(self.connect()) as db:
            source = db.execute("""
                SELECT rec.job_id FROM verified_recoveries AS rec JOIN jobs ON jobs.id=rec.job_id
                WHERE rec.action=? AND jobs.status='succeeded' AND jobs.workflow='airway'
                ORDER BY rec.recorded_at DESC, rec.rowid DESC LIMIT 1
            """, (AUTHORISED_RECOVERY,)).fetchone()
        if source:
            return {**BOOTSTRAP, "href": f"/?job={source['job_id']}", "lesson":
                    "An airway run was missing its sample sheet. Fly rebuilt it from checksum-verified "
                    "staged files, then Nextflow completed the report.",
                    "evidence": {"diagnosis": "input_fix", "prior_fix_found": True,
                                 "inputs_verified": True, "outcome": "report_ready"}}
        return BOOTSTRAP

    def plan_goal(self, job_id, attempt, goal, workflow):
        autonomous = workflow == "auto"
        strategies = GOAL_WORKFLOWS if autonomous else AIRWAY_STRATEGIES
        instructions = GOAL_PLANNING_INSTRUCTIONS if autonomous else PLANNING_INSTRUCTIONS
        self.record_airway_event(job_id, attempt, "planning-started")
        try:
            lesson = self.recovery_lesson() if autonomous and self.airway_data else None
            inputs = {"goal": goal}
            if lesson:
                inputs["verified_recovery"] = {key: value for key, value in lesson.items() if key != "href"}
            for request_index in range(2 if autonomous else 1):
                try:
                    result = chat_completion(self.model_url, self.model_id, instructions, inputs,
                                             700 if autonomous else 500, self.model_key)
                except (URLError, TimeoutError) as exc:
                    if (not autonomous or request_index
                            or (isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504))
                            or self.stopping.wait(2)):
                        raise
                else:
                    reply = json.loads(result["choices"][0]["message"]["content"])
                    if reply != {} or request_index or not autonomous or self.stopping.is_set():
                        break
                    instructions += " The plan must include a strategy and a reason."
                self.record_airway_event(job_id, attempt, "planning-retrying")
            required = {"strategy", "reason"}
            allowed = required | {"preflight", "lesson_used"} if autonomous else required
            if not isinstance(reply, dict) or not required <= reply.keys() <= allowed:
                raise ValueError("Invalid workflow plan fields")
            strategy, reason = reply["strategy"], reply["reason"]
            if not isinstance(strategy, str) or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 300:
                raise ValueError("Invalid strategy or reason")
            if strategy not in strategies and strategy != "unsupported":
                raise ValueError("Unrecognized strategy")
            preflight = reply.get("preflight", "standard")
            lesson_used = reply.get("lesson_used")
            if preflight != "standard" and (preflight != AIRWAY_PREFLIGHT or GOAL_WORKFLOWS.get(strategy) != "airway"):
                raise ValueError("Invalid preflight")
            if lesson_used is not None and (not lesson or lesson_used != lesson["id"] or preflight != AIRWAY_PREFLIGHT):
                raise ValueError("Invalid recovery lesson")
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            logging.exception("Job %s could not get a valid model plan", job_id)
            self.finish(job_id, "failed", "The model did not return a valid workflow plan.")
            return None
        plan = {"strategy": strategy, "reason": reason.strip(), "model": self.model_id, "usage": result.get("usage")}
        if autonomous:
            plan["preflight"] = preflight
            if lesson_used is not None:
                plan["recovery_memory"] = lesson
        if strategy == "unsupported":
            self.finish(job_id, "failed", "The model could not map the goal to a supported public-data workflow.")
            return None
        target = GOAL_WORKFLOWS[strategy] if autonomous else workflow
        if target == "airway" and not self.airway_data:
            self.finish(job_id, "failed", "The selected airway dataset is not configured.")
            return None
        with closing(self.connect()) as db, db:
            db.execute("UPDATE jobs SET plan=?, workflow=? WHERE id=? AND status='running'",
                       (json.dumps(plan), target, job_id))
            if autonomous:
                self.event(db, job_id, attempt, "plan_saved", {"workflow": target, "strategy": strategy})
                if lesson_used is not None:
                    self.event(db, job_id, attempt, "recovery_memory_used", {"preflight": preflight})
        return target, plan

    def recover_airway_manifest(self, job_id, attempt, log, env, hold_lost):
        if (self.stopping.is_set() or hold_lost.is_set()
                or not (self.airway_data / "gencode.v27.transcripts.fa.gz").is_file()):
            return False
        with closing(self.connect()) as db, db:
            prior = db.execute("SELECT 1 FROM job_events WHERE job_id=? AND kind='input_recovery_started'",
                               (job_id,)).fetchone()
            if prior:
                return False
            self.event(db, job_id, attempt, "input_recovery_started")
        diagnosis = check_manifest_recovery(self.pinecone_url, self.decisions_url)
        if not diagnosis or self.stopping.is_set() or hold_lost.is_set():
            return False
        try:
            rebuilt = rebuild_airway_manifest(ROOT, self.airway_data, log, env, self.stopping, hold_lost)
        except OSError:
            logging.warning("Could not run the pinned airway stager")
            return False
        if not rebuilt:
            return False
        if not airway_inputs_present(self.airway_data):
            return False
        with closing(self.connect()) as db, db:
            self.event(db, job_id, attempt, "inputs_restored", diagnosis)
        return True

    def work(self):
        while not self.stopping.is_set():
            self.ready.clear()
            with closing(self.connect()) as db, db:
                row = db.execute("""
                    UPDATE jobs SET status='running', updated_at=?
                    WHERE id=(SELECT id FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1)
                    RETURNING id, attempt, workflow, goal, plan, autonomous
                """, (timestamp(),)).fetchone()
            if row is None:
                self.ready.wait(1)
            else:
                job_id, attempt, workflow, goal, stored_plan, autonomous = row
                plan = json.loads(stored_plan) if stored_plan else None
                on_retry = None
                if workflow == "airway" or autonomous:
                    def on_retry(hold_attempt):
                        self.record_airway_event(job_id, attempt, f"hold-retry-{hold_attempt}")
                try:
                    with hold(self.task_socket, job_id, self.stopping, on_retry) as hold_lost:
                        if (workflow == "airway" or autonomous) and self.task_socket and not hold_lost.is_set():
                            self.record_airway_event(job_id, attempt, "hold-acquired")
                        if goal and plan is None and not self.stopping.is_set() and not hold_lost.is_set():
                            planned = self.plan_goal(job_id, attempt, goal, workflow)
                            if planned is None:
                                continue
                            workflow, plan = planned
                        self.run_job(job_id, attempt, workflow, hold_lost, plan, autonomous)
                except Exception:
                    logging.exception("Job %s failed", row["id"])
                    self.finish(row["id"], "failed", "Could not complete the workflow. Check the worker log.")

    def run_job(self, job_id, attempt, workflow, hold_lost, plan=None, autonomous=False):
        directory = self.state / job_id
        directory.mkdir(exist_ok=True)
        log_path = directory / f"attempt-{attempt}.log"
        env = dict(os.environ)
        for name in ("QC_APP_TOKEN", "QC_MODEL_API_KEY", "QC_DECISIONS_URL", "SANDBASE_API_KEY", "FIREWORKS_API_KEY"):
            env.pop(name, None)
        env.setdefault("NXF_HOME", str(self.state / "nextflow-home"))
        if attempt == 1 or not (directory / ".nextflow" / "history").is_file():
            previous = []
        else:
            previous = ["-resume"]
        with log_path.open("wb") as log:
            if self.stopping.is_set() or hold_lost.is_set():
                reason = "The worker stopped." if self.stopping.is_set() else "The Sprite task hold expired."
                self.finish(job_id, "interrupted", reason)
                if autonomous and not self.stopping.is_set():
                    self.resume(job_id, automatic=True)
                return
            if workflow == "qc":
                checked = subprocess.run(["bash", str(ROOT / "bin/fetch-demo-data")], cwd=ROOT,
                                         env=env, stdout=log, stderr=subprocess.STDOUT, timeout=420)
                if checked.returncode:
                    self.finish(job_id, "failed", "Demo input verification failed. Check the worker log.",
                                evidence=log_evidence(log_path, "The demo-data staging command failed."))
                    return
                project = ROOT
                samplesheet = ROOT / "fixtures/samplesheet.csv"
                options = []
            else:
                if self.airway_data is None:
                    self.finish(job_id, "failed", "The airway dataset is not configured.")
                    return
                project = ROOT / "airway"
                samplesheet = self.airway_data / "airway.csv"
                transcripts = self.airway_data / "gencode.v27.transcripts.fa.gz"
                options = ["--transcripts", str(transcripts)]
                if self.task_socket:
                    options.extend(["-profile", "sprite_serial"])
                if self.has_differential(plan):
                    options.extend(["--differential", "true"])
                if not samplesheet.exists() and autonomous:
                    self.recover_airway_manifest(job_id, attempt, log, env, hold_lost)
                interrupted = self.stopping.is_set() or hold_lost.is_set()
                if not interrupted and (not samplesheet.is_file() or not transcripts.is_file()):
                    self.finish(job_id, "failed", "The airway inputs have not been staged.",
                                evidence=[MISSING_INPUTS])
                    return
                if not interrupted and autonomous and plan and plan.get("preflight") == AIRWAY_PREFLIGHT:
                    if not airway_inputs_present(self.airway_data):
                        self.finish(job_id, "failed", "Some staged airway files are missing.", evidence=[MISSING_INPUTS])
                        return
                    with closing(self.connect()) as db, db:
                        self.event(db, job_id, attempt, "inputs_checked")
            if self.stopping.is_set() or hold_lost.is_set():
                reason = "The worker stopped." if self.stopping.is_set() else "The Sprite task hold expired."
                self.finish(job_id, "interrupted", reason)
                if autonomous and not self.stopping.is_set():
                    self.resume(job_id, automatic=True)
                return
            command = [
                "nextflow", "-c", str(project / "nextflow.config"), "run", str(project / "main.nf"),
                "-ansi-log", "false", "-with-trace", f"trace-{attempt}.tsv",
                "--samplesheet", str(samplesheet), "--outdir", "results", *options, *previous,
            ]
            with subprocess.Popen(command, cwd=directory, env=env, stdout=log,
                                  stderr=subprocess.STDOUT, start_new_session=True) as process:
                deadline = time.monotonic() + self.timeout
                while process.poll() is None:
                    stopping = self.stopping.wait(0.2)
                    expired = time.monotonic() >= deadline
                    if stopping or expired or hold_lost.is_set():
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                            process.wait(timeout=5)
                        except ProcessLookupError:
                            pass
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        reason = "The worker stopped." if stopping else "The job timed out."
                        if hold_lost.is_set() and not stopping:
                            reason = "The Sprite task hold expired."
                        self.finish(job_id, "interrupted", reason)
                        if (workflow == "airway" or autonomous) and hold_lost.is_set() and not stopping:
                            self.resume(job_id, automatic=True)
                        return
            if process.returncode != 0:
                symptom = f"Nextflow exited with status {process.returncode}."
                self.finish(job_id, "failed", f"{symptom} Check the worker log.",
                            evidence=log_evidence(log_path, symptom))
                return

        if not (directory / REPORT).is_file():
            self.finish(job_id, "failed", "Nextflow did not produce the MultiQC HTML report.")
            return
        if workflow == "airway" and self.has_differential(plan) and not all(
            (directory / "results/differential" / name).is_file()
            for name, _ in AIRWAY_ARTIFACTS.values()
        ):
            self.finish(job_id, "failed", "Nextflow did not produce all differential-expression outputs.")
            return
        facts = read_qc_facts(directory / FACTS)
        review = {"status": "disabled"}
        if self.model_url:
            if workflow == "airway" or autonomous:
                self.record_airway_event(job_id, attempt, "review-started")
            try:
                if workflow == "airway":
                    review = request_airway_review(
                        self.model_url, self.model_id, facts, self.model_key,
                        on_retry=lambda: self.record_airway_event(job_id, attempt, "review-retrying"),
                    )
                else:
                    review = request_review(self.model_url, self.model_id, facts, self.model_key)
                review["status"] = "complete"
            except InvalidReview as exc:
                review = {"status": "rejected", "model": self.model_id, "usage": exc.usage}
            except (OSError, ValueError, KeyError, TypeError):
                review = {"status": "unavailable", "model": self.model_id}
        literature = None
        if autonomous:
            self.record_airway_event(job_id, attempt, "literature-started")
            literature = research_flag(self.openresearch, facts, review)
        self.finish(job_id, "succeeded", facts=facts, review=review, literature=literature)


class Handler(BaseHTTPRequestHandler):
    def authorized(self):
        kind, _, credential = self.headers.get("Authorization", "").partition(" ")
        if kind.lower() == "basic":
            try:
                _, separator, credential = base64.b64decode(credential, validate=True).decode().partition(":")
                if not separator:
                    credential = ""
            except (ValueError, UnicodeError):
                credential = ""
        elif kind.lower() != "bearer":
            credential = ""
        return hmac.compare_digest(credential.encode(), self.server.token.encode())

    def send(self, status, body, content_type="application/json", **headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, data, **headers):
        self.send(status, json.dumps(data).encode(), **headers)

    def do_GET(self):
        route = urlsplit(self.path).path
        if self.server.demo_directory and route in DEMO_ASSETS:
            send_asset(self, self.server.demo_directory, route)
            return
        if not self.authorized():
            self.json(401, {"error": "Authentication required"}, WWW_Authenticate='Basic realm="Nextflow QC"')
            return
        runner = self.server.runner
        if route == "/":
            self.send(200, (ROOT / "dashboard.html").read_bytes(), "text/html; charset=utf-8")
        elif route == "/api/jobs":
            self.json(200, runner.list_jobs())
        elif route == "/api/workflows":
            options = ["qc"]
            if runner.airway_data:
                options.append("airway")
            if runner.model_url:
                options.append("auto")
            self.json(200, options)
        else:
            match = JOB_ROUTE.fullmatch(route)
            job = runner.get(match[1]) if match else None
            if not job or match[2] in ("resume", "box", "similar-incident", "recovery-graph"):
                self.json(404, {"error": "Job not found"})
            elif match[2] == "report":
                report = runner.state / job["id"] / REPORT
                if job["status"] != "succeeded" or not report.is_file():
                    self.json(404, {"error": "Report not available"})
                    return
                self.send(200, report.read_bytes(), "text/html; charset=utf-8",
                          Content_Security_Policy="sandbox allow-scripts")
            elif match[2] in AIRWAY_ARTIFACTS:
                name, media_type = AIRWAY_ARTIFACTS[match[2]]
                artifact = runner.state / job["id"] / "results/differential" / name
                if match[2] not in job.get("artifacts", {}) or not artifact.is_file():
                    self.json(404, {"error": "Artifact not available"})
                    return
                self.send(200, artifact.read_bytes(), media_type,
                          Content_Disposition=f'attachment; filename="{name}"')
            else:
                self.json(200, job)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self.authorized():
            self.json(401, {"error": "Authentication required"}, WWW_Authenticate='Basic realm="Nextflow QC"')
            return
        if self.headers.get_content_type() != "application/json":
            self.json(415, {"error": "Send a JSON object"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError
        except ValueError:
            self.json(400, {"error": "Send a valid JSON object"})
            return
        runner = self.server.runner
        route = urlsplit(self.path).path
        if route == "/api/jobs":
            workflow = payload.get("workflow", "qc")
            goal = payload.get("goal")
            if set(payload) - {"workflow", "goal"} or workflow not in ("qc", "airway", "auto"):
                self.json(400, {"error": "Choose a supported workflow"})
                return
            if ("goal" in payload or workflow == "auto") and (
                workflow == "qc" or not isinstance(goal, str) or not 0 < len(goal.strip()) <= 500
            ):
                self.json(400, {"error": "Send a goal between 1 and 500 characters"})
                return
            if workflow == "airway" and runner.airway_data is None:
                self.json(409, {"error": "The airway dataset is not configured"})
                return
            if goal and not runner.model_url:
                self.json(409, {"error": "Model planning is not configured"})
                return
            job = runner.create(workflow, goal.strip() if goal else None)
        else:
            match = JOB_ROUTE.fullmatch(route)
            if match and match[2] == "recovery-graph":
                if payload:
                    self.json(400, {"error": "Send an empty JSON object"})
                    return
                job = runner.get(match[1])
                if not job:
                    self.json(404, {"error": "Job not found"})
                    return
                if not job.get("recovery_graph_url"):
                    self.json(409, {"error": "Recovery graph is unavailable for this run."})
                    return
                try:
                    graph = recovery_graph(job, runner.state, runner.pinecone_url, runner.decisions_url)
                except OSError:
                    self.json(503, {"error": "Run evidence is temporarily unavailable."})
                    return
                self.json(200, graph)
                return
            if match and match[2] == "similar-incident":
                if payload:
                    self.json(400, {"error": "Send an empty JSON object"})
                    return
                job = runner.get(match[1])
                if not job:
                    self.json(404, {"error": "Job not found"})
                    return
                if not job.get("similar_incident_url"):
                    self.json(409, {"error": "Past incident search is unavailable for this run."})
                    return
                try:
                    self.json(200, {"incident": runner.similar_incident(job)})
                except (OSError, ValueError, TypeError, KeyError):
                    logging.warning("Pinecone incident search unavailable for job %s", job["id"])
                    self.json(502, {"error": "Could not search past incidents. Try again in a moment."})
                return
            if match and match[2] == "box":
                if payload:
                    self.json(400, {"error": "Send an empty JSON object"})
                    return
                job = runner.get(match[1])
                if not job:
                    self.json(404, {"error": "Job not found"})
                    return
                if not job.get("box_export_url"):
                    self.json(409, {"error": "Box export requires a completed run and a configured lab folder"})
                    return
                try:
                    self.json(200, runner.save_to_box(job))
                except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
                    logging.warning("Box export failed for job %s (%s)", job["id"], type(error).__name__)
                    self.json(502, {"error": "Could not save to Box. Try again or check the Box connection."})
                return
            if payload:
                self.json(400, {"error": "Resume accepts an empty JSON object"})
                return
            if not match or match[2] != "resume" or not runner.get(match[1]):
                self.json(404, {"error": "Job not found"})
                return
            if not runner.resume(match[1]):
                self.json(409, {"error": "Only failed or interrupted jobs with attempts remaining can resume"})
                return
            job = runner.get(match[1])
        self.json(202, job, Location=f"/api/jobs/{job['id']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8080, type=int)
    parser.add_argument("--state", type=Path, default=ROOT / ".app-state")
    parser.add_argument("--timeout", type=int, default=4 * 3600)
    args = parser.parse_args()
    token = os.getenv("QC_APP_TOKEN", "")
    if len(token) < 24 or args.timeout <= 0:
        parser.error("Set QC_APP_TOKEN to at least 24 characters and use a positive timeout.")
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    demo_setting = os.getenv("QC_DEMO_DIR")
    demo_directory = Path(demo_setting).resolve() if demo_setting else None
    with (state / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Another worker is using this state directory.")
        with ThreadingHTTPServer((args.host, args.port), Handler) as server:
            server.runner = Runner(state, args.timeout)
            server.token = token
            server.demo_directory = demo_directory
            worker = threading.Thread(target=server.runner.work, daemon=True)
            worker.start()
            signal.signal(signal.SIGTERM, interrupt)
            print(f"Listening on http://{args.host}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                server.runner.stopping.set()
                server.runner.ready.set()
                worker.join(timeout=12)


if __name__ == "__main__":
    main()
