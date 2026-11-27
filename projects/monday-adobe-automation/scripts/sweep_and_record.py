from playwright.sync_api import sync_playwright
import time

def sweep_and_record():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        found = {}
        for st in range(5000, 13000, 100):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.12)
            
            pids = page.evaluate("""() => {
                const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                const res = [];
                for (const r of rs) {
                    const match = r.id.match(/(\\d{10})/);
                    if (match) res.push(match[1]);
                }
                return res;
            }""")
            for pid in pids:
                if pid not in found:
                    found[pid] = st
                    
        print(f"Sweep completed: Found {len(found)} pulse rows!")
        print("Sample discovered pulse IDs:", list(found.keys())[:15])
        return found

if __name__ == '__main__':
    sweep_and_record()

