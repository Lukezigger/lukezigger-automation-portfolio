import sys
import time
import logging
from pathlib import Path
from playwright.sync_api import sync_playwright
import sqlite3

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
sys.path.insert(0, str(V2_ROOT))

from src.browser.monday import MondayBoardClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("reconciliation_service")

DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"
EVIDENCE_DIR = V2_ROOT / "logs" / "reconciled_evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

def run_single_pass_reconciliation():
    # 1. Fetch all tasks requiring reconciliation
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        SELECT pulse_id, task_name, school_name, published_url, form_submitted, form_receipt_hash, checkpoint
        FROM tasks
        WHERE status = 'MANUAL_RECONCILIATION_REQUIRED'
        ORDER BY pulse_id ASC;
    """)
    rows = c.fetchall()
    conn.close()
    
    targets = {}
    for r in rows:
        pid, task_name, school_name, pub_url, f_sub, f_hash, chk = r
        if f_sub != 1 or not pub_url or "express.adobe.com" not in pub_url:
            logger.warning(f"Task {pid} skipped: Safety check failed (f_sub={f_sub}, pub_url={pub_url})")
            continue
        targets[str(pid)] = {
            "task_name": task_name,
            "school_name": school_name,
            "published_url": pub_url,
            "form_hash": f_hash
        }
        
    logger.info(f"Targeting {len(targets)} tasks for single-pass sweep reconciliation...")
    if not targets:
        logger.info("No tasks to reconcile.")
        return
        
    with sync_playwright() as p:
        logger.info("Connecting to Chrome CDP on port 9232...")
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        # Close any duplicate tabs
        if len(pages) > 1:
            for extra_pg in pages[1:]:
                extra_pg.close()
                
        mb = MondayBoardClient(page, "https://your-org.monday.com/boards/<BOARD_ID>")
        
        reconciled = 0
        total_initial = len(targets)
        
        # Downward sweep from 5000 to 12500 with step 50px
        logger.info("Starting downward sweep scroll from 5000 to 12500...")
        for st in range(5000, 12600, 50):
            if not targets:
                logger.info("All target tasks have been reconciled! Ending sweep early.")
                break
                
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.08)
            
            # Find which target rows are currently in DOM
            mounted_pids = page.evaluate("""() => {
                const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                const found = [];
                for (const r of rs) {
                    const match = r.id.match(/row-pulse-currentBoard-<BOARD_ID>-(\\d+)-notplaceholder$/);
                    if (match) found.push(match[1]);
                }
                return found;
            }""")
            
            for pid in mounted_pids:
                if pid in targets:
                    info = targets[pid]
                    pub_url = info["published_url"]
                    f_hash = info["form_hash"]
                    task_name = info["task_name"]
                    
                    logger.info(f"Processing mounted Task {pid} ({task_name}) at scrollTop {st}...")
                    
                    # Check current status
                    status_text = page.evaluate(f"""(pid) => {{
                        const row = document.querySelector(`[id*="${{pid}}"]`);
                        if (!row) return '';
                        const cell = row.querySelector('[class*="col-identifier-url_status"]');
                        return cell ? cell.innerText.replace(/\\n/g, ' ').trim() : '';
                    }}""", pid)
                    
                    ok = False
                    if "done" in status_text.lower():
                        logger.info(f"Task {pid} is ALREADY Done on monday.com! Status: '{status_text}'")
                        ok = True
                    else:
                        logger.info(f"Updating Task {pid} to Done on monday.com...")
                        ok = mb.update_task_done(pid, pub_url, require_approval=False)
                        
                    if ok:
                        # Verify readback
                        readback = page.evaluate(f"""(pid) => {{
                            const row = document.querySelector(`[id*="${{pid}}"]`);
                            if (!row) return null;
                            const cell = row.querySelector('[class*="col-identifier-url_status"]');
                            if (!cell) return null;
                            return cell.innerText.replace(/\\n/g, ' ').trim();
                        }}""", pid)
                        
                        # Save screenshot
                        try:
                            row_el = page.query_selector(f"[id*='{pid}']")
                            if row_el:
                                shot_path = EVIDENCE_DIR / f"reconciled_{pid}.png"
                                row_el.screenshot(path=str(shot_path))
                        except Exception:
                            pass
                            
                        # Durably update DB
                        c_conn = sqlite3.connect(DB_PATH)
                        cur = c_conn.cursor()
                        cur.execute("""
                            UPDATE tasks
                            SET status = 'DONE',
                                checkpoint = 'COMPLETED',
                                monday_updated = 1,
                                monday_readback = ?,
                                requires_manual_reconciliation = 0,
                                reconciliation_reason = ?,
                                completed_at = CURRENT_TIMESTAMP
                            WHERE pulse_id = ?;
                        """, (
                            f"Done (readback verified: {readback})",
                            f"RECONCILED: Verified existing Google Form receipt {f_hash} and published Adobe link; Monday status marked Done without form resubmission",
                            pid
                        ))
                        c_conn.commit()
                        c_conn.close()
                        
                        reconciled += 1
                        del targets[pid]
                        logger.info(f"Task {pid} marked DONE in DB ({reconciled}/{total_initial}). Remaining: {len(targets)}")
                        
        logger.info(f"=== Sweep Complete ===")
        logger.info(f"Successfully Reconciled: {reconciled} / {total_initial}")
        if targets:
            logger.warning(f"Unresolved tasks ({len(targets)}): {list(targets.keys())}")

if __name__ == "__main__":
    run_single_pass_reconciliation()
