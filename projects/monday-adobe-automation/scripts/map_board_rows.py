from playwright.sync_api import sync_playwright
import time

def map_rows():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        row_map = {}
        # Scan from 0 to 13500 in steps of 200
        for st in range(0, 13600, 200):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.08)
            rs = page.evaluate("""() => {
                const elements = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                return elements.map(el => {
                    const m = el.id.match(/row-pulse-currentBoard-<BOARD_ID>-(\\d+)-notplaceholder$/);
                    return m ? m[1] : null;
                }).filter(Boolean);
            }""")
            for pid in rs:
                if pid not in row_map:
                    row_map[pid] = st
        print(f"Total pulse rows discovered across 0-13500: {len(row_map)}")
        return row_map

if __name__ == '__main__':
    map_rows()

