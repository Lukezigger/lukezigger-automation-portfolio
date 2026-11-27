from playwright.sync_api import sync_playwright
import time

def reset_and_check():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        for pg in ctx.pages:
            if '/pulses/' in pg.url:
                pg.goto('https://your-org.monday.com/boards/<BOARD_ID>', wait_until='domcontentloaded')
        time.sleep(2.0)
        
        for i, pg in enumerate(ctx.pages):
            if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url:
                rs = pg.evaluate('''() => {
                    const rows = Array.from(document.querySelectorAll('[id*="row-pulse"]')).map(r => r.id);
                    return { count: rows.length, sample: rows.slice(0, 5) };
                }''')
                print(f"Page {i}: {rs}")

if __name__ == '__main__':
    reset_and_check()

