from playwright.sync_api import sync_playwright

def inspect_scrollable():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][0]
        
        info = page.evaluate('''() => {
            const row = document.querySelector('[id*="row-pulse"]');
            let p = row;
            const chain = [];
            while (p && p !== document.body) {
                if (p.scrollHeight > p.clientHeight + 50) {
                    chain.push({
                        tag: p.tagName,
                        className: p.className,
                        id: p.id,
                        scrollTop: p.scrollTop,
                        scrollHeight: p.scrollHeight,
                        clientHeight: p.clientHeight
                    });
                }
                p = p.parentElement;
            }
            return chain;
        }''')
        print("Scrollable parent chain of row:", info)

if __name__ == '__main__':
    inspect_scrollable()

