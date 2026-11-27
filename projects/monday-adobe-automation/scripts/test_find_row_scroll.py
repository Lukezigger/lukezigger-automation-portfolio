from playwright.sync_api import sync_playwright
import time
import sys
from pathlib import Path

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
sys.path.insert(0, str(V2_ROOT))

from src.browser.monday import MondayBoardClient

def test_row_locate():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        # Get the page
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][0]
        
        # Test finding 1000000018
        pid = "1000000018"
        
        # Try a few scroll positions from 5500 to 7500
        found = False
        for st in range(5500, 8000, 200):
            page.evaluate(f"""(st) => {{
                const el = document.querySelector('[data-testid="table-virtual-scroll"], .grid-container, [role="grid"], .board-wrapper');
                if (el) {{
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', {{ bubbles: true }}));
                }}
            }}""", st)
            time.sleep(0.4)
            row = page.query_selector(f"[id*='{pid}']")
            if row:
                print(f"Row {pid} FOUND at scrollTop {st}!")
                # Check status
                status_text = row.inner_text()
                print(f"Row text: {status_text.replace(chr(10), ' ')[:100]}")
                found = True
                break
        if not found:
            print(f"Row {pid} not found in 5500-8000 range")

if __name__ == '__main__':
    test_row_locate()

