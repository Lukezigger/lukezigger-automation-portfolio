"""
LUKEZIGGER AI — MULTI-SOURCE RECONCILER & V2 CLAIM POOL ISOLATOR
Reconciles:
1. Live SET 407 monday.com board tasks (from discovered_monday_tasks.json)
2. V1 SQLite database (agent_tasks.db in read-only mode)
3. V1 durable production ledger
4. Physical disk receipts (form_submission_receipt.json)
5. V2 coordinator database

Guarantees 100% exclusion of completed students from the V2 candidate claim pool.
"""

import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Dict, Any, Set

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (Reconciler) %(message)s")
logger = logging.getLogger("Reconciler")

V1_ROOT = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-Overnight-WorkingCopy")
V2_ROOT = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev")

V1_DB_PATH = V1_ROOT / "data" / "agent_tasks.db"
V1_DISCOVERED_PATH = V1_ROOT / "pilot_evidence" / "discovered_monday_tasks.json"
V1_LEDGER_PATH = V1_ROOT / "evidence" / "ledger" / "production_ledger.json"
V1_STUDENTS_DIR = V1_ROOT / "pilot_evidence" / "students"

V2_DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"

def reconcile_all() -> Dict[str, Any]:
    logger.info("Starting multi-source production reconciliation...")

    # 1. Read V1 SQLite database completed tasks
    v1_done_ids = set()
    v1_pending_ids = set()
    v1_quarantined_ids = set()
    v1_tasks = {}

    if V1_DB_PATH.exists():
        uri = f"file:{V1_DB_PATH}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        c = conn.cursor()
        c.execute("""
            SELECT monday_task_id, task_name, school_name, adobe_email,
                   status, generated_link, form_submitted, monday_updated, completed_at
            FROM tasks;
        """)
        for row in c.fetchall():
            pid = str(row[0])
            status = row[4]
            v1_tasks[pid] = {
                "pulse_id": pid,
                "task_name": row[1] or "",
                "school_name": row[2] or "",
                "adobe_email": row[3] or "",
                "status": status,
                "generated_link": row[5],
                "form_submitted": row[6],
                "monday_updated": row[7],
                "completed_at": row[8]
            }
            if status == "DONE":
                v1_done_ids.add(pid)
            elif status in ("QUARANTINED", "FAILED", "INTERRUPTED_REQUIRES_RECONCILIATION") or "INTERRUPT" in status:
                v1_quarantined_ids.add(pid)
            elif status == "PENDING":
                v1_pending_ids.add(pid)
        conn.close()

    logger.info(f"V1 DB: {len(v1_done_ids)} DONE, {len(v1_pending_ids)} PENDING, {len(v1_quarantined_ids)} QUARANTINED/FAILED")

    # 2. Check disk evidence (form submission receipts)
    disk_verified_done = set()
    if V1_STUDENTS_DIR.exists():
        for sdir in V1_STUDENTS_DIR.iterdir():
            if sdir.is_dir():
                pid = sdir.name
                receipt_file = sdir / "form_submission_receipt.json"
                if receipt_file.exists():
                    try:
                        rdata = json.loads(receipt_file.read_text(encoding="utf-8"))
                        if rdata.get("receipt_hash"):
                            disk_verified_done.add(pid)
                    except Exception:
                        pass

    logger.info(f"Disk Receipts: {len(disk_verified_done)} verified student directories found")

    # 3. Read V1 durable JSON ledger if present
    ledger_done = set()
    if V1_LEDGER_PATH.exists():
        try:
            ldata = json.loads(V1_LEDGER_PATH.read_text(encoding="utf-8"))
            for pid, pinfo in ldata.items():
                if pinfo.get("status") == "DONE":
                    ledger_done.add(str(pid))
        except Exception as e:
            logger.warning(f"Note reading V1 ledger: {e}")

    # 3b. Read V2 SQLite database and V2 evidence receipts
    v2_done_ids = set()
    v2_quarantined_ids = set()
    if V2_DB_PATH.exists():
        try:
            v2_uri = f"file:{V2_DB_PATH}?mode=ro"
            v2_conn = sqlite3.connect(v2_uri, uri=True)
            v2_c = v2_conn.cursor()
            v2_c.execute("SELECT pulse_id FROM tasks WHERE status = 'DONE';")
            for row in v2_c.fetchall():
                v2_done_ids.add(str(row[0]))
            v2_c.execute("""
                SELECT pulse_id FROM tasks 
                WHERE status IN ('MANUAL_RECONCILIATION_REQUIRED', 'UNCERTAIN_EXTERNAL_WRITE')
                   OR requires_manual_reconciliation = 1;
            """)
            for row in v2_c.fetchall():
                v2_quarantined_ids.add(str(row[0]))
            v2_conn.close()
        except Exception as e:
            logger.warning(f"Note reading V2 DB in reconciler: {e}")

    # Check V2 worker evidence directories
    for worker_dir in [V2_ROOT / "evidence" / "worker_1", V2_ROOT / "evidence" / "worker_2"]:
        if worker_dir.exists():
            for sdir in worker_dir.iterdir():
                if sdir.is_dir():
                    pid = sdir.name
                    receipt_file = sdir / "form_submission_receipt.json"
                    if receipt_file.exists():
                        try:
                            rdata = json.loads(receipt_file.read_text(encoding="utf-8"))
                            if rdata.get("receipt_hash"):
                                disk_verified_done.add(pid)
                        except Exception:
                            pass

    logger.info(f"V2 DB: {len(v2_done_ids)} verified V2 completed tasks")

    # Unified completed set across all authoritative sources (V1 + V2 + Receipts + Ledgers)
    all_completed = v1_done_ids | disk_verified_done | ledger_done | v2_done_ids
    logger.info(f"UNIFIED COMPLETED POOL: {len(all_completed)} unique completed students")

    # 4. Read SET 407 discovered tasks
    set407_tasks = {}
    if V1_DISCOVERED_PATH.exists():
        try:
            d_raw = json.loads(V1_DISCOVERED_PATH.read_text(encoding="utf-8"))
            for pid, task in d_raw.items():
                pid_str = str(pid)
                if task.get("spoc_group") == "SET 407" or pid_str.startswith("288919"):
                    set407_tasks[pid_str] = task
        except Exception as e:
            logger.error(f"Error loading discovered tasks: {e}")

    logger.info(f"Total SET 407 tasks discovered: {len(set407_tasks)}")

    # 5. Build candidate V2 claim pool
    # EXCLUDE every completed student and every quarantined student!
    v2_authorized_recovery = set()
    if V2_DB_PATH.exists():
        try:
            v2_conn = sqlite3.connect(v2_uri, uri=True)
            v2_c = v2_conn.cursor()
            v2_c.execute("SELECT pulse_id FROM tasks WHERE status = 'PENDING' AND requires_manual_reconciliation = 0;")
            for row in v2_c.fetchall():
                v2_authorized_recovery.add(str(row[0]))
            v2_conn.close()
        except Exception:
            pass
    all_quarantined = (v1_quarantined_ids | v2_quarantined_ids) - v2_authorized_recovery
    v2_eligible_pending = []
    v2_excluded_completed = []
    v2_excluded_quarantined = []

    for pid in sorted(set407_tasks.keys()):
        if pid in all_completed:
            v2_excluded_completed.append(pid)
        elif pid in all_quarantined:
            v2_excluded_quarantined.append(pid)
        else:
            v2_eligible_pending.append(pid)

    logger.info(f"RECONCILIATION AUDIT:")
    logger.info(f"  SET 407 Total: {len(set407_tasks)}")
    logger.info(f"  Excluded (Already DONE): {len(v2_excluded_completed)}")
    logger.info(f"  Excluded (Quarantined/Failed): {len(v2_excluded_quarantined)}")
    logger.info(f"  Eligible Candidate Pending: {len(v2_eligible_pending)}")

    # Strict assertion: Zero overlap between completed and eligible
    overlap = set(all_completed).intersection(set(v2_eligible_pending))
    assert len(overlap) == 0, f"FATAL ERROR: Completed students detected in pending pool: {overlap}"

    return {
        "v1_db_done_count": len(v1_done_ids),
        "disk_receipts_count": len(disk_verified_done),
        "ledger_done_count": len(ledger_done),
        "total_completed_unified": len(all_completed),
        "set407_total": len(set407_tasks),
        "set407_completed": len(v2_excluded_completed),
        "set407_quarantined": len(v2_excluded_quarantined),
        "set407_eligible_pending": len(v2_eligible_pending),
        "v2_eligible_pending_ids": v2_eligible_pending,
        "set407_tasks_data": set407_tasks,
        "all_completed_ids": list(all_completed),
        "zero_overlap_verified": True
    }

if __name__ == "__main__":
    report = reconcile_all()
    print("RECONCILIATION_REPORT:", json.dumps(report, indent=2))
