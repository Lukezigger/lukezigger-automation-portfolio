from playwright.sync_api import sync_playwright

def check():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        res = page.evaluate('''() => {
            const scrollables = [];
            document.querySelectorAll('*').forEach(el => {
                if (el.scrollHeight > el.clientHeight + 100 && el.clientHeight > 100) {
                    scrollables.push({
                        tag: el.tagName,
                        className: el.className,
                        id: el.id,
                        scrollTop: el.scrollTop,
                        scrollHeight: el.scrollHeight,
                        clientHeight: el.clientHeight
                    });
                }
            });
            const rows = Array.from(document.querySelectorAll('[id*="row-pulse"]')).map(r => r.id);
            return { scrollables, rowCount: rows.length, sampleRows: rows.slice(0, 5) };
        }''')
        print(res)

if __name__ == '__main__':
    check()

