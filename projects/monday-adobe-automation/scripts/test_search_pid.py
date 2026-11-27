from playwright.sync_api import sync_playwright
import time

def test_search_pid():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        search_inp = page.locator("input[aria-label*='Search / Filter Board' i]").first
        if not search_inp.count() or not search_inp.is_visible():
            search_inp = page.locator("input[placeholder*='Search' i]").first
            
        pid = "1000000018"
        search_inp.click()
        search_inp.fill(pid)
        time.sleep(2.0)
        
        rows = page.evaluate('''() => {
            const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
            return rs.map(r => ({ id: r.id, text: r.innerText.replace(/\\n/g, ' ') }));
        }''')
        print(f"Search for {pid} yielded {len(rows)} rows:")
        for r in rows:
            print(r)
            
        # Clear search
        search_inp.fill("")
        time.sleep(1.0)

if __name__ == '__main__':
    test_search_pid()

