from playwright.sync_api import sync_playwright
import time
import json

def expand_and_harvest():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9240")
        page = b.contexts[0].pages[0]

        res = page.evaluate("""async () => {
            const scroller = document.getElementById('board-wrapper-first-level-content');
            if (!scroller) return { error: 'No scroller found' };

            // Find all buttons that collapse/expand groups
            // In Monday, collapsed groups have buttons like .collapse-group-toggle-component or icons
            const toggles = Array.from(document.querySelectorAll('.collapse-group-toggle-component, [data-testid="collapse-group-toggle"], .grid-group-header, [data-walkthrough-id="collapse-group-toggle"]'));
            
            // Check state
            const state = window.globalStore.getState();
            const groups = state.groupsEntities || {};
            
            // Scroll through slowly and click any collapsed group header
            const totalH = scroller.scrollHeight;
            for (let y = 0; y < totalH; y += 500) {
                scroller.scrollTop = y;
                await new Promise(r => setTimeout(r, 60));
                
                // Click any collapsed toggle
                document.querySelectorAll('.collapse-group-toggle-component, [data-testid="collapse-group-toggle"], .grid-group-header .expand-icon, [aria-expanded="false"]').forEach(el => {
                    try {
                        if (el.getAttribute('aria-expanded') === 'false') {
                            el.click();
                        }
                    } catch(e) {}
                });
            }

            // Scroll back
            scroller.scrollTop = 0;
            await new Promise(r => setTimeout(r, 300));

            // Return pulse count
            const finalState = window.globalStore.getState();
            const pe = finalState.pulsesEntities || {};
            const pulses = [];
            for (let pid in pe) {
                const p = pe[pid];
                if (p) {
                    pulses.push({
                        pulse_id: String(pid),
                        name: p.name || p.title || '',
                        group_id: p.group_id
                    });
                }
            }

            return {
                pulseCount: pulses.length,
                pulses: pulses
            };
        }""")

        print(f"Total live pulses in Redux: {res.get('pulseCount')}")
        with open("live_monday_pulses_complete.json", "w") as f:
            json.dump(res.get("pulses", []), f, indent=2)
        print("Saved to live_monday_pulses_complete.json")

if __name__ == "__main__":
    expand_and_harvest()
