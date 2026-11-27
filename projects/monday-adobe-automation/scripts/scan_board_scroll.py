from playwright.sync_api import sync_playwright
import time

def find_rows():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        found = {}
        # Scroll through the board in steps
        for st in range(5000, 13000, 300):
            page.evaluate(f'''() => {{
                const el = document.querySelector('[data-testid="table-virtual-scroll"], .grid-container, [role="grid"], .board-wrapper');
                if (el) el.scrollTop = {st};
            }}''')
            time.sleep(0.2)
            rows = page.evaluate('''() => {
                const rs = Array.from(document.querySelectorAll('[data-pulse-id], [id*="row-pulse"]'));
                return rs.map(r => {
                    const m = r.id.match(/(\\d{10})/);
                    return m ? m[1] : null;
                }).filter(Boolean);
            }''')
            for r in rows:
                if r not in found:
                    found[r] = st
        print(f"Total unique pulse IDs found in scroll scan: {len(found)}")
        print("Sample found pulses:", list(found.keys())[:10])
        return found

if __name__ == '__main__':
    find_rows()

