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
        
        info = await page.evaluate('''() => {
            const out = { groups: [], boards: [], sample_items: [] };
            // Check window.monday
            try {
                if (window.__INITIAL_STATE__) {
                    out.has_initial_state = true;
                }
            } catch (e) {}

            // Find group headers via data-group-id or class
            const groups = Array.from(document.querySelectorAll('[data-group-id], .group-header-title, [class*="group-title"]'));
            out.groups = groups.map(g => g.innerText ? g.innerText.trim() : "").filter(Boolean);

            // Check if there are any search or filter tags visible
            const filters = Array.from(document.querySelectorAll('.filter-component, .search-filter-tag, [class*="filter-tag"]'));
            out.filters = filters.map(f => f.innerText ? f.innerText.trim() : "").filter(Boolean);

            return out;
        }''')
        print('BOARD INFO:', json.dumps(info, indent=2))

asyncio.run(inspect())

