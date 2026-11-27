#!/usr/bin/env python3
"""
LukeZigger AI — Master Scheduled Production Launcher (Launchd Target)
Scheduled Start: Daily at 06:00:00 AM IST
Daily Cutoff: 10:00:00 PM IST
Target Workflow: SET 164 Completion & Autonomous Recovery
"""

import sys
import os
import time
import subprocess
import sqlite3
import urllib.request
import logging
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

V2_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V2_ROOT))
sys.path.insert(0, str(V2_ROOT / "src"))

LOG_DIR = V2_ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "scheduled_6am_launcher.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] (6AMLauncher) %(message)s",
    handlers=[
        logging.FileHandler(str(LOG_FILE), encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("6AMLauncher")

PYTHON_EXEC = "/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-Overnight-WorkingCopy/.venv_mac/bin/python"
DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"
SUPERVISOR_SCRIPT = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/scripts/master_autonomous_batch_supervisor.py")
RECON_SCRIPT = V2_ROOT / "scripts" / "continuous_reconciliation_daemon.py"
SUPERVISOR_LOCK = Path("/tmp/lukezigger_autonomous_supervisor.lock")

IST = timezone(timedelta(hours=5, minutes=30))

def verify_internet_connectivity() -> bool:
    urls = [
        "https://express.adobe.com",
        "https://docs.google.com",
        "https://your-org.monday.com"
    ]
    all_ok = True
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                logger.info(f"[NETWORK] Reachable: {url} (status: {resp.status})")
        except Exception as e:
            logger.warning(f"[NETWORK] Probe to {url}: {e}")
            all_ok = False
    return all_ok

def is_supervisor_alive() -> bool:
    if not SUPERVISOR_LOCK.exists():
        return False
    try:
        pid = int(SUPERVISOR_LOCK.read_text().strip())
        os.kill(pid, 0)
        return True
    except Exception:
        return False

def audit_active_batch_readiness():
    inv_file = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/SET393_STUDENT_INVENTORY.json")
    if not inv_file.exists():
        logger.error("SET393 inventory not found!")
        return None
    with open(inv_file) as f:
        inv = json.load(f)
    pids = [str(r["pulse_id"]) for r in inv]
    placeholders = ",".join(["?"] * len(pids))
    
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    c.execute(f"""
        SELECT 
            COUNT(CASE WHEN status = 'DONE' THEN 1 END),
            COUNT(CASE WHEN published_url IS NOT NULL AND published_url != '' THEN 1 END),
            COUNT(CASE WHEN form_submitted = 1 THEN 1 END),
            COUNT(CASE WHEN status = 'MANUAL_RECONCILIATION_REQUIRED' THEN 1 END),
            COUNT(CASE WHEN status = 'CLAIMED' THEN 1 END),
            COUNT(CASE WHEN status = 'PENDING' THEN 1 END),
            COUNT(CASE WHEN status = 'FAILED' THEN 1 END)
        FROM tasks
        WHERE pulse_id IN ({placeholders});
    """, pids)
    row = c.fetchone()
    conn.close()
    
    counts = {
        "total": len(pids),
        "done": row[0],
        "published": row[1],
        "forms_submitted": row[2],
        "recon_pending": row[3],
        "claimed": row[4],
        "pending": row[5],
        "failed": row[6]
    }
    logger.info(f"[QUEUE AUDIT] Active Batch (SET 393) Status: Total={counts['total']}, Done={counts['done']}, Published={counts['published']}, Forms={counts['forms_submitted']}, Pending={counts['pending']}, Claimed={counts['claimed']}, Recon={counts['recon_pending']}, Failed={counts['failed']}")
    return counts

def ensure_master_supervisor_active():
    drain_file = V2_ROOT / "data" / "coordinator.drain"
    if drain_file.exists():
        logger.warning(f"[DRAIN_MODE] Production is strictly paused via persistent drain flag ({drain_file}). Scheduled launcher will NOT spawn supervisor.")
        return

    if is_supervisor_alive():
        logger.info("[SUPERVISOR] Master autonomous batch supervisor is ALIVE and actively managing SET 164.")
        return
        
    logger.info("[SUPERVISOR] Master supervisor is not running. Spawning autonomous batch supervisor...")
    cmd = [PYTHON_EXEC, str(SUPERVISOR_SCRIPT)]
    subprocess.Popen(cmd, cwd=str(V2_ROOT.parent))
    logger.info(f"[SUPERVISOR] Spawned supervisor process: {' '.join(cmd)}")

def main():
    logger.info("================================================================================")
    logger.info("LUKEZIGGER AI — 06:00:00 AM IST SCHEDULED PRODUCTION LAUNCHER TRIGGERED")
    logger.info(f"Current System Time: {datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S %Z')}")
    logger.info("================================================================================")
    
    # 1. Network Connectivity Check
    logger.info("[PREFLIGHT] Checking network connectivity...")
    verify_internet_connectivity()
    
    # 2. Queue Audit
    counts = audit_active_batch_readiness()
    
    # 3. Ensure Master Supervisor is Running
    ensure_master_supervisor_active()
    
    logger.info("================================================================================")
    logger.info("06:00:00 AM IST LAUNCH SEQUENCE COMPLETED SUCCESSFULLY")
    logger.info("================================================================================")

if __name__ == "__main__":
    main()
