from playwright.sync_api import sync_playwright

def inspect_pulse_modal():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        # find the page that navigated to pulses
        page = [pg for pg in ctx.pages if '/pulses/' in pg.url][0]
        
        info = page.evaluate('''() => {
            const modal = document.querySelector('[data-testid*="pulse-card"], [class*="pulse-card"], [role="dialog"], .slide-panel');
            const statusBtns = Array.from(document.querySelectorAll('[data-col-type="status"], [class*="status-component"], [class*="status-picker"], button[aria-label*="Status" i]')).map(b => ({
                text: (b.innerText || '').trim(),
                aria: b.getAttribute('aria-label'),
                className: b.className
            }));
            return {
                title: document.title,
                statusBtns: statusBtns,
                allButtons: Array.from(document.querySelectorAll('button')).map(b => (b.innerText || b.getAttribute('aria-label') || '').trim()).filter(Boolean).slice(0, 20)
            };
        }''')
        print(info)

if __name__ == '__main__':
    inspect_pulse_modal()

