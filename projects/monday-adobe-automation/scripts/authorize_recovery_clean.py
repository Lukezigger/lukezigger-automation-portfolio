import sqlite3
import json
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
CANONICAL_TEMPLATE = (
    "https://express.adobe.com/design/template/"
    "urn:aaid:sc:VA6C2:<TEMPLATE_ID>"
    "?width=1080&height=1350&unit=px&format=jpg&category=design"
)

def authorize_recovery():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    
    # The 4 tasks that need fresh artwork generation with verified 0 form submissions:
    # 1000000020, 1000000005, 1000000004, 1000000003
    target_pids = ["1000000020", "1000000005", "1000000004", "1000000003"]
    
    for pid in target_pids:
        c.execute("SELECT pulse_id, adobe_email, form_submitted, monday_updated, status, checkpoint FROM tasks WHERE pulse_id = ?", (pid,))
        row = c.fetchone()
        if not row: continue
        _, email, form_sub, mon_up, status, cp = row
        assert form_sub == 0, f"Cannot authorize {pid}, form already submitted!"
        assert mon_up == 0, f"Cannot authorize {pid}, monday already updated!"
        
        # 1. Clear any old published URL from DB and delete published_url.txt from evidence folder
        c.execute("""
            UPDATE tasks
            SET status = 'PENDING',
                checkpoint = 'INIT',
                claimed_by = NULL,
                claim_token = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL,
                published_url = NULL,
                requires_manual_reconciliation = 0,
                reconciliation_reason = 'OPERATOR_AUTHORIZED_RECOVERY: Verified 0 external form submissions. Authorized fresh artwork generation.',
                template_url = ?,
                error_message = NULL,
                priority = 5
            WHERE pulse_id = ?;
        """, (CANONICAL_TEMPLATE, pid))
        
        # 2. Add AUTHORIZE_RECOVERY event to audit_events
        c.execute("""
            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
            VALUES (?, 'coordinator', 'AUTHORIZE_RECOVERY', 'operator_authorized', 'Verified 0 form submissions, authorized fresh Adobe publication', ?);
        """, (pid, now_iso))
        
        # 3. Clean published_url.txt from evidence directory if present
        for wdir in ["worker_1", "worker_2", "evidence"]:
            p_txt = Path(f"LukeZigger-Adobe-Agent-2-IsolatedDev/evidence/{wdir}/{pid}/published_url.txt")
            if p_txt.exists():
                p_txt.unlink()
                print(f"Removed stale published_url.txt from {p_txt}")
                
        print(f"Task {pid} ({email}) authorized and released to PENDING with priority 5.")
        
    conn.commit()
    conn.close()
    print("All 4 recovery tasks authorized cleanly!")

if __name__ == "__main__":
    authorize_recovery()

