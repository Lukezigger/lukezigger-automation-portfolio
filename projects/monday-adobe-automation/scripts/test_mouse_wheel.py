from playwright.sync_api import sync_playwright
import time

def test_wheel():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][0]
        
        # Position mouse in center of board
        page.mouse.move(500, 400)
        
        # Initial rows
        r0 = page.evaluate('() => Array.from(document.querySelectorAll("[id*=\'row-pulse\']")).map(r => r.id)')
        print(f"Initial row count: {len(r0)}, sample: {r0[:3]}")
        
        # Scroll down using mouse.wheel
        page.mouse.wheel(0, 1000)
        time.sleep(1.0)
        
        r1 = page.evaluate('() => Array.from(document.querySelectorAll("[id*=\'row-pulse\']")).map(r => r.id)')
        print(f"After wheel 1000 row count: {len(r1)}, sample: {r1[:3]}")

if __name__ == '__main__':
    test_wheel()

