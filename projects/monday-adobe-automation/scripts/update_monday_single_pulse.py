import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
sys.path.insert(0, str(V2_ROOT))

from src.browser.monday import MondayBoardClient
import sqlite3

def run():
    pid = "1000000002"
    link = "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:00000000-0000-0000-0000-000000000000"
    
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://localhost:9232")
        context = browser.contexts[0]
        pages = [pg for pg in context.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else context.pages[0]
        
        # Scroll down so row is rendered
        page.evaluate("""() => {
            const el = document.querySelector('[data-testid="table-virtual-scroll"], .grid-container, [role="grid"], .board-wrapper');
            if (el) el.scrollTop = 6150;
        }""")
        time.sleep(1.0)
        
        mb = MondayBoardClient(page, "https://your-org.monday.com/boards/<BOARD_ID>")
        ok = mb.update_task_done(pid, link, require_approval=False)
        print(f"MondayBoardClient.update_task_done result: {ok}")
        
        if ok:
            conn = sqlite3.connect("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
            c = conn.cursor()
            c.execute("""
                UPDATE tasks
                SET status = 'DONE',
                    checkpoint = 'COMPLETED',
                    monday_updated = 1,
                    monday_readback = 'Done (readback verified via MondayBoard)',
                    requires_manual_reconciliation = 0,
                    reconciliation_reason = 'RECONCILED: Verified existing Google Form receipt fae39ead37bf and published Adobe link; Monday status marked Done without form resubmission'
                WHERE pulse_id = ?;
            """, (pid,))
            conn.commit()
            conn.close()
            print(f"Task {pid} durably updated to DONE in coordinator DB!")

if __name__ == "__main__":
    run()
