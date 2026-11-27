import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
CANONICAL_TEMPLATE = (
    "https://express.adobe.com/design/template/"
    "urn:aaid:sc:VA6C2:<TEMPLATE_ID>"
    "?width=1080&height=1350&unit=px&format=jpg&category=design"
)

def repair_failed_tasks():
    failed_pids = ["1000000003", "1000000004", "1000000019", "1000000020", "1000000005"]
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    
    repaired = 0
    for pid in failed_pids:
        c.execute("SELECT pulse_id, adobe_email, status, checkpoint, form_submitted, published_url, monday_updated, error_message FROM tasks WHERE pulse_id = ?", (pid,))
        row = c.fetchone()
        if not row:
            print(f"Task {pid} not found!")
            continue
        _, email, status, cp, form_sub, pub_url, mon_up, err = row
        print(f"Task {pid} ({email}): status={status}, cp={cp}, form_sub={form_sub}, mon_up={mon_up}, err={err}")
        
        # Verify ZERO external form submissions
        if form_sub != 0 or mon_up != 0:
            print(f"CRITICAL: Cannot reset {pid}, external write detected! form_sub={form_sub}, mon_up={mon_up}")
            continue
            
        # Repair task back to PENDING with priority 10
        c.execute("""
            UPDATE tasks
            SET status = 'PENDING',
                checkpoint = 'INIT',
                claimed_by = NULL,
                claim_token = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL,
                requires_manual_reconciliation = 0,
                reconciliation_reason = 'REPAIRED: Fail-closed visual QA/link timeout reset; verified 0 external form submissions and 0 monday updates',
                template_url = ?,
                error_message = NULL,
                priority = 10
            WHERE pulse_id = ?;
        """, (CANONICAL_TEMPLATE, pid))
        
        audit_details = json.dumps({
            "action": "REPAIR_FAIL_CLOSED_TASK",
            "pulse_id": pid,
            "previous_error": err,
            "previous_checkpoint": cp,
            "form_submitted": form_sub,
            "monday_updated": mon_up,
            "timestamp": now_iso
        })
        c.execute("""
            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
            VALUES (?, 'coordinator', 'REPAIR_FAIL_CLOSED_TASK', 'batch382_repair', ?, ?);
        """, (pid, audit_details, now_iso))
        repaired += 1
        print(f"Successfully repaired {pid} back to PENDING.")
        
    conn.commit()
    conn.close()
    print(f"Total tasks repaired: {repaired} / {len(failed_pids)}")

if __name__ == "__main__":
    repair_failed_tasks()

