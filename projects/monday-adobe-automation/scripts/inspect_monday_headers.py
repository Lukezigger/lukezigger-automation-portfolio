import sys
from playwright.sync_api import sync_playwright

def inspect():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        print("Page URL:", page.url)
        print("Page Title:", page.title())
        headers = page.evaluate('''() => {
            const hs = Array.from(document.querySelectorAll('[data-testid*="column-header"], [role="columnheader"], .column-header-title, [class*="header-cell"]'));
            return hs.map(h => (h.innerText || '').trim().replace(/\\s+/g, ' ')).filter(Boolean);
        }''')
        print("Headers:", set(headers))

if __name__ == '__main__':
    inspect()

