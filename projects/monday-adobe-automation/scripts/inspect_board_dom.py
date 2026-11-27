import sys
from playwright.sync_api import sync_playwright

def inspect():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        info = page.evaluate('''() => {
            const body = document.body;
            const groups = Array.from(document.querySelectorAll('[data-testid*="group-title"], [data-testid*="group-name"], .group-title-component, .group-header-component'));
            const groupTexts = groups.map(g => (g.innerText || '').trim()).filter(Boolean);
            const rows = Array.from(document.querySelectorAll('[data-pulse-id], [id*="row-pulse"]'));
            const rowIds = rows.map(r => r.getAttribute('data-pulse-id') || r.id).slice(0, 10);
            return {
                url: window.location.href,
                groupCount: groups.length,
                groupTexts: groupTexts,
                rowCount: rows.length,
                rowIdsSample: rowIds
            };
        }''')
        print("Page Info:", info)

if __name__ == '__main__':
    inspect()

