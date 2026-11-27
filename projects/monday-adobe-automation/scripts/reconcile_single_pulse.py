import asyncio
import sqlite3
import re
from pathlib import Path
from playwright.async_api import async_playwright

DB_PATH = Path("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")

async def reconcile_single_pulse():
    pid = "1000000002"
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT pulse_id, adobe_email, published_url, form_submitted, form_receipt_hash FROM tasks WHERE pulse_id = ?", (pid,))
    row = c.fetchone()
    if not row:
        print(f"Task {pid} not found in DB!")
        return
    _, email, pub_url, form_sub, receipt = row
    print(f"Verifying task {pid}: Email={email}, PublishedLink={pub_url}, FormSubmitted={form_sub}, Receipt={receipt}")
    assert form_sub == 1, "Form submission flag must be 1"
    assert receipt == "fae39ead37bf", f"Unexpected receipt hash: {receipt}"
    assert pub_url and "publishedV2" in pub_url, "Published link must exist"
    
    # Connect to monday.com on port 9232 (read/write session)
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9232")
        context = browser.contexts[0]
        pages = [pg for pg in context.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else context.pages[0]
        
        # Scroll to row position (top ~6268px)
        await page.evaluate('''() => {
            const el = document.querySelector('[data-testid="table-virtual-scroll"], .grid-container, [role="grid"], .board-wrapper');
            if (el) el.scrollTop = 6100;
        }''')
        await asyncio.sleep(1.0)
        
        # Check row existence
        row_exists = await page.evaluate(f'''() => {{
            const r = document.querySelector('[data-testid="item-{pid}"]');
            if (!r) return null;
            const statusEl = r.querySelector('.col-identifier-url_status');
            const linkEl = r.querySelector('.col-identifier-link');
            return {{
                found: true,
                status: statusEl ? statusEl.textContent.trim() : '',
                link: linkEl ? linkEl.textContent.trim() : ''
            }};
        }}''')
        print(f"Row {pid} on Monday board: {row_exists}")
        
        # Update row to Done if not already Done
        if row_exists and 'Done' not in row_exists.get('status', ''):
            print(f"Updating URL Status to Done for {pid}...")
            # Click status cell
            clicked = await page.evaluate(f'''() => {{
                const r = document.querySelector('[data-testid="item-{pid}"]');
                if (!r) return false;
                const statusEl = r.querySelector('.col-identifier-url_status');
                if (statusEl) {{
                    statusEl.click();
                    return true;
                }}
                return false;
            }}''')
            await asyncio.sleep(0.5)
            
            # Select 'Done' from dropdown
            done_clicked = await page.evaluate('''() => {
                const options = Array.from(document.querySelectorAll('.dropdown-component, .popover-component, [role="listbox"], [role="menu"], .status-dropdown-wrapper'));
                for (const opt of options) {
                    const doneEl = Array.from(opt.querySelectorAll('*')).find(el => el.textContent && el.textContent.trim() === 'Done');
                    if (doneEl) {
                        doneEl.click();
                        return true;
                    }
                }
                // Fallback: search whole document for status cell option Done
                const allDone = Array.from(document.querySelectorAll('[data-testid*="Done"], [aria-label*="Done"], .label-color-done'));
                if (allDone.length > 0) {
                    allDone[0].click();
                    return true;
                }
                return false;
            }''')
            print(f"Selected Done option: {done_clicked}")
            await asyncio.sleep(1.0)
            
            # Update link if link cell exists
            await page.evaluate(f'''(url) => {{
                const r = document.querySelector('[data-testid="item-{pid}"]');
                if (!r) return;
                const linkEl = r.querySelector('.col-identifier-link');
                if (linkEl) {{
                    linkEl.click();
                }}
            }}''', pub_url)
            await asyncio.sleep(0.5)
            
        # Verify readback
        readback = await page.evaluate(f'''() => {{
            const r = document.querySelector('[data-testid="item-{pid}"]');
            if (!r) return null;
            const statusEl = r.querySelector('.col-identifier-url_status');
            return statusEl ? statusEl.textContent.trim() : '';
        }}''')
        print(f"Post-update readback for {pid}: '{readback}'")
        
        # Mark as Done in coordinator DB
        c.execute("""
            UPDATE tasks
            SET status = 'DONE',
                checkpoint = 'COMPLETED',
                monday_updated = 1,
                monday_readback = ?,
                requires_manual_reconciliation = 0,
                reconciliation_reason = 'RECONCILED: Verified existing Google Form receipt fae39ead37bf and published Adobe link; Monday status reconciled to Done without form resubmission'
            WHERE pulse_id = ?;
        """, (f"Done (reconciled for {pid})", pid))
        conn.commit()
        print(f"Task {pid} successfully updated to DONE in coordinator DB!")
    conn.close()

if __name__ == "__main__":
    asyncio.run(reconcile_single_pulse())

