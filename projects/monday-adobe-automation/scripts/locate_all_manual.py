from playwright.sync_api import sync_playwright
import time
import sqlite3
import re

def locate_all_manual():
    conn = sqlite3.connect("LukeZigger-Adobe-Agent-2-IsolatedDev/data/v2_coordinator.db")
    c = conn.cursor()
    c.execute("SELECT pulse_id FROM tasks WHERE status = 'MANUAL_RECONCILIATION_REQUIRED'")
    target_pids = set(r[0] for r in c.fetchall())
    conn.close()
    
    print(f"Targeting {len(target_pids)} manual reconciliation tasks")
    
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp('http://127.0.0.1:9232')
        ctx = b.contexts[0]
        page = ctx.pages[0]
        
        found_map = {}
        # Slow sweep from 5500 to 12000 in steps of 60px
        for st in range(5500, 12000, 60):
            page.evaluate("""(st) => {
                const el = document.getElementById('board-wrapper-first-level-content');
                if (el) {
                    el.scrollTop = st;
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
            }""", st)
            time.sleep(0.06)
            
            pids = page.evaluate("""() => {
                const rs = Array.from(document.querySelectorAll('[id*="row-pulse"]'));
                const res = [];
                for (const r of rs) {
                    const match = r.id.match(/row-pulse-currentBoard-<BOARD_ID>-(\\d+)-notplaceholder$/);
                    if (match) res.push(match[1]);
                }
                return res;
            }""")
            for pid in pids:
                if pid in target_pids and pid not in found_map:
                    found_map[pid] = st
                    print(f"Found {pid} at {st} ({len(found_map)}/{len(target_pids)})")
                    
        print(f"Total found: {len(found_map)} / {len(target_pids)}")
        missing = target_pids - set(found_map.keys())
        print(f"Missing ({len(missing)}):", missing)
        return found_map

if __name__ == '__main__':
    locate_all_manual()

