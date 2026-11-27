from playwright.sync_api import sync_playwright
import time

def test_filter():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][1]
        
        search_inp = page.locator("input[aria-label*='Search / Filter Board' i]").first
        search_inp.click()
        search_inp.fill("JAORA0687")
        time.sleep(2.0)
        
        rows = page.evaluate('''() => {
            const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]')).map(r => ({
                id: r.id,
                text: (r.innerText || '').trim().replace(/\\s+/g, ' ')
            }));
            return rs;
        }''')
        print("Filtered rows:", rows)
        
        # Clear filter
        search_inp.fill("")
        time.sleep(1.0)

if __name__ == '__main__':
    test_filter()

