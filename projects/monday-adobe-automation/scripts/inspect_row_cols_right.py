from playwright.sync_api import sync_playwright

def inspect():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        # Scroll right
        page.evaluate('''() => {
            const el = document.querySelector('[data-testid="table-virtual-scroll"], .grid-container, [role="grid"], .board-wrapper');
            if (el) el.scrollLeft = 2000;
        }''')
        
        cols = page.evaluate('''() => {
            const row = document.querySelector('[id*="1000000018"]');
            if (!row) return [];
            return Array.from(row.querySelectorAll('[class*="col-identifier-"]')).map(c => {
                const cls = Array.from(c.classList).filter(x => x.startsWith('col-identifier-')).join(' ');
                return { cls, text: (c.innerText || '').trim().replace(/\\s+/g, ' ') };
            });
        }''')
        print("Scrolled cols:", cols)

if __name__ == '__main__':
    inspect()

