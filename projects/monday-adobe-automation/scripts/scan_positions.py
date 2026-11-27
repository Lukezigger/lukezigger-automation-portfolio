import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

V2_ROOT = Path("LukeZigger-Adobe-Agent-2-IsolatedDev").resolve()
sys.path.insert(0, str(V2_ROOT))

def scan_set382_positions():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        pos_map = {}
        for st in range(5200, 12800, 120):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.15)
            
            pids = page.evaluate("""() => {
                const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                const found = [];
                for (const r of rs) {
                    const m = r.id.match(/row-pulse-currentBoard-<BOARD_ID>-(\\d+)-notplaceholder$/);
                    if (m) found.push(m[1]);
                }
                return found;
            }""")
            for pid in pids:
                if pid not in pos_map:
                    pos_map[pid] = st
        print(f"Scanned complete: Found {len(pos_map)} pulse rows on board")
        return pos_map

if __name__ == "__main__":
    scan_set382_positions()

