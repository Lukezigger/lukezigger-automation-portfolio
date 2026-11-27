from playwright.sync_api import sync_playwright
import time
import re

def find_pid_pos():
    pid = "1000000018"
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        for st in range(0, 13500, 100):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.08)
            row = page.query_selector(f"[id*='{pid}']")
            if row:
                print(f"PID {pid} found at scrollTop = {st}!")
                return st
        print(f"PID {pid} not found anywhere between 0 and 13500")

if __name__ == '__main__':
    find_pid_pos()

