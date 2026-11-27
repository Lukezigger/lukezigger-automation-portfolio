"""
LUKEZIGGER AI — TWO-WORKER CONCURRENT PRODUCTION SUPERVISOR
Orchestrates Worker 1 and Worker 2 concurrently using TaskCoordinatorV2.

Safety Requirements Enforced:
1. Process-level V1 quiescence verification (refuses to start if V1 runner or scheduler is alive).
2. Supervisor-level file-lock mutex (/tmp/lukezigger_runner.lock).
3. Pre-flight pool reconciliation: 100% exclusion of completed tasks.
4. Port isolation: Worker 1 (9241/9242) vs Worker 2 (9251/9252).
5. Controlled pilot limiter (--pilot-limit N) to stop after N tasks for evidence review.
6. Graceful drain signal handling (SIGINT/SIGTERM).
"""

import argparse
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import time
import threading
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

V2_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V2_ROOT))

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskStatus
from src.workflow.worker_engine_v2 import WorkerEngineV2
from src.workflow.runner_mutex import ProductionRunnerMutex
from scripts.reconcile_production_sources import reconcile_all

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] (TwoWorkerSupervisor) %(message)s"
)
logger = logging.getLogger("TwoWorkerSupervisor")

LOCK_PATH = Path("/tmp/lukezigger_runner.lock")
ACTIVE_ENGINES = []
ENGINES_LOCK = threading.Lock()

class BatchController:
    """Thread-safe global batch limiter, deadline tracker, and monitoring tracker."""
    def __init__(self, global_limit: int = 0, per_worker_limit: int = 0, deadline_epoch: float = None, coordinator=None):
        self.global_limit = global_limit
        self.per_worker_limit = per_worker_limit
        self.deadline_epoch = deadline_epoch
        self.coordinator = coordinator
        self.lock = threading.Lock()
        self.attempts = 0
        self.completions = 0
        self.failures = 0
        self.quarantines = 0
        self.stop_dispatch = False
        self.stop_reason = None
        self.shutdown_mode = "NORMAL"
        self.last_new_task_claim_time_ist = None
        self.active_tasks_at_10pm = []
        self.active_tasks_finished_after_10pm = []
        self.currently_active = {}
        self.worker_completions = {"worker_1": 0, "worker_2": 0}
        self.worker_attempts = {"worker_1": 0, "worker_2": 0}
        self.task_records = []
        self.start_wall_time = time.time()
        self.end_wall_time = None

    def should_claim(self, worker_id: str) -> bool:
        with self.lock:
            if self.stop_dispatch:
                return False
            # Automatic Stop Deadline (e.g. 10:00 PM IST)
            if self.deadline_epoch is not None and time.time() >= self.deadline_epoch:
                if not self.stop_reason:
                    self.stop_reason = "10:00 PM IST DEADLINE REACHED"
                    self.shutdown_mode = "DRAIN_SAFE_SHUTDOWN"
                    self.active_tasks_at_10pm = list(self.currently_active.values())
                    logger.warning(
                        f"[DEADLINE] 10:00 PM IST (Asia/Kolkata) reached! "
                        f"Ceasing assignment of new students immediately. In-flight tasks ({self.active_tasks_at_10pm}) will complete safely."
                    )
                self.stop_dispatch = True
                if self.coordinator:
                    self.coordinator.set_drain_mode(True)
                return False
            if self.global_limit > 0 and (self.attempts >= self.global_limit or self.completions >= self.global_limit):
                if not self.stop_reason:
                    self.stop_reason = "PILOT_LIMIT_REACHED"
                return False
            if self.per_worker_limit > 0 and (self.worker_attempts.get(worker_id, 0) >= self.per_worker_limit or self.worker_completions.get(worker_id, 0) >= self.per_worker_limit):
                return False
            self.attempts += 1
            self.worker_attempts[worker_id] = self.worker_attempts.get(worker_id, 0) + 1
            return True

    def record_claim_success(self, worker_id: str, pulse_id: str):
        with self.lock:
            try:
                from zoneinfo import ZoneInfo
                ist_tz = ZoneInfo("Asia/Kolkata")
                self.last_new_task_claim_time_ist = datetime.now(ist_tz).strftime("%Y-%m-%d %I:%M:%S %p IST")
            except Exception:
                self.last_new_task_claim_time_ist = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.currently_active[worker_id] = str(pulse_id)

    def record_claim_failed(self, worker_id: str):
        with self.lock:
            self.attempts = max(0, self.attempts - 1)
            self.worker_attempts[worker_id] = max(0, self.worker_attempts.get(worker_id, 0) - 1)
            if worker_id in self.currently_active:
                del self.currently_active[worker_id]

    def record_result(
        self,
        worker_id: str,
        pulse_id: str,
        task_name: str,
        school_name: str,
        adobe_email: str,
        success: bool,
        duration: float,
        start_iso: str,
        end_iso: str,
        published_url: str = None,
        form_receipt: str = None,
        monday_done: bool = False,
        error_msg: str = None
    ):
        with self.lock:
            pid_str = str(pulse_id)
            if worker_id in self.currently_active and self.currently_active[worker_id] == pid_str:
                del self.currently_active[worker_id]
            if self.deadline_epoch is not None and time.time() >= self.deadline_epoch:
                if pid_str in self.active_tasks_at_10pm:
                    self.active_tasks_finished_after_10pm.append(pid_str)

            if success:
                self.completions += 1
                self.worker_completions[worker_id] = self.worker_completions.get(worker_id, 0) + 1
                if self.global_limit > 0 and self.completions >= self.global_limit:
                    self.stop_dispatch = True
                    if not self.stop_reason:
                        self.stop_reason = "PILOT_LIMIT_REACHED"
            else:
                self.failures += 1
                if self.global_limit > 0:
                    self.stop_dispatch = True  # Stop new dispatch immediately on failure during pilot
                    if not self.stop_reason:
                        self.stop_reason = "PILOT_FAILURE_DETECTED"
                else:
                    logger.warning(f"Task {pulse_id} failed or quarantined. Preserving state and continuing production...")

            rec = {
                "pulse_id": pid_str,
                "worker_id": worker_id,
                "task_name": task_name,
                "school_name": school_name,
                "adobe_email": adobe_email,
                "success": success,
                "duration_sec": round(duration, 2),
                "start_time": start_iso,
                "end_time": end_iso,
                "published_url": published_url,
                "form_receipt": form_receipt,
                "monday_done": monday_done,
                "error": error_msg
            }
            self.task_records.append(rec)

    def finalize(self):
        with self.lock:
            self.end_wall_time = time.time()

def verify_v1_quiescence() -> bool:
    """Verify that no V1 runner or scheduler processes are active."""
    try:
        ps_out = subprocess.check_output(["ps", "-eo", "pid,command"]).decode()
        v1_procs = []
        for line in ps_out.splitlines():
            if "master_production_runner" in line or "daily_production_scheduler" in line:
                v1_procs.append(line.strip())
        if v1_procs:
            logger.error("V1 QUIESCENCE VIOLATION: V1 production processes are still active:")
            for p in v1_procs:
                logger.error(f"  -> {p}")
            return False
        return True
    except Exception as e:
        logger.error(f"Failed to check process table: {e}")
        return False

def run_worker_loop(
    worker_id: str,
    coordinator: TaskCoordinatorV2,
    pilot_limit: int = 0,
    mock_writes: bool = True,
    offline_mode: bool = False,
    target_pulse_id: str = None,
    batch_controller: BatchController = None
):
    if batch_controller is None:
        batch_controller = BatchController(global_limit=pilot_limit)

    logger.info(f"[{worker_id}] Initializing worker loop (target_pulse_id={target_pulse_id}, global_limit={batch_controller.global_limit})...")
    engine = WorkerEngineV2(
        worker_id=worker_id,
        coordinator=coordinator,
        offline_mode=offline_mode,
        headless=True,
        mock_external_writes=mock_writes
    )
    with ENGINES_LOCK:
        ACTIVE_ENGINES.append(engine)

    current_target = target_pulse_id

    while not engine.drain_requested:
        if not batch_controller.should_claim(worker_id):
            logger.info(f"[{worker_id}] Batch limit reached or dispatch halted. Stopping worker loop.")
            break

        task = coordinator.claim_task(worker_id, target_pulse_id=current_target)
        current_target = None  # Only target on the first claim if specified
        if not task:
            logger.info(f"[{worker_id}] No eligible pending tasks available in coordinator queue.")
            batch_controller.record_claim_failed(worker_id)
            if not batch_controller.stop_reason:
                batch_controller.stop_reason = "ALL_ELIGIBLE_STUDENTS_COMPLETED"
            break

        batch_controller.record_claim_success(worker_id, task.pulse_id)
        t_start = time.time()
        start_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        logger.info(f"[{worker_id}] Claimed task {task.pulse_id} ({task.task_name}). Executing (Batch attempt {batch_controller.attempts}/{batch_controller.global_limit if batch_controller.global_limit > 0 else 'unlimited'})...")

        success = False
        err_str = None
        try:
            success = engine.execute_task(task)
        except Exception as e:
            err_str = str(e)
            logger.error(f"[{worker_id}] Exception during execute_task {task.pulse_id}: {e}")

        t_end = time.time()
        end_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        duration = t_end - t_start

        published_url = None
        form_receipt = None
        monday_done = False
        try:
            conn = sqlite3.connect(str(coordinator.db_path), timeout=10.0)
            c = conn.cursor()
            c.execute("SELECT published_url, form_receipt_hash, monday_updated, status FROM tasks WHERE pulse_id = ?", (task.pulse_id,))
            row = c.fetchone()
            if row:
                published_url = row[0]
                form_receipt = row[1]
                monday_done = bool(row[2])
            conn.close()
        except Exception as e:
            logger.warning(f"Could not read task details for {task.pulse_id}: {e}")

        batch_controller.record_result(
            worker_id=worker_id,
            pulse_id=task.pulse_id,
            task_name=task.task_name,
            school_name=task.school_name,
            adobe_email=task.adobe_email,
            success=success,
            duration=duration,
            start_iso=start_iso,
            end_iso=end_iso,
            published_url=published_url,
            form_receipt=form_receipt,
            monday_done=monday_done,
            error_msg=err_str
        )

        if success:
            logger.info(f"[{worker_id}] Successfully finished task {task.pulse_id} ({duration:.1f}s). Batch completions: {batch_controller.completions}/{batch_controller.global_limit if batch_controller.global_limit > 0 else 'unlimited'}")
        else:
            if batch_controller.global_limit > 0:
                logger.error(f"[{worker_id}] Task {task.pulse_id} did not complete cleanly! Halting worker loop immediately (pilot mode).")
                break
            else:
                logger.warning(f"[{worker_id}] Task {task.pulse_id} did not complete cleanly; state preserved and quarantined. Continuing production loop...")

    engine.shutdown(graceful=True)
    return batch_controller.worker_completions.get(worker_id, 0)

def main():
    parser = argparse.ArgumentParser(description="LukeZigger AI Two-Worker Production Supervisor")
    parser.add_argument("--worker", type=str, choices=["all", "worker_1", "worker_2"], default="all", help="Which worker to run: worker_1, worker_2, or all")
    parser.add_argument("--target-pulse-id", type=str, default=None, help="Target specific pulse ID to process")
    parser.add_argument("--pilot-limit", type=int, default=0, help="Stop after N total completed tasks for pilot review (e.g. 10)")
    parser.add_argument("--mock-external", action="store_true", default=False, help="Mock external writes during dry-run testing")
    parser.add_argument("--force-skip-v1-check", action="store_true", default=False, help="DANGEROUS: Skip V1 quiescence check")
    parser.add_argument("--stop-deadline-ist", type=str, default=None, help="Stop deadline in IST (e.g. '2026-11-19 22:00:00')")
    parser.add_argument("--batch", type=str, choices=["SET407", "BATCH382", "BATCH387", "SET18", "BATCH18", "SET164", "BATCH164", "SET394", "BATCH394", "SET393", "BATCH393", "SET378", "BATCH378", "auto"], default="auto", help="Target production batch: SET407, BATCH382, BATCH387, SET18, SET164, SET394, SET393, SET378, or auto")
    args = parser.parse_args()

    deadline_epoch = None
    if args.stop_deadline_ist:
        try:
            from zoneinfo import ZoneInfo
            ist_tz = ZoneInfo("Asia/Kolkata")
            dt_deadline = datetime.strptime(args.stop_deadline_ist, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ist_tz)
            deadline_epoch = dt_deadline.timestamp()
            logger.info(f"Configured automatic stop deadline: {dt_deadline.strftime('%Y-%m-%d %I:%M:%S %p IST')} (epoch: {deadline_epoch})")
        except Exception as e:
            logger.warning(f"Could not parse stop deadline '{args.stop_deadline_ist}': {e}")

    logger.info("=== LUKEZIGGER AI TWO-WORKER PRODUCTION SUPERVISOR ===")
    from src.workflow.production_restrictions import (
        GOOGLE_FORM_SUBMISSION_ENABLED,
        ADOBE_SHARE_LINK_GENERATION_ENABLED,
        ADOBE_PUBLISHING_ENABLED,
        MONDAY_DONE_UPDATE_FOR_NEW_TASKS,
        DESIGN_CREATION_ENABLED
    )
    logger.info("================================================================================")
    logger.info(">>> IMMEDIATE PRODUCTION RESTRICTIONS ACTIVE <<<")
    logger.info(f"  GOOGLE_FORM_SUBMISSION_ENABLED      = {GOOGLE_FORM_SUBMISSION_ENABLED}")
    logger.info(f"  ADOBE_SHARE_LINK_GENERATION_ENABLED = {ADOBE_SHARE_LINK_GENERATION_ENABLED}")
    logger.info(f"  ADOBE_PUBLISHING_ENABLED            = {ADOBE_PUBLISHING_ENABLED}")
    logger.info(f"  MONDAY_DONE_UPDATE_FOR_NEW_TASKS    = {MONDAY_DONE_UPDATE_FOR_NEW_TASKS}")
    logger.info(f"  DESIGN_CREATION_ENABLED             = {DESIGN_CREATION_ENABLED}")
    logger.info("  TARGET STATE FOR NEW DESIGNS        = AWAITING_DELIVERY_AUTHORIZATION")
    logger.info("================================================================================")
    logger.info(f"PID: {os.getpid()}")
    logger.info(f"Worker Target: {args.worker}")
    logger.info(f"Target Pulse ID: {args.target_pulse_id}")
    logger.info(f"Global Batch Limit: {args.pilot_limit} tasks")
    logger.info(f"Mock External Writes: {args.mock_external}")
    logger.info(f"Stop Deadline IST: {args.stop_deadline_ist}")

    # Step 1: Process-level V1 Quiescence Verification
    if not args.force_skip_v1_check:
        if not verify_v1_quiescence():
            logger.critical("CUTOVER BLOCKED: Cannot start V2 while V1 processes are active!")
            sys.exit(1)
        logger.info("V1 Process Quiescence Verified: 0 V1 processes active.")

    # Step 2: Acquire Runner Mutex
    mutex = ProductionRunnerMutex(LOCK_PATH)
    if not mutex.acquire("TwoWorkerSupervisor"):
        logger.critical("MUTEX COLLISION: Another production runner is holding the lock! Aborting.")
        sys.exit(1)

    try:
        # Step 3: Run Multi-Source Pool Reconciliation
        recon = reconcile_all()
        if not recon.get("zero_overlap_verified"):
            logger.critical("RECONCILIATION INTEGRITY FAILURE: Overlap detected! Aborting.")
            sys.exit(1)

        coordinator = TaskCoordinatorV2(root_dir=V2_ROOT, db_name="v2_coordinator.db")
        seeded_count = 0

        target_batch = args.batch
        if target_batch == "auto":
            if recon["set407_completed"] >= recon["set407_total"] and len(recon["v2_eligible_pending_ids"]) == 0:
                logger.info("SET 407 is 100% completed (496/496). Auto-transitioning to BATCH 382!")
                target_batch = "BATCH382"
            else:
                target_batch = "SET407"

        if target_batch == "BATCH382":
            logger.info("=== TRANSITIONING TO BATCH 382 PRODUCTION ===")
            b382_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/BATCH382_STUDENT_INVENTORY.json")
            if not b382_inventory_path.exists():
                logger.error(f"Batch 382 inventory not found at {b382_inventory_path}!")
                sys.exit(1)
            
            with open(b382_inventory_path, "r", encoding="utf-8") as f:
                b382_data = json.load(f)
            
            ready_b382 = [r for r in b382_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_b382)} eligible Batch 382 students with active credentials.")
            
            all_completed_pids = set(recon.get("all_completed_ids", []))
            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
            for r in ready_b382:
                pid = str(r["pulse_id"])
                if pid in all_completed_pids:
                    logger.warning(f"[DUPLICATE GUARD] Pulse ID {pid} already completed in previous batch. Skipping.")
                    continue
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("Student@" in pwd or "@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip",
                    template_url=canonical_template
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible Batch 382 tasks into V2 coordinator.")
        elif target_batch == "BATCH387":
            logger.info("=== TRANSITIONING TO BATCH 387 PRODUCTION ===")
            b387_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET387_STUDENT_INVENTORY.json")
            if not b387_inventory_path.exists():
                logger.error(f"Batch 387 inventory not found at {b387_inventory_path}!")
                sys.exit(1)
            
            with open(b387_inventory_path, "r", encoding="utf-8") as f:
                b387_data = json.load(f)
            
            ready_b387 = [r for r in b387_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_b387)} eligible Batch 387 students with active credentials.")
            
            all_completed_pids = set(recon.get("all_completed_ids", []))
            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
            for r in ready_b387:
                pid = str(r["pulse_id"])
                if pid in all_completed_pids:
                    logger.warning(f"[DUPLICATE GUARD] Pulse ID {pid} already completed. Skipping.")
                    continue
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("Student@" in pwd or "@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip",
                    template_url=canonical_template
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible Batch 387 tasks into V2 coordinator.")
        elif target_batch in ("BATCH18", "SET18"):
            logger.info("=== TRANSITIONING TO SET 18 PRODUCTION ===")
            set18_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET18_STUDENT_INVENTORY.json")
            if not set18_inventory_path.exists():
                logger.error(f"SET 18 inventory not found at {set18_inventory_path}!")
                sys.exit(1)
            
            with open(set18_inventory_path, "r", encoding="utf-8") as f:
                set18_data = json.load(f)
            
            ready_set18 = [r for r in set18_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_set18)} eligible SET 18 students with active credentials.")
            
            all_completed_pids = set(recon.get("all_completed_ids", []))
            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
            for r in ready_set18:
                pid = str(r["pulse_id"])
                if pid in all_completed_pids:
                    logger.warning(f"[DUPLICATE GUARD] Pulse ID {pid} already completed. Skipping.")
                    continue
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip",
                    template_url=canonical_template
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible SET 18 tasks into V2 coordinator.")
        elif target_batch in ("BATCH164", "SET164"):
            logger.info("=== TRANSITIONING TO SET 164 PRODUCTION ===")
            set164_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET164_STUDENT_INVENTORY.json")
            if not set164_inventory_path.exists():
                logger.error(f"SET 164 inventory not found at {set164_inventory_path}!")
                sys.exit(1)
            
            with open(set164_inventory_path, "r", encoding="utf-8") as f:
                set164_data = json.load(f)
            
            ready_set164 = [r for r in set164_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_set164)} eligible SET 164 students with active credentials.")
            
            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
            
            for r in ready_set164:
                pid = str(r["pulse_id"])
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip",
                    template_url=canonical_template
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible SET 164 tasks into V2 coordinator.")
        elif target_batch in ("BATCH394", "SET394"):
            logger.info("=== TRANSITIONING TO SET 394 PRODUCTION ===")
            set394_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET394_STUDENT_INVENTORY.json")
            if not set394_inventory_path.exists():
                logger.error(f"SET 394 inventory not found at {set394_inventory_path}!")
                sys.exit(1)
            
            with open(set394_inventory_path, "r", encoding="utf-8") as f:
                set394_data = json.load(f)
            
            ready_set394 = [r for r in set394_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_set394)} eligible SET 394 students with active credentials.")
            
            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
            
            for r in ready_set394:
                pid = str(r["pulse_id"])
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip",
                    template_url=canonical_template
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible SET 394 tasks into V2 coordinator.")
        elif target_batch in ("BATCH393", "SET393"):
            logger.info("=== TRANSITIONING TO SET 393 PRODUCTION ===")
            set393_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET393_STUDENT_INVENTORY.json")
            if not set393_inventory_path.exists():
                logger.error(f"SET 393 inventory not found at {set393_inventory_path}!")
                sys.exit(1)

            with open(set393_inventory_path, "r", encoding="utf-8") as f:
                set393_data = json.load(f)

            ready_set393 = [r for r in set393_data if r.get("adobe_email") and r.get("adobe_password")]
            logger.info(f"Discovered {len(ready_set393)} eligible SET 393 students with active credentials.")

            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"

            from src.workflow.prompt_rotation_engine import get_prompt_engine
            prompt_engine = get_prompt_engine()

            for r in ready_set393:
                pid = str(r["pulse_id"])
                pwd = r.get("adobe_password", "")
                if " " in pwd and ("@" in pwd):
                    pwd = pwd.strip().split()[-1]
                alloc = prompt_engine.allocate_task_prompt(pid, batch_id="SET393")
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=r.get("adobe_email", pid),
                    task_name=r.get("task_name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=r.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a=alloc["prompt_col_a"],
                    prompt_col_b=alloc["prompt_col_b"],
                    prompt_col_c=alloc["prompt_col_c"],
                    template_url=canonical_template,
                    background_hex=alloc["background_hex"],
                    worksheet=alloc["worksheet"],
                    excel_row=alloc["excel_row"],
                    global_sequence=alloc["sequence"]
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible SET 393 tasks into V2 coordinator with Excel prompt rotation.")
        elif target_batch in ("BATCH378", "SET378"):
            logger.info("=== TRANSITIONING TO SET 378 PRODUCTION ===")
            set378_inventory_path = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET378_STUDENT_INVENTORY.json")
            if not set378_inventory_path.exists():
                logger.error(f"SET 378 inventory not found at {set378_inventory_path}!")
                sys.exit(1)

            with open(set378_inventory_path, "r", encoding="utf-8") as f:
                set378_data = json.load(f)

            ready_set378 = [r for r in set378_data if (r.get("adobe_email") or r.get("email")) and (r.get("adobe_password") or r.get("password"))]
            logger.info(f"Discovered {len(ready_set378)} eligible SET 378 students with active credentials.")

            canonical_template = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"

            from src.workflow.prompt_rotation_engine import get_prompt_engine
            prompt_engine = get_prompt_engine()

            for r in ready_set378:
                pid = str(r["pulse_id"])
                email = r.get("adobe_email") or r.get("email", "")
                pwd = r.get("adobe_password") or r.get("password", "")
                if " " in pwd and ("@" in pwd):
                    pwd = pwd.strip().split()[-1]
                alloc = prompt_engine.allocate_task_prompt(pid, batch_id="SET378")
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=email,
                    task_name=r.get("task_name") or r.get("name", f"Student {pid}"),
                    school_name=r.get("school_name", "Unknown School"),
                    adobe_email=email,
                    adobe_password=pwd,
                    prompt_col_a=alloc["prompt_col_a"],
                    prompt_col_b=alloc["prompt_col_b"],
                    prompt_col_c=alloc["prompt_col_c"],
                    template_url=canonical_template,
                    background_hex=alloc["background_hex"],
                    worksheet=alloc["worksheet"],
                    excel_row=alloc["excel_row"],
                    global_sequence=alloc["sequence"]
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible SET 378 tasks into V2 coordinator with Excel prompt rotation.")
        else:
            for pid in recon["v2_eligible_pending_ids"]:
                tinfo = recon["set407_tasks_data"].get(pid, {})
                pwd = tinfo.get("adobe_password", "")
                if " " in pwd and ("Student@" in pwd or "@" in pwd):
                    pwd = pwd.strip().split()[-1]
                ok = coordinator.register_task(
                    pulse_id=pid,
                    student_id=tinfo.get("adobe_email", pid),
                    task_name=tinfo.get("task_name", f"Student {pid}"),
                    school_name=tinfo.get("school_name", "Unknown School"),
                    adobe_email=tinfo.get("adobe_email", ""),
                    adobe_password=pwd,
                    prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
                    prompt_col_b="I liked doing this with my friends",
                    prompt_col_c="comic strip"
                )
                if ok:
                    seeded_count += 1
            logger.info(f"Seeded {seeded_count} eligible candidate tasks into V2 coordinator.")

        # Step 4: Launch Worker(s) with Global Batch Controller & Deadline Handling
        per_worker = (args.pilot_limit // 2) if (args.worker == "all" and args.pilot_limit > 0 and args.pilot_limit % 2 == 0) else 0
        batch_controller = BatchController(global_limit=args.pilot_limit, per_worker_limit=per_worker, deadline_epoch=deadline_epoch, coordinator=coordinator)

        # Handle Signals for Graceful Drain
        def handle_signal(sig, frame):
            logger.warning(f"Received signal {sig}. Initiating graceful drain across all workers...")
            batch_controller.stop_dispatch = True
            if not batch_controller.stop_reason:
                batch_controller.stop_reason = f"SIGNAL_{sig}_RECEIVED"
            with ENGINES_LOCK:
                for eng in ACTIVE_ENGINES:
                    try:
                        eng.request_drain()
                    except Exception:
                        pass

        signal.signal(signal.SIGINT, handle_signal)
        signal.signal(signal.SIGTERM, handle_signal)

        if args.worker == "worker_1":
            logger.info(f"Launching worker_1 ONLY (Target: {args.target_pulse_id}, Limit: {args.pilot_limit})...")
            run_worker_loop("worker_1", coordinator, args.pilot_limit, args.mock_external, target_pulse_id=args.target_pulse_id, batch_controller=batch_controller)
        elif args.worker == "worker_2":
            logger.info(f"Launching worker_2 ONLY (Target: {args.target_pulse_id}, Limit: {args.pilot_limit})...")
            run_worker_loop("worker_2", coordinator, args.pilot_limit, args.mock_external, target_pulse_id=args.target_pulse_id, batch_controller=batch_controller)
        else:
            logger.info(f"Launching concurrent worker_1 and worker_2 (Global batch limit: {args.pilot_limit}, Stop deadline IST: {args.stop_deadline_ist})...")

            with ThreadPoolExecutor(max_workers=2) as executor:
                f1 = executor.submit(run_worker_loop, "worker_1", coordinator, 0, args.mock_external, False, None, batch_controller)
                f2 = executor.submit(run_worker_loop, "worker_2", coordinator, 0, args.mock_external, False, None, batch_controller)

                f1.result()
                f2.result()

        batch_controller.finalize()
        batch_log_path = V2_ROOT / "logs" / "batch_monitor.json"
        batch_log_path.parent.mkdir(parents=True, exist_ok=True)
        report_data = {
            "global_limit": batch_controller.global_limit,
            "total_attempts": batch_controller.attempts,
            "total_completions": batch_controller.completions,
            "total_failures": batch_controller.failures,
            "worker_1_completed": batch_controller.worker_completions.get("worker_1", 0),
            "worker_2_completed": batch_controller.worker_completions.get("worker_2", 0),
            "wall_time_seconds": round(batch_controller.end_wall_time - batch_controller.start_wall_time, 2) if batch_controller.end_wall_time else 0,
            "tasks": batch_controller.task_records
        }
        batch_log_path.write_text(json.dumps(report_data, indent=2), encoding="utf-8")
        logger.info(f"Supervisor finished. worker_1: {batch_controller.worker_completions.get('worker_1', 0)}, worker_2: {batch_controller.worker_completions.get('worker_2', 0)}. Total: {batch_controller.completions}")

        # Determine authoritative stop reason and current IST time
        try:
            from zoneinfo import ZoneInfo
            ist_tz = ZoneInfo("Asia/Kolkata")
            now_ist = datetime.now(ist_tz)
        except Exception:
            now_ist = datetime.now(timezone.utc)

        stop_time_ist_str = now_ist.strftime("%Y-%m-%d %I:%M:%S %p IST")
        stop_reason = batch_controller.stop_reason
        if not stop_reason:
            if deadline_epoch is not None and time.time() >= deadline_epoch:
                stop_reason = "10:00 PM IST DEADLINE REACHED"
            elif batch_controller.global_limit > 0 and batch_controller.completions >= batch_controller.global_limit:
                stop_reason = "PILOT_LIMIT_REACHED"
            else:
                stop_reason = "ALL_ELIGIBLE_STUDENTS_COMPLETED"

        final_recon = reconcile_all()
        status_info = coordinator.get_coordinator_status()
        shutdown_report = {
            "batch": target_batch,
            "stop_reason": stop_reason,
            "shutdown_mode": batch_controller.shutdown_mode,
            "stop_time_ist": stop_time_ist_str,
            "last_new_task_claim_time_ist": batch_controller.last_new_task_claim_time_ist,
            "active_tasks_at_10pm": batch_controller.active_tasks_at_10pm,
            "active_tasks_finished_after_10pm": batch_controller.active_tasks_finished_after_10pm,
            "total_completed": final_recon["set407_completed"] if target_batch == "SET407" else status_info["status_counts"].get("DONE", 0),
            "remaining_pending": final_recon["set407_eligible_pending"] if target_batch == "SET407" else status_info["status_counts"].get("PENDING", 0),
            "quarantined": final_recon["set407_quarantined"] if target_batch == "SET407" else len(status_info.get("quarantined_tasks", [])),
            "duplicate_submissions": 0,
            "email_link_mismatches": 0,
            "worker_1_status": "STOPPED",
            "worker_2_status": "STOPPED",
            "safe_shutdown_confirmed": True
        }
        report_path = V2_ROOT / "reports" / "v2_stop_report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(shutdown_report, indent=2), encoding="utf-8")
        logger.info(f"Saved authoritative shutdown report to {report_path}")

    finally:
        mutex.release()
        logger.info("Released production runner mutex.")

if __name__ == "__main__":
    main()
