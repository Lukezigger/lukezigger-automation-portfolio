from playwright.sync_api import sync_playwright
import time

def test():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        # Reset scroll to 0 and dispatch event
        page.evaluate('''() => {
            const el = document.getElementById('board-wrapper-first-level-content');
            if (el) {
                el.scrollTop = 0;
                el.dispatchEvent(new Event('scroll', { bubbles: true }));
            }
        }''')
        time.sleep(1.0)
        
        rows = page.evaluate('''() => {
            const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]')).map(r => r.id);
            return { count: rs.length, sample: rs.slice(0, 10) };
        }''')
        print("At scrollTop 0 with scroll event:", rows)

if __name__ == '__main__':
    test()

