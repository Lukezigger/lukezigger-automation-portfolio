from playwright.sync_api import sync_playwright
import time
import json
import sqlite3

def find_missing():
    conn = sqlite3.connect("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
    c = conn.cursor()
    c.execute("SELECT pulse_id FROM tasks WHERE status = 'MANUAL_RECONCILIATION_REQUIRED'")
    manual_pids = set(r[0] for r in c.fetchall())
    conn.close()
    
    print(f"Total manual reconciliation pids in DB: {len(manual_pids)}")
    
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        # Continuous slow scroll using wheel or smooth scrollTop
        found = {}
        for st in range(0, 13600, 80):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.04)
            rs = page.evaluate("""() => {
                const elements = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                return elements.map(el => {
                    const m = el.id.match(/row-pulse-currentBoard-<BOARD_ID>-(\\d+)-notplaceholder$/);
                    return m ? m[1] : null;
                }).filter(Boolean);
            }""")
            for pid in rs:
                if pid not in found:
                    found[pid] = st
                    
    matched = manual_pids.intersection(set(found.keys()))
    print(f"Total rows found on board: {len(found)}")
    print(f"Matched manual tasks: {len(matched)} / {len(manual_pids)}")
    missing = manual_pids - matched
    if missing:
        print(f"Missing sample: {list(missing)[:5]}")
    return found

if __name__ == '__main__':
    find_missing()

