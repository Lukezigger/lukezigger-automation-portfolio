from playwright.sync_api import sync_playwright

def inspect_page():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if '<BOARD_ID>' in pg.url and '/pulses/' not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        page.screenshot(path="LukeZigger-Adobe-Agent-2-IsolatedDev/logs/port9232_debug.png")
        print("Screenshot saved to LukeZigger-Adobe-Agent-2-IsolatedDev/logs/port9232_debug.png")

if __name__ == '__main__':
    inspect_page()

