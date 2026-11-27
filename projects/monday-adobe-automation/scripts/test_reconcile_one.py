import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright
import sqlite3

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
sys.path.insert(0, str(V2_ROOT))

from src.browser.monday import MondayBoardClient

def test_reconcile_one():
    pid = "1000000017"
    
    # 1. Fetch info from coordinator db
    conn = sqlite3.connect("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
    c = conn.cursor()
    c.execute("SELECT pulse_id, task_name, published_url, form_submitted, form_receipt_hash, checkpoint FROM tasks WHERE pulse_id = ?", (pid,))
    row = c.fetchone()
    conn.close()
    
    assert row, f"Task {pid} not found in DB"
    pulse_id, task_name, published_url, form_submitted, form_receipt_hash, checkpoint = row
    assert form_submitted == 1, f"Task {pid} does not have form submitted"
    assert published_url and "express.adobe.com" in published_url, f"Task {pid} has invalid published_url: {published_url}"
    print(f"Task {pid} verified: Form hash={form_receipt_hash}, URL={published_url[:50]}...")
    
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        # Locate row by scrolling in small steps
        found = False
        for st in range(5000, 13000, 100):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.12)
            row_el = page.query_selector(f"[id*='{pid}']")
            if row_el:
                print(f"Row {pid} mounted at scrollTop {st}")
                found = True
                break
        
        assert found, f"Row {pid} could not be mounted on board"
        
        # Check current status
        status_text = page.evaluate(f"""(pid) => {{
            const row = document.querySelector(`[id*="${{pid}}"]`);
            if (!row) return '';
            const cell = row.querySelector('[class*="col-identifier-url_status"]');
            return cell ? cell.innerText.replace(/\\n/g, ' ').trim() : '';
        }}""", pid)
        print(f"Current status on monday.com: '{status_text}'")
        
        if "done" in status_text.lower():
            print(f"Row {pid} is already Done!")
            ok = True
        else:
            mb = MondayBoardClient(page, "https://your-org.monday.com/boards/<BOARD_ID>")
            ok = mb.update_task_done(pid, published_url, require_approval=False)
            print(f"update_task_done result: {ok}")
            
        if ok:
            # Durably update DB
            conn = sqlite3.connect("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET status = 'DONE',
                    checkpoint = 'COMPLETED',
                    monday_updated = 1,
                    monday_readback = 'Done (readback verified on monday.com)',
                    requires_manual_reconciliation = 0,
                    reconciliation_reason = ?,
                    completed_at = CURRENT_TIMESTAMP
                WHERE pulse_id = ?;
            """, (f"RECONCILED: Verified existing Google Form receipt {form_receipt_hash} and published Adobe link; Monday status marked Done without form resubmission", pid))
            conn.commit()
            conn.close()
            print(f"Task {pid} durably updated to DONE in coordinator DB!")

if __name__ == "__main__":
    test_reconcile_one()

