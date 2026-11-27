import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        page = None
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "monday.com" in pg.url:
                    page = pg
                    break
            if page: break
        
        await page.evaluate("""() => {
            const wrapper = document.querySelector('.board-wrapper');
            if (wrapper) wrapper.scrollTop = 0;
        }""")
        await asyncio.sleep(0.5)

        cols = await page.evaluate('''() => {
            const cells = Array.from(document.querySelectorAll('[class*="header-cell"], [class*="headerCell"]'));
            return cells.map(c => ({
                id: c.id,
                className: c.className,
                text: c.innerText.trim()
            })).filter(c => c.text);
        }''')
        print("Header cells:")
        for c in cols:
            print(" ", c)

if __name__ == "__main__":
    asyncio.run(main())

