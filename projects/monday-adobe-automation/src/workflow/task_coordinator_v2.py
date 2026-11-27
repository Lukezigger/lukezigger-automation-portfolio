"""
LUKEZIGGER AI V2 — CENTRAL TWO-WORKER TASK COORDINATOR (SAFETY REMEDIATED)
Architected for safe, concurrent execution across worker_1 and worker_2 on macOS Apple Silicon.

Key Guarantees:
1. Strict Mutual Exclusion: SQLite BEGIN IMMEDIATE transactions prevent dual assignment.
2. Cryptographic Fencing Tokens: Every claimed task issues a UUID token. Writes without valid token fail-closed.
3. Explicit External Checkpoints: Granular stage tracking across the 16-step pipeline.
4. Fail-Safe Recovery: Under NO circumstances is an active or uncertain external write returned to PENDING.
   Tasks past external-write boundaries quarantine into MANUAL_RECONCILIATION_REQUIRED.
5. Heartbeats & Leases: Active workers heartbeat every 15s. Expired pre-external tasks can be safely reclaimed.
6. Multi-Factor Idempotency: Prevents duplicate Google Form submissions or crossed monday.com updates.
7. V1 System Isolation: Completely isolated from V1 directories, databases, ledgers, and ports.
"""

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

logger = logging.getLogger("TaskCoordinatorV2")


class TaskCheckpoint:
    """Explicit checkpoints across the production pipeline with strict mandatory gate order."""
    INIT = "INIT"
    CLAIMED = "CLAIMED"
    
    # Required design and publishing sequence with explicit pre/post screenshot QA checkpoints
    DESIGN_EDITING = "DESIGN_EDITING"
    DESIGN_VERIFICATION = "DESIGN_VERIFICATION"
    PRE_PUBLISH_SCREENSHOT = "PRE_PUBLISH_SCREENSHOT"
    SCREENSHOT_QA_PASSED = "SCREENSHOT_QA_PASSED"
    DESIGN_VERIFIED = "DESIGN_VERIFIED"
    PUBLISHING = "PUBLISHING"
    PUBLISHED_URL_VERIFIED = "PUBLISHED_URL_VERIFIED"
    POST_PUBLISH_SCREENSHOT = "POST_PUBLISH_SCREENSHOT"
    POST_PUBLISH_QA_PASSED = "POST_PUBLISH_QA_PASSED"
    FORM_SUBMISSION = "FORM_SUBMISSION"
    FORM_RECEIPT_VERIFIED = "FORM_RECEIPT_VERIFIED"
    MONDAY_UPDATE = "MONDAY_UPDATE"
    MONDAY_VERIFIED = "MONDAY_VERIFIED"
    DONE = "DONE"
    
    # Legacy aliases
    ADOBE_PREPARING = "ADOBE_PREPARING"
    ADOBE_EDITING = "DESIGN_EDITING"
    ADOBE_PRE_PUBLISH = "DESIGN_VERIFICATION"
    ADOBE_PUBLISHING = "PUBLISHING"
    ADOBE_PUBLISHED = "PUBLISHED_URL_VERIFIED"
    PRE_FORM_SUBMISSION = "FORM_SUBMISSION"
    FORM_SUBMITTING = "FORM_SUBMISSION"
    FORM_SUBMITTED = "FORM_RECEIPT_VERIFIED"
    PRE_MONDAY_UPDATE = "MONDAY_UPDATE"
    MONDAY_UPDATING = "MONDAY_UPDATE"
    MONDAY_UPDATED = "MONDAY_VERIFIED"
    COMPLETED = "DONE"
    AWAITING_DELIVERY_AUTHORIZATION = "AWAITING_DELIVERY_AUTHORIZATION"

    EXTERNAL_BOUNDARIES = {
        PUBLISHING,
        PUBLISHED_URL_VERIFIED,
        FORM_SUBMISSION,
        FORM_RECEIPT_VERIFIED,
        MONDAY_UPDATE,
        MONDAY_VERIFIED,
        DONE,
        "ADOBE_PUBLISHING",
        "ADOBE_PUBLISHED",
        "PRE_FORM_SUBMISSION",
        "FORM_SUBMITTING",
        "FORM_SUBMITTED",
        "PRE_MONDAY_UPDATE",
        "MONDAY_UPDATING",
        "MONDAY_UPDATED",
        "COMPLETED"
    }


class TaskStatus:
    PENDING = "PENDING"
    CLAIMED = "CLAIMED"
    DONE = "DONE"
    FAILED = "FAILED"
    UNCERTAIN_EXTERNAL_WRITE = "UNCERTAIN_EXTERNAL_WRITE"
    MANUAL_RECONCILIATION_REQUIRED = "MANUAL_RECONCILIATION_REQUIRED"
    AWAITING_DELIVERY_AUTHORIZATION = "AWAITING_DELIVERY_AUTHORIZATION"


@dataclass
class TaskPackage:
    pulse_id: str
    student_id: str
    task_name: str
    school_name: str
    adobe_email: str
    adobe_password: str
    prompt_col_a: str
    prompt_col_b: str
    prompt_col_c: str
    template_url: str
    claim_token: str
    worker_id: str
    claimed_at: str
    lease_expires_at: str
    checkpoint: str = TaskCheckpoint.CLAIMED
    background_hex: str = "#AE72F9"
    worksheet: str = "Week 1"
    excel_row: int = 2
    global_sequence: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TaskCoordinatorV2:
    """Central V2 Task Coordinator governing worker_1 and worker_2 with hardened safety recovery."""

    DEFAULT_LEASE_SECONDS = 300.0  # 5 minutes lease per student
    HEARTBEAT_THRESHOLD_SECONDS = 45.0  # Missed heartbeat threshold

    def __init__(self, root_dir: Optional[Path] = None, db_name: str = "v2_coordinator.db"):
        if root_dir is None:
            from src.utils.paths import STUDIO_HOME
            self.root_dir = STUDIO_HOME
        else:
            self.root_dir = Path(root_dir)

        self.db_dir = self.root_dir / "data"
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.db_dir / db_name

        self.ledger_dir = self.root_dir / "evidence" / "ledger"
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        if db_name != "v2_coordinator.db":
            self.ledger_path = self.ledger_dir / f"test_ledger_{Path(db_name).stem}.json"
            if self.ledger_path.exists():
                try:
                    self.ledger_path.unlink()
                except Exception:
                    pass
        else:
            self.ledger_path = self.ledger_dir / "v2_production_ledger.json"

        self._lock = threading.Lock()
        self.drain_mode = False
        self._ensure_schema()
        self._ensure_ledger()

    @property
    def _drain_flag_file(self) -> Path:
        return self.db_path.parent / "coordinator.drain"

    def set_drain_mode(self, enabled: bool = True) -> None:
        """Set coordinator into DRAINING state to prevent new task claims."""
        with self._lock:
            self.drain_mode = enabled
            try:
                flag = self._drain_flag_file
                if enabled:
                    flag.write_text("DRAINING\n")
                else:
                    if flag.exists():
                        flag.unlink()
            except Exception as e:
                logger.warning(f"Failed to update drain flag file: {e}")
            logger.info(f"TaskCoordinatorV2 drain mode set to: {enabled}")

    def is_draining(self) -> bool:
        with self._lock:
            flag_exists = False
            try:
                flag_exists = self._drain_flag_file.exists()
            except Exception:
                pass
            return getattr(self, "drain_mode", False) or flag_exists

    def _ensure_schema(self) -> None:
        """Create tables with strict concurrency, checkpointing, and auditing constraints."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("PRAGMA journal_mode=WAL;")
            c.execute("PRAGMA synchronous=NORMAL;")

            # Tasks table
            c.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    pulse_id TEXT PRIMARY KEY,
                    student_id TEXT,
                    task_name TEXT,
                    school_name TEXT,
                    adobe_email TEXT,
                    adobe_password TEXT,
                    prompt_col_a TEXT,
                    prompt_col_b TEXT,
                    prompt_col_c TEXT,
                    template_url TEXT,
                    status TEXT DEFAULT 'PENDING',
                    claimed_by TEXT,
                    claim_token TEXT,
                    lease_expires_at TEXT,
                    checkpoint TEXT DEFAULT 'INIT',
                    requires_manual_reconciliation INTEGER DEFAULT 0,
                    reconciliation_reason TEXT,
                    published_url TEXT,
                    form_submitted INTEGER DEFAULT 0,
                    form_receipt_hash TEXT,
                    monday_updated INTEGER DEFAULT 0,
                    monday_readback TEXT,
                    duration_sec REAL,
                    error_message TEXT,
                    priority INTEGER DEFAULT 0,
                    created_at TEXT,
                    claimed_at TEXT,
                    completed_at TEXT
                );
            """)

            # Check if checkpoint column exists (for migrations)
            c.execute("PRAGMA table_info(tasks);")
            cols = [col[1] for col in c.fetchall()]
            if "checkpoint" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN checkpoint TEXT DEFAULT 'INIT';")
            if "requires_manual_reconciliation" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN requires_manual_reconciliation INTEGER DEFAULT 0;")
            if "reconciliation_reason" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN reconciliation_reason TEXT;")
            if "priority" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN priority INTEGER DEFAULT 0;")
            if "background_hex" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN background_hex TEXT DEFAULT '#AE72F9';")
            if "worksheet" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN worksheet TEXT DEFAULT 'Week 1';")
            if "excel_row" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN excel_row INTEGER DEFAULT 2;")
            if "global_sequence" not in cols:
                c.execute("ALTER TABLE tasks ADD COLUMN global_sequence INTEGER;")

            # Worker heartbeats table
            c.execute("""
                CREATE TABLE IF NOT EXISTS worker_heartbeats (
                    worker_id TEXT PRIMARY KEY,
                    last_heartbeat TEXT,
                    current_pulse_id TEXT,
                    active_claim_token TEXT,
                    status TEXT
                );
            """)

            # Audit events log
            c.execute("""
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pulse_id TEXT,
                    worker_id TEXT,
                    action TEXT,
                    claim_token TEXT,
                    details TEXT,
                    timestamp TEXT
                );
            """)

            conn.commit()
            conn.close()

    def _ensure_ledger(self) -> None:
        """Ensure durable JSON ledger exists."""
        if not self.ledger_path.exists():
            self.ledger_path.write_text("{}", encoding="utf-8")

    def register_task(
        self,
        pulse_id: str,
        student_id: str,
        task_name: str,
        school_name: str,
        adobe_email: str,
        adobe_password: str,
        prompt_col_a: str,
        prompt_col_b: str,
        prompt_col_c: str,
        template_url: str = (
            "https://express.adobe.com/design/template/"
            "urn:aaid:sc:VA6C2:<TEMPLATE_ID>"
            "?width=1080&height=1350&unit=px&format=jpg&category=design"
        ),
        background_hex: str = "#AE72F9",
        worksheet: str = "Week 1",
        excel_row: int = 2,
        global_sequence: Optional[int] = None
    ) -> bool:
        """Register a new student task into the coordinator."""
        # Validation checks
        if not pulse_id or not str(pulse_id).isdigit():
            logger.error(f"Validation failed: Invalid pulse ID {pulse_id}")
            return False
        if not student_id:
            logger.error(f"Validation failed: Missing student ID for pulse {pulse_id}")
            return False
        if not adobe_email or "@" not in adobe_email:
            logger.error(f"Validation failed: Invalid email {adobe_email} for pulse {pulse_id}")
            return False
        if not prompt_col_a or not prompt_col_b or not prompt_col_c:
            logger.error(f"Validation failed: Missing required prompt Col A/B/C for pulse {pulse_id}")
            return False

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                INSERT OR IGNORE INTO tasks (
                    pulse_id, student_id, task_name, school_name, adobe_email,
                    adobe_password, prompt_col_a, prompt_col_b, prompt_col_c,
                    template_url, status, checkpoint, created_at,
                    background_hex, worksheet, excel_row, global_sequence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'INIT', ?, ?, ?, ?, ?);
            """, (
                pulse_id, student_id, task_name, school_name, adobe_email,
                adobe_password, prompt_col_a, prompt_col_b, prompt_col_c,
                template_url, now_iso, background_hex, worksheet, excel_row, global_sequence
            ))
            inserted = c.rowcount > 0
            conn.commit()
            conn.close()
            return inserted

    def claim_task(self, worker_id: str, target_pulse_id: Optional[str] = None, ignore_drain: bool = False) -> Optional[TaskPackage]:
        """
        Atomically claim the next eligible PENDING task for the worker.
        If target_pulse_id is provided, specifically claims that pulse ID.
        Strictly guarantees mutual exclusion via SQLite BEGIN IMMEDIATE.
        """
        assert worker_id in ("worker_1", "worker_2"), f"Unauthorized worker ID: {worker_id}"
        if self.is_draining() and not ignore_drain:
            logger.info(f"[{worker_id}] Task claim blocked: Coordinator is in DRAINING mode.")
            return None
        now_time = time.time()
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_expires_iso = datetime.fromtimestamp(now_time + self.DEFAULT_LEASE_SECONDS, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        claim_token = f"{worker_id}_{uuid.uuid4().hex[:12]}"

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.isolation_level = None  # Explicit transaction control
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE;")

                # Find candidate pending task (ONLY PENDING tasks, NEVER automatically reclaiming uncertain tasks)
                # Filter through candidate tasks and verify external completion state
                row = None
                while True:
                    if target_pulse_id:
                        c.execute("""
                            SELECT pulse_id, student_id, task_name, school_name,
                                   adobe_email, adobe_password, prompt_col_a, prompt_col_b,
                                   prompt_col_c, template_url, background_hex, worksheet,
                                   excel_row, global_sequence
                            FROM tasks
                            WHERE status = 'PENDING' AND pulse_id = ?
                            LIMIT 1;
                        """, (str(target_pulse_id),))
                    else:
                        c.execute("""
                            SELECT pulse_id, student_id, task_name, school_name,
                                   adobe_email, adobe_password, prompt_col_a, prompt_col_b,
                                   prompt_col_c, template_url, background_hex, worksheet,
                                   excel_row, global_sequence
                            FROM tasks
                            WHERE status = 'PENDING'
                            ORDER BY priority DESC, rowid ASC
                            LIMIT 1;
                        """)
                    cand_row = c.fetchone()
                    if not cand_row:
                        c.execute("COMMIT;")
                        conn.close()
                        return None

                    cand_pid = str(cand_row[0])
                    cand_stu_id = cand_row[1]

                    # Multi-source external state audit prior to granting claim
                    ext = self.get_external_state(cand_pid, cand_stu_id)
                    if ext.get("is_fully_completed"):
                        logger.info(f"[{worker_id.upper()}] Candidate {cand_pid} is ALREADY COMPLETED across external stores ({ext.get('sources_found')}). Marking DONE and skipping claim.")
                        c.execute("""
                            UPDATE tasks
                            SET status = 'DONE',
                                checkpoint = 'COMPLETED',
                                published_url = COALESCE(published_url, ?),
                                form_submitted = 1,
                                form_receipt_hash = COALESCE(form_receipt_hash, ?),
                                monday_updated = 1,
                                completed_at = COALESCE(completed_at, ?)
                            WHERE pulse_id = ?;
                        """, (ext.get("published_url"), ext.get("form_receipt_hash"), now_iso, cand_pid))
                        if target_pulse_id:
                            c.execute("COMMIT;")
                            conn.close()
                            return None
                        continue

                    if ext.get("is_quarantined"):
                        q_reason = ext.get("quarantine_reason") or "External quarantine detected"
                        logger.warning(f"[{worker_id.upper()}] Candidate {cand_pid} is QUARANTINED ({q_reason}). Marking MANUAL_RECONCILIATION_REQUIRED and skipping claim.")
                        c.execute("""
                            UPDATE tasks
                            SET status = 'MANUAL_RECONCILIATION_REQUIRED',
                                requires_manual_reconciliation = 1,
                                reconciliation_reason = ?
                            WHERE pulse_id = ?;
                        """, (q_reason, cand_pid))
                        if target_pulse_id:
                            c.execute("COMMIT;")
                            conn.close()
                            return None
                        continue

                    # Dynamic check: ensure task has Excel rotation prompt & background allocated
                    p_col_a = cand_row[6]
                    p_col_b = cand_row[7]
                    p_col_c = cand_row[8]
                    bg_hex = cand_row[10]
                    ws_name = cand_row[11]
                    ex_row = cand_row[12]
                    g_seq = cand_row[13]

                    if g_seq is None or not bg_hex or not ws_name:
                        try:
                            from src.workflow.prompt_rotation_engine import get_prompt_engine
                            alloc = get_prompt_engine().allocate_task_prompt(cand_pid, batch_id="production")
                            if alloc.get("status") == "HOLD_MISSING_WEEK4_ROW101":
                                logger.warning(f"[{worker_id.upper()}] Candidate {cand_pid} held for missing Week 4 Row 101. Skipping.")
                                c.execute("UPDATE tasks SET requires_manual_reconciliation = 1, reconciliation_reason = 'Held: missing Week 4 Row 101' WHERE pulse_id = ?;", (cand_pid,))
                                continue
                            p_col_a = alloc["prompt_col_a"]
                            p_col_b = alloc["prompt_col_b"]
                            p_col_c = alloc["prompt_col_c"]
                            bg_hex = alloc["background_hex"]
                            ws_name = alloc["worksheet"]
                            ex_row = alloc["excel_row"]
                            g_seq = alloc["sequence"]
                        except Exception as e:
                            logger.error(f"Failed to dynamically allocate prompt for {cand_pid}: {e}")

                    # Candidate is valid, uncompleted, non-quarantined
                    row = cand_row
                    break

                pulse_id = row[0]

                # Update row with claim token, worker ID, and initial CLAIMED checkpoint
                c.execute("""
                    UPDATE tasks
                    SET status = 'CLAIMED',
                        claimed_by = ?,
                        claim_token = ?,
                        claimed_at = ?,
                        lease_expires_at = ?,
                        checkpoint = 'CLAIMED'
                    WHERE pulse_id = ? AND status = 'PENDING';
                """, (worker_id, claim_token, now_iso, lease_expires_iso, pulse_id))

                if c.rowcount != 1:
                    c.execute("ROLLBACK;")
                    conn.close()
                    return None

                # Log audit event
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'CLAIM', ?, 'Task successfully claimed with checkpoint CLAIMED', ?);
                """, (pulse_id, worker_id, claim_token, now_iso))

                # Update worker heartbeat
                c.execute("""
                    INSERT OR REPLACE INTO worker_heartbeats (worker_id, last_heartbeat, current_pulse_id, active_claim_token, status)
                    VALUES (?, ?, ?, ?, 'ACTIVE');
                """, (worker_id, now_iso, pulse_id, claim_token))

                c.execute("COMMIT;")
                conn.close()

                package = TaskPackage(
                    pulse_id=pulse_id,
                    student_id=row[1],
                    task_name=row[2],
                    school_name=row[3],
                    adobe_email=row[4],
                    adobe_password=row[5],
                    prompt_col_a=p_col_a,
                    prompt_col_b=p_col_b,
                    prompt_col_c=p_col_c,
                    template_url=row[9],
                    claim_token=claim_token,
                    worker_id=worker_id,
                    claimed_at=now_iso,
                    lease_expires_at=lease_expires_iso,
                    checkpoint=TaskCheckpoint.CLAIMED,
                    background_hex=bg_hex or "#AE72F9",
                    worksheet=ws_name or "Week 1",
                    excel_row=ex_row or 2,
                    global_sequence=g_seq
                )
                logger.info(f"[{worker_id.upper()}] Claimed Student {pulse_id} (Seq #{g_seq}, '{ws_name}' Row {ex_row}, BG: {bg_hex}, Token: {claim_token})")
                return package

            except Exception as e:
                try:
                    c.execute("ROLLBACK;")
                except Exception:
                    pass
                conn.close()
                logger.error(f"[{worker_id.upper()}] Error during atomic claim: {e}", exc_info=True)
                return None

    def set_checkpoint(
        self,
        pulse_id: str,
        worker_id: str,
        claim_token: str,
        checkpoint: str,
        metadata: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Record explicit task progress checkpoint with fencing token validation.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        details_str = json.dumps(metadata) if metadata else f"Checkpoint: {checkpoint}"

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET checkpoint = ?
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?
                  AND status = 'CLAIMED'
                  AND (lease_expires_at IS NULL OR lease_expires_at > ?);
            """, (checkpoint, pulse_id, claim_token, worker_id, now_iso))
            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'CHECKPOINT', ?, ?, ?);
                """, (pulse_id, worker_id, claim_token, details_str, now_iso))
            conn.commit()
            conn.close()
            return ok

    def reconcile_and_release_task(
        self,
        pulse_id: str,
        reconciliation_evidence: str,
        release_reason: str,
        attempt_id: str,
        authorized_template_url: str = (
            "https://express.adobe.com/design/template/"
            "urn:aaid:sc:VA6C2:<TEMPLATE_ID>"
            "?width=1080&height=1350&unit=px&format=jpg&category=design"
        ),
        operator: str = "Authorized_User_antigravity"
    ) -> bool:
        """
        Formally and auditably release a quarantined task back to PENDING for controlled retry.
        Records the original quarantine state, reconciliation evidence, release reason,
        timestamp, and execution attempt ID into audit_events and updates tasks table.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("SELECT status, checkpoint, reconciliation_reason, claimed_by FROM tasks WHERE pulse_id = ?;", (pulse_id,))
            row = c.fetchone()
            if not row:
                logger.error(f"Cannot release task {pulse_id}: Not found in coordinator database.")
                conn.close()
                return False

            orig_status, orig_cp, orig_reason, orig_worker = row
            audit_details = json.dumps({
                "operator": operator,
                "attempt_id": attempt_id,
                "original_status": orig_status,
                "original_checkpoint": orig_cp,
                "original_reconciliation_reason": orig_reason,
                "original_worker": orig_worker,
                "reconciliation_evidence": reconciliation_evidence,
                "release_reason": release_reason,
                "authorized_template_url": authorized_template_url,
                "release_timestamp": now_iso
            })

            c.execute("""
                UPDATE tasks
                SET status = 'PENDING',
                    checkpoint = 'INIT',
                    claimed_by = NULL,
                    claim_token = NULL,
                    claimed_at = NULL,
                    lease_expires_at = NULL,
                    requires_manual_reconciliation = 0,
                    reconciliation_reason = ?,
                    template_url = ?,
                    error_message = NULL
                WHERE pulse_id = ?;
            """, (f"RECONCILED [{attempt_id}]: {release_reason}", authorized_template_url, pulse_id))

            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, 'TASK_QUARANTINE_RELEASED', ?, ?, ?);
            """, (pulse_id, orig_worker or "coordinator", attempt_id, audit_details, now_iso))

            conn.commit()
            conn.close()
            logger.info(f"Task {pulse_id} successfully reconciled and released to PENDING under attempt '{attempt_id}'.")
            return True

    def heartbeat(self, worker_id: str, pulse_id: str, claim_token: str) -> bool:
        """Send worker heartbeat to renew active lease."""
        now_time = time.time()
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_expires_iso = datetime.fromtimestamp(now_time + self.DEFAULT_LEASE_SECONDS, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET lease_expires_at = ?
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?;
            """, (lease_expires_iso, pulse_id, claim_token, worker_id))
            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    UPDATE worker_heartbeats
                    SET last_heartbeat = ?
                    WHERE worker_id = ? AND active_claim_token = ?;
                """, (now_iso, worker_id, claim_token))
            conn.commit()
            conn.close()
            return ok

    def record_published_url(self, pulse_id: str, worker_id: str, claim_token: str, published_url: str) -> bool:
        """Record verified published URL under active fencing token and advance checkpoint."""
        assert "publishedV2/urn:" in published_url or "express.adobe.com" in published_url
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET published_url = ?, checkpoint = 'ADOBE_PUBLISHED'
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?
                  AND status = 'CLAIMED'
                  AND (lease_expires_at IS NULL OR lease_expires_at > ?);
            """, (published_url, pulse_id, claim_token, worker_id, now_iso))
            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'PUBLISH', ?, ?, ?);
                """, (pulse_id, worker_id, claim_token, f"Published URL: {published_url}", now_iso))
            conn.commit()
            conn.close()
            return ok

    def record_form_submission(self, pulse_id: str, worker_id: str, claim_token: str, receipt_hash: str) -> bool:
        """Record Google Form submission receipt hash under fencing token and advance checkpoint."""
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET form_submitted = 1, form_receipt_hash = ?, checkpoint = 'FORM_SUBMITTED'
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?
                  AND status = 'CLAIMED'
                  AND (lease_expires_at IS NULL OR lease_expires_at > ?);
            """, (receipt_hash, pulse_id, claim_token, worker_id, now_iso))
            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'FORM_SUBMIT', ?, ?, ?);
                """, (pulse_id, worker_id, claim_token, f"Receipt hash: {receipt_hash}", now_iso))
            conn.commit()
            conn.close()
            return ok

    def record_uncertain_external_write(
        self,
        pulse_id: str,
        worker_id: str,
        claim_token: str,
        operation: str,
        error_details: str
    ) -> bool:
        """
        Quarantine a task into MANUAL_RECONCILIATION_REQUIRED when an external write outcome is uncertain.
        Guarantees that no automated agent retries or duplicates this task.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        reason = f"Uncertain external write during [{operation}]: {error_details}"
        logger.warning(f"QUARANTINE TRIGGERED for Student {pulse_id}: {reason}")

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET status = 'MANUAL_RECONCILIATION_REQUIRED',
                    requires_manual_reconciliation = 1,
                    reconciliation_reason = ?,
                    error_message = ?
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?;
            """, (reason, error_details, pulse_id, claim_token, worker_id))
            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'QUARANTINE', ?, ?, ?);
                """, (pulse_id, worker_id, claim_token, reason, now_iso))
            conn.commit()
            conn.close()
            return ok

    def release_task_on_shutdown(self, pulse_id: str, worker_id: str, claim_token: str) -> bool:
        """
        Safe worker shutdown hook.
        If task is strictly pre-external, it can be safely returned to PENDING.
        If task has reached or passed an external boundary, it MUST quarantine into MANUAL_RECONCILIATION_REQUIRED.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                SELECT checkpoint, published_url, form_submitted, monday_updated
                FROM tasks
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?;
            """, (pulse_id, claim_token, worker_id))
            row = c.fetchone()
            if not row:
                conn.close()
                return False

            checkpoint, pub_url, form_sub, mon_up = row
            is_external = (
                checkpoint in TaskCheckpoint.EXTERNAL_BOUNDARIES or
                bool(pub_url) or
                form_sub == 1 or
                mon_up == 1
            )

            if is_external:
                reason = f"Worker {worker_id} shutdown during/after external boundary (Checkpoint: {checkpoint}). Manual verification required."
                c.execute("""
                    UPDATE tasks
                    SET status = 'MANUAL_RECONCILIATION_REQUIRED',
                        requires_manual_reconciliation = 1,
                        reconciliation_reason = ?
                    WHERE pulse_id = ?;
                """, (reason, pulse_id))
                action = "SHUTDOWN_QUARANTINE"
            else:
                c.execute("""
                    UPDATE tasks
                    SET status = 'PENDING',
                        claimed_by = NULL,
                        claim_token = NULL,
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        checkpoint = 'INIT'
                    WHERE pulse_id = ?;
                """, (pulse_id,))
                action = "SHUTDOWN_SAFE_RELEASE"

            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, ?, ?, 'Worker shutdown handler executed', ?);
            """, (pulse_id, worker_id, action, claim_token, now_iso))

            c.execute("""
                UPDATE worker_heartbeats
                SET current_pulse_id = NULL, active_claim_token = NULL, status = 'STOPPED', last_heartbeat = ?
                WHERE worker_id = ?;
            """, (now_iso, worker_id))

            conn.commit()
            conn.close()
            return True

    def check_and_reclaim_stale_tasks(self) -> Dict[str, List[str]]:
        """
        Audit expired leases.
        SAFETY RULE:
        1. If checkpoint is strictly pre-external and no external artifacts exist -> SAFE_RELEASE to PENDING.
        2. If checkpoint is at/past external boundary or external writes occurred -> QUARANTINE to MANUAL_RECONCILIATION_REQUIRED.
        NEVER automatically return an externally active or uncertain task to PENDING!
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        results = {"safely_reclaimed": [], "quarantined_for_reconciliation": []}

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.isolation_level = None
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE;")
                c.execute("""
                    SELECT pulse_id, claimed_by, claim_token, checkpoint,
                           published_url, form_submitted, monday_updated
                    FROM tasks
                    WHERE status = 'CLAIMED' AND lease_expires_at <= ?;
                """, (now_iso,))
                stale_tasks = c.fetchall()

                for row in stale_tasks:
                    pid, worker, token, checkpoint, pub_url, form_sub, mon_up = row
                    is_external = (
                        checkpoint in TaskCheckpoint.EXTERNAL_BOUNDARIES or
                        bool(pub_url) or
                        form_sub == 1 or
                        mon_up == 1
                    )

                    if is_external:
                        reason = f"Lease expired for worker {worker} at/past external boundary (Checkpoint: {checkpoint}). Automated recovery blocked to prevent duplicate writes."
                        c.execute("""
                            UPDATE tasks
                            SET status = 'MANUAL_RECONCILIATION_REQUIRED',
                                requires_manual_reconciliation = 1,
                                reconciliation_reason = ?
                            WHERE pulse_id = ?;
                        """, (reason, pid))
                        c.execute("""
                            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                            VALUES (?, ?, 'QUARANTINE_ON_EXPIRE', ?, ?, ?);
                        """, (pid, worker, token, reason, now_iso))
                        results["quarantined_for_reconciliation"].append(pid)
                        logger.warning(f"TASK {pid} QUARANTINED: {reason}")
                    else:
                        # Pre-external: safe to return to PENDING
                        c.execute("""
                            UPDATE tasks
                            SET status = 'PENDING',
                                claimed_by = NULL,
                                claim_token = NULL,
                                claimed_at = NULL,
                                lease_expires_at = NULL,
                                checkpoint = 'INIT'
                            WHERE pulse_id = ?;
                        """, (pid,))
                        c.execute("""
                            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                            VALUES (?, ?, 'SAFE_RECLAIM', ?, 'Expired pre-external task safely returned to PENDING', ?);
                        """, (pid, worker, token, now_iso))
                        results["safely_reclaimed"].append(pid)
                        logger.info(f"TASK {pid} SAFELY RECLAIMED (Pre-external)")

                c.execute("COMMIT;")
            except Exception as e:
                try:
                    c.execute("ROLLBACK;")
                except Exception:
                    pass
                logger.error(f"Error checking stale tasks: {e}", exc_info=True)
            finally:
                conn.close()

        return results

    def manual_reconcile_task(
        self,
        pulse_id: str,
        resolution: str,
        operator: str,
        notes: str,
        override_data: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Authorized manual reconciliation for quarantined tasks.
        Resolutions:
        - 'RESET_PENDING': Verified no external writes took place; safe to retry.
        - 'FORCE_COMPLETE': Verified external writes succeeded; mark DONE.
        - 'MARK_FAILED': Verified unrecoverable or invalid; mark FAILED.
        """
        assert resolution in ("RESET_PENDING", "FORCE_COMPLETE", "MARK_FAILED"), f"Invalid resolution: {resolution}"
        assert operator, "Operator name required for audit compliance"
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()

            if resolution == "RESET_PENDING":
                c.execute("""
                    UPDATE tasks
                    SET status = 'PENDING',
                        claimed_by = NULL,
                        claim_token = NULL,
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        checkpoint = 'INIT',
                        requires_manual_reconciliation = 0,
                        reconciliation_reason = ?
                    WHERE pulse_id = ?;
                """, (f"Manual reset by {operator}: {notes}", pulse_id))

            elif resolution == "FORCE_COMPLETE":
                pub_url = override_data.get("published_url", "") if override_data else ""
                readback = override_data.get("monday_readback", f"Manually verified by {operator}") if override_data else f"Manually verified by {operator}"
                c.execute("""
                    UPDATE tasks
                    SET status = 'DONE',
                        published_url = CASE WHEN ? != '' THEN ? ELSE published_url END,
                        form_submitted = 1,
                        monday_updated = 1,
                        monday_readback = ?,
                        requires_manual_reconciliation = 0,
                        reconciliation_reason = ?,
                        completed_at = ?
                    WHERE pulse_id = ?;
                """, (pub_url, pub_url, readback, f"Manual force-complete by {operator}: {notes}", now_iso, pulse_id))

            elif resolution == "MARK_FAILED":
                c.execute("""
                    UPDATE tasks
                    SET status = 'FAILED',
                        requires_manual_reconciliation = 0,
                        error_message = ?,
                        reconciliation_reason = ?
                    WHERE pulse_id = ?;
                """, (f"Failed by {operator}: {notes}", f"Manual fail by {operator}", pulse_id))

            ok = c.rowcount == 1
            if ok:
                c.execute("""
                    INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                    VALUES (?, ?, 'MANUAL_RECONCILE', 'MANUAL', ?, ?);
                """, (pulse_id, operator, f"Resolution: {resolution} | Notes: {notes}", now_iso))

            conn.commit()
            conn.close()
            return ok

    def record_task_completed(
        self,
        pulse_id: str,
        worker_id: str,
        claim_token: str,
        published_url: str,
        monday_readback: str,
        duration_sec: float,
        evidence_dir: str
    ) -> bool:
        """
        Record final verified task completion atomically in SQLite and the durable JSON ledger.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()

            # 1. Update SQLite task record with fencing check
            c.execute("""
                UPDATE tasks
                SET status = 'DONE',
                    checkpoint = 'COMPLETED',
                    monday_updated = 1,
                    monday_readback = ?,
                    duration_sec = ?,
                    completed_at = ?
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?
                  AND status = 'CLAIMED'
                  AND (lease_expires_at IS NULL OR lease_expires_at > ?);
            """, (monday_readback, duration_sec, now_iso, pulse_id, claim_token, worker_id, now_iso))

            if c.rowcount != 1:
                conn.close()
                logger.error(f"[{worker_id.upper()}] Fencing violation: could not complete {pulse_id} with token {claim_token}")
                return False

            # 2. Retrieve student details for ledger
            c.execute("SELECT task_name, adobe_email, school_name FROM tasks WHERE pulse_id = ?", (pulse_id,))
            t_row = c.fetchone()
            task_name = t_row[0] if t_row else "Unknown"
            email = t_row[1] if t_row else ""
            school = t_row[2] if t_row else ""

            # 3. Log audit event
            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, 'COMPLETE', ?, ?, ?);
            """, (pulse_id, worker_id, claim_token, f"Completed in {duration_sec}s", now_iso))

            # 4. Clear worker active claim
            c.execute("""
                UPDATE worker_heartbeats
                SET current_pulse_id = NULL, active_claim_token = NULL, status = 'IDLE', last_heartbeat = ?
                WHERE worker_id = ?;
            """, (now_iso, worker_id))

            conn.commit()
            conn.close()

            # 5. Atomically update durable JSON ledger
            self._update_ledger(
                pulse_id=pulse_id,
                entry={
                    "task_name": task_name,
                    "school_name": school,
                    "adobe_email": email,
                    "status": "DONE",
                    "verified": True,
                    "published_url": published_url,
                    "form_submitted": 1,
                    "monday_updated": 1,
                    "monday_readback": monday_readback,
                    "evidence_dir": str(evidence_dir),
                    "completed_at": now_iso,
                    "worker_id": worker_id,
                    "duration_sec": round(duration_sec, 2)
                }
            )

            logger.info(f"[{worker_id.upper()}] Durably recorded Student {pulse_id} as DONE ({duration_sec:.1f}s)")
            return True

    def record_task_awaiting_delivery(
        self,
        pulse_id: str,
        worker_id: str,
        claim_token: str,
        duration_sec: float,
        evidence_dir: str,
        design_details: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Record verified design creation in coordinator DB without external delivery.
        Task status and checkpoint are set to AWAITING_DELIVERY_AUTHORIZATION.
        Active claim lease is cleared, preventing re-claim.
        Zero external calls (no publishing, no form submit, no monday done).
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        details_str = json.dumps(design_details or {}) if isinstance(design_details, dict) else str(design_details or "")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()

            c.execute("""
                UPDATE tasks
                SET status = 'AWAITING_DELIVERY_AUTHORIZATION',
                    checkpoint = 'AWAITING_DELIVERY_AUTHORIZATION',
                    duration_sec = ?,
                    completed_at = ?,
                    reconciliation_reason = 'DESIGN_PREPARED_AWAITING_DELIVERY_AUTHORIZATION'
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?
                  AND status = 'CLAIMED';
            """, (duration_sec, now_iso, pulse_id, claim_token, worker_id))

            if c.rowcount != 1:
                conn.close()
                logger.error(f"[{worker_id.upper()}] Fencing violation: could not place {pulse_id} into AWAITING_DELIVERY_AUTHORIZATION with token {claim_token}")
                return False

            # Retrieve student details for ledger
            c.execute("SELECT task_name, adobe_email, school_name FROM tasks WHERE pulse_id = ?", (pulse_id,))
            t_row = c.fetchone()
            task_name = t_row[0] if t_row else "Unknown"
            email = t_row[1] if t_row else ""
            school = t_row[2] if t_row else ""

            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, 'AWAITING_DELIVERY_AUTHORIZATION', ?, ?, ?);
            """, (pulse_id, worker_id, claim_token, f"Design prepared ({duration_sec:.1f}s, evidence: {evidence_dir}). Delivery restricted. Details: {details_str}", now_iso))

            c.execute("""
                UPDATE worker_heartbeats
                SET current_pulse_id = NULL, active_claim_token = NULL, status = 'IDLE', last_heartbeat = ?
                WHERE worker_id = ?;
            """, (now_iso, worker_id))

            conn.commit()
            conn.close()

            # Record in durable ledger
            self._update_ledger(
                pulse_id=pulse_id,
                entry={
                    "task_name": task_name,
                    "school_name": school,
                    "adobe_email": email,
                    "status": "AWAITING_DELIVERY_AUTHORIZATION",
                    "design_verified": True,
                    "published_url": None,
                    "form_submitted": 0,
                    "monday_updated": 0,
                    "evidence_dir": str(evidence_dir),
                    "completed_at": now_iso,
                    "worker_id": worker_id,
                    "duration_sec": round(duration_sec, 2),
                    "design_details": design_details or {}
                }
            )

            logger.info(f"[{worker_id.upper()}] Task {pulse_id} securely placed in AWAITING_DELIVERY_AUTHORIZATION.")
            return True

    def record_task_failed(self, pulse_id: str, worker_id: str, claim_token: str, error_msg: str) -> None:
        """Mark task as FAILED with error message."""
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET status = 'FAILED', error_message = ?
                WHERE pulse_id = ? AND claim_token = ? AND claimed_by = ?;
            """, (error_msg, pulse_id, claim_token, worker_id))

            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, 'FAIL', ?, ?, ?);
            """, (pulse_id, worker_id, claim_token, error_msg, now_iso))

            c.execute("""
                UPDATE worker_heartbeats
                SET current_pulse_id = NULL, active_claim_token = NULL, status = 'IDLE', last_heartbeat = ?
                WHERE worker_id = ?;
            """, (now_iso, worker_id))

            conn.commit()
            conn.close()

    def _update_ledger(self, pulse_id: str, entry: Dict[str, Any]) -> None:
        """Atomic write to durable JSON ledger."""
        try:
            current = {}
            if self.ledger_path.exists():
                current = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            current[pulse_id] = entry
            temp_path = self.ledger_path.with_suffix(".tmp")
            temp_path.write_text(json.dumps(current, indent=2), encoding="utf-8")
            temp_path.replace(self.ledger_path)
        except Exception as e:
            logger.error(f"Failed to update durable ledger: {e}", exc_info=True)

    def get_external_state(self, pulse_id: str, student_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Durable multi-source check for external side effects across all authoritative stores:
        1. V2 SQLite database (tasks table and audit_events)
        2. Worker 1, Worker 2, and Shared evidence directories
        3. V2 and V1 durable JSON ledgers
        4. V1 SQLite database (agent_tasks.db) and V1 student evidence directories

        Enforces MANDATORY NO-DUPLICATE RULE:
        ONE STUDENT ID = MAXIMUM ONE PUBLISHED LINK AND MAXIMUM ONE GOOGLE FORM SUBMISSION.
        """
        pid_str = str(pulse_id)
        sources_found = []
        published_url = None
        has_form_submission = False
        form_receipt_hash = None
        form_receipt_path = None
        is_monday_done = False
        monday_readback = None
        status = None
        checkpoint = TaskCheckpoint.INIT
        is_quarantined = False
        quarantine_reason = None

        # 1. Check V2 SQLite database (Thread-safe read-only query)
        try:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=15.0)
            c = conn.cursor()
            c.execute("""
                SELECT status, checkpoint, published_url, form_submitted, form_receipt_hash,
                       monday_updated, monday_readback, requires_manual_reconciliation,
                       reconciliation_reason
                FROM tasks WHERE pulse_id = ?;
            """, (pid_str,))
            row = c.fetchone()
            if row:
                status = row[0]
                checkpoint = row[1] or TaskCheckpoint.INIT
                if row[2] and "publishedV2/urn:" in row[2]:
                    published_url = row[2]
                    sources_found.append("v2_db:published_url")
                if row[3] == 1 or row[4]:
                    has_form_submission = True
                    form_receipt_hash = row[4]
                    sources_found.append("v2_db:form_submitted")
                if row[5] == 1 or (row[6] and "done" in str(row[6]).lower()):
                    is_monday_done = True
                    monday_readback = row[6]
                    sources_found.append("v2_db:monday_updated")
                if row[7] == 1 or status in (TaskStatus.MANUAL_RECONCILIATION_REQUIRED, TaskStatus.UNCERTAIN_EXTERNAL_WRITE):
                    is_quarantined = True
                    quarantine_reason = row[8] or f"Quarantined in V2 DB with status {status}"

            # Also check audit_events for uncommitted or in-flight writes and transition history
            c.execute("""
                SELECT action, details FROM audit_events
                WHERE pulse_id = ?
                ORDER BY event_id ASC;
            """, (pid_str,))
            has_publish_attempt = False
            has_form_submit_attempt = False
            recovery_authorized = False
            for action, details in c.fetchall():
                det_str = str(details)
                if action == "PUBLISH" and details:
                    if "publishedV2/urn:" in details:
                        published_url = details.split("Published URL: ")[-1].strip()
                        sources_found.append("v2_audit:publish")
                elif action == "FORM_SUBMIT" and details:
                    has_form_submission = True
                    form_receipt_hash = details.split("Receipt hash: ")[-1].strip()
                    sources_found.append("v2_audit:form_submit")
                elif action == "QUARANTINE":
                    is_quarantined = True
                    if not quarantine_reason:
                        quarantine_reason = details
                elif action == "AUTHORIZE_RECOVERY":
                    is_quarantined = False
                    quarantine_reason = None
                    recovery_authorized = True
                elif "ADOBE_PUBLISHING" in det_str:
                    has_publish_attempt = True
                elif "FORM_SUBMITTING" in det_str:
                    has_form_submit_attempt = True

            conn.close()
        except Exception as e:
            logger.warning(f"Note reading V2 DB in get_external_state for {pid_str}: {e}")

        # 2. Check disk evidence across all workers and shared evidence
        evidence_search_dirs = [
            self.root_dir / "evidence" / "worker_1" / pid_str,
            self.root_dir / "evidence" / "worker_2" / pid_str,
            self.root_dir / "evidence" / "shared" / pid_str,
        ]
        if self.db_path.name == "v2_coordinator.db":
            evidence_search_dirs.extend([
                self.root_dir.parent / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "pilot_evidence" / "students" / pid_str,
                self.root_dir.parent / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "evidence" / pid_str,
            ])

        for sdir in evidence_search_dirs:
            if sdir.exists() and sdir.is_dir():
                # Check published_url.txt
                pub_txt = sdir / "published_url.txt"
                if pub_txt.exists() and not published_url:
                    try:
                        cand = pub_txt.read_text(encoding="utf-8").strip()
                        if cand and "publishedV2/urn:" in cand:
                            published_url = cand
                            sources_found.append(f"disk:{sdir.parent.name}/published_url.txt")
                    except Exception:
                        pass

                # Check form_submission_receipt.json
                receipt_json = sdir / "form_submission_receipt.json"
                if receipt_json.exists():
                    try:
                        rdata = json.loads(receipt_json.read_text(encoding="utf-8"))
                        if rdata.get("receipt_hash"):
                            has_form_submission = True
                            if not form_receipt_hash:
                                form_receipt_hash = rdata["receipt_hash"]
                            if not form_receipt_path:
                                form_receipt_path = str(receipt_json)
                            if not published_url and rdata.get("published_url") and "publishedV2/urn:" in rdata["published_url"]:
                                published_url = rdata["published_url"]
                                sources_found.append(f"disk:{sdir.parent.name}/receipt_pub_url")
                            sources_found.append(f"disk:{sdir.parent.name}/form_submission_receipt.json")
                    except Exception:
                        pass

                # Check 4_google_form_confirmation.png
                conf_png = sdir / "4_google_form_confirmation.png"
                if conf_png.exists():
                    has_form_submission = True
                    sources_found.append(f"disk:{sdir.parent.name}/4_google_form_confirmation.png")

                # Check 5_monday_done.png
                mon_png = sdir / "5_monday_done.png"
                if mon_png.exists():
                    is_monday_done = True
                    sources_found.append(f"disk:{sdir.parent.name}/5_monday_done.png")

        # 3. Check V2 and V1 durable JSON ledgers
        if self.db_path.name == "v2_coordinator.db":
            ledger_paths = [
                self.ledger_path,
                self.root_dir.parent / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "evidence" / "ledger" / "production_ledger.json",
            ]
        else:
            ledger_paths = []
        for lpath in ledger_paths:
            if lpath.exists():
                try:
                    ldata = json.loads(lpath.read_text(encoding="utf-8"))
                    if pid_str in ldata:
                        rec = ldata[pid_str]
                        if not published_url and rec.get("published_url") and "publishedV2/urn:" in rec["published_url"]:
                            published_url = rec["published_url"]
                            sources_found.append(f"ledger:{lpath.name}:published_url")
                        if not has_form_submission and (rec.get("form_submitted") or rec.get("form_receipt_hash")):
                            has_form_submission = True
                            form_receipt_hash = rec.get("form_receipt_hash") or form_receipt_hash
                            sources_found.append(f"ledger:{lpath.name}:form_submitted")
                        if not is_monday_done and (rec.get("monday_updated") or rec.get("status") == "DONE"):
                            is_monday_done = True
                            monday_readback = rec.get("monday_readback") or monday_readback
                            sources_found.append(f"ledger:{lpath.name}:monday_done")
                        if rec.get("status") == "DONE":
                            status = "DONE"
                except Exception:
                    pass

        # 4. Check V1 SQLite database (agent_tasks.db)
        v1_db_path = self.root_dir.parent / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "data" / "agent_tasks.db"
        if v1_db_path.exists():
            try:
                v1_conn = sqlite3.connect(f"file:{v1_db_path}?mode=ro", uri=True, timeout=10.0)
                v1_c = v1_conn.cursor()
                v1_c.execute("""
                    SELECT status, generated_link, form_submitted, monday_updated
                    FROM tasks WHERE monday_task_id = ?;
                """, (pid_str,))
                v1_row = v1_c.fetchone()
                if v1_row:
                    v1_stat, v1_link, v1_form, v1_mon = v1_row
                    if v1_link and "publishedV2/urn:" in v1_link and not published_url:
                        published_url = v1_link
                        sources_found.append("v1_db:generated_link")
                    if v1_form == 1 and not has_form_submission:
                        has_form_submission = True
                        sources_found.append("v1_db:form_submitted")
                    if (v1_mon == 1 or v1_stat == "DONE") and not is_monday_done:
                        is_monday_done = True
                        sources_found.append("v1_db:monday_done")
                    if v1_stat == "DONE":
                        status = "DONE"
                    elif v1_stat in ("QUARANTINED", "FAILED", "INTERRUPTED_REQUIRES_RECONCILIATION") and not recovery_authorized:
                        is_quarantined = True
                        quarantine_reason = f"Quarantined in V1 DB: {v1_stat}"
                v1_conn.close()
            except Exception:
                pass

        # Unified evaluation
        has_published = bool(published_url and "publishedV2/urn:" in published_url)
        is_fully_completed = (status == "DONE") or (has_published and has_form_submission and is_monday_done)
        prior_publish_uncertain = bool(has_publish_attempt and not has_published) and not recovery_authorized
        prior_form_submit_uncertain = bool(has_form_submit_attempt and not has_form_submission) and not recovery_authorized

        return {
            "pulse_id": pid_str,
            "has_published_url": has_published,
            "published_url": published_url,
            "has_form_submission": has_form_submission,
            "form_receipt_hash": form_receipt_hash,
            "form_receipt_path": form_receipt_path,
            "is_monday_done": is_monday_done,
            "monday_readback": monday_readback,
            "is_fully_completed": is_fully_completed,
            "is_quarantined": is_quarantined,
            "quarantine_reason": quarantine_reason,
            "prior_publish_uncertain": prior_publish_uncertain,
            "prior_form_submit_uncertain": prior_form_submit_uncertain,
            "recovery_authorized": recovery_authorized,
            "status": status or TaskStatus.PENDING,
            "checkpoint": TaskCheckpoint.INIT if recovery_authorized else checkpoint,
            "sources_found": sources_found
        }

    def quarantine_student(
        self,
        pulse_id: str,
        worker_id: str,
        claim_token: Optional[str],
        reason: str,
        details: str = ""
    ) -> bool:
        """
        Durably quarantine a student into MANUAL_RECONCILIATION_REQUIRED.
        Guarantees neither worker will claim, retry, or perform external writes on this student.
        """
        pid_str = str(pulse_id)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        full_reason = f"{reason} | Details: {details}".strip(" | Details: ")
        logger.warning(f"STRICT NO-DUPLICATE QUARANTINE: Student {pid_str} quarantined by {worker_id}: {full_reason}")

        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET status = 'MANUAL_RECONCILIATION_REQUIRED',
                    requires_manual_reconciliation = 1,
                    reconciliation_reason = ?,
                    error_message = ?
                WHERE pulse_id = ?;
            """, (full_reason, details, pid_str))
            ok = c.rowcount > 0

            c.execute("""
                INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
                VALUES (?, ?, 'QUARANTINE', ?, ?, ?);
            """, (pid_str, worker_id, claim_token or "NO_TOKEN", full_reason, now_iso))

            conn.commit()
            conn.close()
            return ok

    def get_coordinator_status(self) -> Dict[str, Any]:
        """Return real-time state of coordinator and workers."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()

            c.execute("SELECT status, count(*) FROM tasks GROUP BY status;")
            status_counts = dict(c.fetchall())

            c.execute("SELECT checkpoint, count(*) FROM tasks GROUP BY checkpoint;")
            checkpoint_counts = dict(c.fetchall())

            c.execute("SELECT worker_id, last_heartbeat, current_pulse_id, status FROM worker_heartbeats;")
            workers = {}
            for w in c.fetchall():
                workers[w[0]] = {
                    "last_heartbeat": w[1],
                    "current_pulse_id": w[2],
                    "status": w[3]
                }

            c.execute("SELECT pulse_id, claimed_by, claim_token, checkpoint, claimed_at FROM tasks WHERE status = 'CLAIMED';")
            active_claims = [
                {"pulse_id": row[0], "claimed_by": row[1], "claim_token": row[2], "checkpoint": row[3], "claimed_at": row[4]}
                for row in c.fetchall()
            ]

            c.execute("SELECT pulse_id, reconciliation_reason FROM tasks WHERE status = 'MANUAL_RECONCILIATION_REQUIRED';")
            quarantined = [
                {"pulse_id": row[0], "reason": row[1]}
                for row in c.fetchall()
            ]

            conn.close()

            return {
                "db_path": str(self.db_path),
                "status_counts": status_counts,
                "checkpoint_counts": checkpoint_counts,
                "workers": workers,
                "active_claims": active_claims,
                "quarantined_tasks": quarantined
            }
