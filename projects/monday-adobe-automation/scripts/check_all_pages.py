from playwright.sync_api import sync_playwright

def check_pages():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        for i, pg in enumerate(ctx.pages):
            if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url:
                rows = pg.evaluate('''() => {
                    const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]')).map(r => r.id);
                    return { count: rs.length, sample: rs.slice(0, 5) };
                }''')
                print(f"Page {i} ({pg.url}): {rows}")

if __name__ == '__main__':
    check_pages()

