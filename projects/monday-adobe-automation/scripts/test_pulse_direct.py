from playwright.sync_api import sync_playwright
import time

def test_pulse_direct():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url][1]
        
        pid = "1000000017"
        page.goto(f"https://your-org.monday.com/boards/<BOARD_ID>/pulses/{pid}", wait_until="domcontentloaded")
        time.sleep(3.0)
        
        # Check if row or modal opened
        info = page.evaluate('''(pid) => {
            const row = document.querySelector(`[id*="${pid}"]`);
            return {
                url: window.location.href,
                hasRow: !!row,
                rowId: row ? row.id : null,
                bodySnippet: document.body.innerText.slice(0, 300).replace(/\\s+/g, ' ')
            };
        }''', pid)
        print("Direct pulse nav info:", info)

if __name__ == '__main__':
    test_pulse_direct()

