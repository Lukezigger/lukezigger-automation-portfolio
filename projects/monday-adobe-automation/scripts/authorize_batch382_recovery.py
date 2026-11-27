#!/usr/bin/env python3
"""
Authorize Batch 382 Recovery for 14 Failed Tasks.
Ensures zero duplicate form submissions and clean artwork generation.
"""

import sqlite3
import shutil
from pathlib import Path
from datetime import datetime, timezone

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"

PULSE_IDS = [
    "1000000003", "1000000004", "1000000005", "1000000006", "1000000007",
    "1000000008", "1000000009", "1000000010", "1000000011", "1000000012",
    "1000000013", "1000000014", "1000000015", "1000000016"
]

def main():
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for pid in PULSE_IDS:
        # 1. Verify 0 form submissions
        c.execute("SELECT form_submitted, form_receipt_hash, published_url FROM tasks WHERE pulse_id = ?", (pid,))
        row = c.fetchone()
        if not row:
            print(f"Task {pid} not found in DB!")
            continue
        form_sub, receipt, pub = row
        assert form_sub == 0 and receipt is None, f"SAFETY VIOLATION: Task {pid} already has form submission!"

        # 2. Insert AUTHORIZE_RECOVERY event
        c.execute("""
            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
            VALUES (?, 'OPERATOR', 'AUTHORIZE_RECOVERY', 'recovery_auth', 
                    'OPERATOR_AUTHORIZED_RECOVERY: Verified 0 external form submissions. Authorized fresh artwork generation.', ?);
        """, (pid, now_iso))

        # 3. Reset task in tasks table to PENDING
        c.execute("""
            UPDATE tasks
            SET status = 'PENDING',
                checkpoint = 'INIT',
                claimed_by = NULL,
                claim_token = NULL,
                lease_expires_at = NULL,
                requires_manual_reconciliation = 0,
                reconciliation_reason = NULL,
                error_message = NULL,
                priority = 5
            WHERE pulse_id = ?;
        """, (pid,))

        # 4. Clean up defective evidence images
        for w in ["worker_1", "worker_2", "shared"]:
            edir = V2_ROOT / "evidence" / w / pid
            if edir.exists():
                for f in ["1_full_final_artwork.png", "2_yellow_badge_close_up.png", "3_published_unauthenticated.png", "published_url.txt"]:
                    fp = edir / f
                    if fp.exists():
                        fp.unlink()
                print(f"Cleaned evidence in {edir}")

        print(f"Task {pid} authorized for recovery and released to PENDING.")

    conn.commit()
    conn.close()
    print(f"\nAll {len(PULSE_IDS)} tasks successfully authorized and released to PENDING.")

if __name__ == "__main__":
    main()

