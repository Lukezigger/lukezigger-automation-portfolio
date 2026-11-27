from playwright.sync_api import sync_playwright
import time

def test_search():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        # Choose page 1 which is active
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][1]
        
        # Test finding search input
        inps = page.locator("input[placeholder*='Search' i], input[aria-label*='Search' i]").all()
        print(f"Found {len(inps)} search inputs")
        for i, inp in enumerate(inps):
            print(f"Input {i}: placeholder={inp.get_attribute('placeholder')}, aria={inp.get_attribute('aria-label')}, visible={inp.is_visible()}")

if __name__ == '__main__':
    test_search()

