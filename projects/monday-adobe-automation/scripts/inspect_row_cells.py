from playwright.sync_api import sync_playwright

def inspect():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        row_info = page.evaluate('''() => {
            const row = document.querySelector('[id*="1000000018"]');
            if (!row) return null;
            const cells = Array.from(row.querySelectorAll('[data-col-id], [class*="col-identifier-"], [class*="cell-component"]'));
            return cells.map(c => ({
                className: c.className,
                colId: c.getAttribute('data-col-id'),
                text: (c.innerText || '').trim().replace(/\\s+/g, ' '),
                aria: c.getAttribute('aria-label')
            }));
        }''')
        print("Row 1000000018 cells:")
        for c in (row_info or []):
            print(c)

if __name__ == '__main__':
    inspect()

