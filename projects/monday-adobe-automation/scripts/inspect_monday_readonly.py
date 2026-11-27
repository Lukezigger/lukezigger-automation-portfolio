import asyncio
import json
from playwright.async_api import async_playwright

async def inspect():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp('http://localhost:9232')
        context = browser.contexts[0]
        pages = [pg for pg in context.pages if '<BOARD_ID>' in pg.url or 'monday.com' in pg.url]
        if not pages:
            print('No monday tab found')
            return
        page = pages[0]
        
        # Read visible groups from DOM
        groups = await page.evaluate('''() => {
            const nodes = document.querySelectorAll('[class*="group-title"], [data-walkthrough-id*="group-title"], .group-header-component');
            const res = [];
            for (const n of nodes) {
                if (n.textContent) res.push(n.textContent.trim());
            }
            return res;
        }''')
        print('VISIBLE_GROUPS:', set(groups))
        
        # Query monday board board_views or title
        title = await page.title()
        url = page.url
        print('TITLE:', title)
        print('URL:', url)

        # Check all rows on the board for any task designated as test
        row_names = await page.evaluate('''() => {
            const cells = document.querySelectorAll('[data-col-id="name"], [class*="name-cell"]');
            const names = [];
            for (const c of cells) {
                const text = c.textContent ? c.textContent.trim() : "";
                if (text) names.push(text);
            }
            return names;
        }''')
        print(f'Total visible row names: {len(row_names)}')
        test_rows = [r for r in row_names if 'test' in r.lower()]
        print(f'Test-designated rows found: {len(test_rows)}')
        if test_rows:
            print('Test rows:', test_rows[:10])

asyncio.run(inspect())

