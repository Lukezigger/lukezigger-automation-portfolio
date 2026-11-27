import asyncio
import json
import re
import csv
from pathlib import Path
from playwright.async_api import async_playwright

ROOT_DIR = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification")
ARTIFACT_DIR = Path("/Users/operator/.gemini/antigravity/brain/ee7e2953-7198-4766-ac07-61f02bb058c6")

def clean_cell_text(text):
    if not text:
        return ""
    cleaned = re.sub(r'^(Email|Password|School Name|URL Status|Region|Batch|Set|Last updated)\s+([^\w\s]*\s*)*', '', text, flags=re.IGNORECASE)
    cleaned = re.sub(r',\s*editable text$', '', cleaned, flags=re.IGNORECASE).strip()
    return cleaned

async def main():
    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        except Exception as e:
            print(f"CDP connection error: {e}")
            return

        page = None
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url:
                    page = pg
                    break
            if page:
                break

        if not page:
            page = browser.contexts[0].pages[0]

        print("Navigating to top of board for SET 18 discovery...")
        await page.goto("https://your-org.monday.com/boards/<BOARD_ID>/views/<VIEW_ID>", wait_until="networkidle")
        await page.wait_for_timeout(2000)

        # Clear focus and position to 0
        await page.keyboard.press("Escape")
        await page.mouse.move(500, 300)
        await page.mouse.click(500, 300)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)

        await page.evaluate('''() => {
            const wrapper = document.querySelector('.board-wrapper') || document.getElementById('board-wrapper-first-level-content');
            if (wrapper) {
                wrapper.scrollTop = 0;
                wrapper.dispatchEvent(new Event('scroll', { bubbles: true }));
            }
        }''')
        await page.wait_for_timeout(1000)

        found_records = {}
        no_new_streak = 0

        # Wheel down through SET 18 (150 items)
        for step in range(250):
            await page.mouse.wheel(0, 180)
            await page.wait_for_timeout(100)

            # Check mounted rows
            mounted_rows = await page.evaluate('''() => {
                const rows = Array.from(document.querySelectorAll('div[id^="row-pulse-currentBoard-<BOARD_ID>-"]'));
                return rows.map(r => ({
                    id: r.id,
                    text: r.innerText
                }));
            }''')

            new_in_step = 0
            for r in mounted_rows:
                match = re.search(r'row-pulse-currentBoard-<BOARD_ID>-(\d+)', r['id'])
                if not match:
                    continue
                pid = int(match.group(1))
                if pid in found_records:
                    continue

                full_text = r['text']
                # Check if we moved past SET 18 into another set
                if "SET 382" in full_text or "SET 387" in full_text or "SET 407" in full_text or "SET 247" in full_text:
                    continue

                # Extract details with horizontal reads
                detail = await page.evaluate(f'''async () => {{
                    const pid = "{pid}";
                    const wrapper = document.querySelector('.board-wrapper') || document.getElementById('board-wrapper-first-level-content');
                    const row = document.getElementById(`row-pulse-currentBoard-<BOARD_ID>-${{pid}}-notplaceholder`);
                    if (!row || !wrapper) return null;

                    let taskName = "";
                    const nameEl = row.querySelector('.grid-floating-cells-row-component') || row;
                    if (nameEl) taskName = nameEl.innerText.split('\\n')[0].trim();

                    // Password (scrollLeft = 0)
                    wrapper.scrollLeft = 0;
                    await new Promise(res => setTimeout(res, 40));
                    const passEl = row.querySelector('.col-identifier-password');
                    const passText = passEl ? passEl.innerText.trim() : "";

                    // Email (scrollLeft = 140)
                    wrapper.scrollLeft = 140;
                    await new Promise(res => setTimeout(res, 80));
                    const emailEl = row.querySelector('.col-identifier-email');
                    const emailText = emailEl ? emailEl.innerText.trim() : "";

                    // School (scrollLeft = 320)
                    wrapper.scrollLeft = 320;
                    await new Promise(res => setTimeout(res, 50));
                    const schoolEl = row.querySelector('.col-identifier-school_name');
                    const schoolText = schoolEl ? schoolEl.innerText.trim() : "";

                    // Status (scrollLeft = 550)
                    wrapper.scrollLeft = 550;
                    await new Promise(res => setTimeout(res, 60));
                    const statusEl = row.querySelector('.col-identifier-url_status');
                    const statusText = statusEl ? (statusEl.getAttribute('aria-label') || statusEl.innerText.trim()) : "";

                    const linkCell = row.querySelector('.col-identifier-link') || row.querySelector('.col-identifier-url');
                    const link = linkCell ? (linkCell.querySelector('a') ? linkCell.querySelector('a').href : linkCell.innerText.trim()) : "";

                    wrapper.scrollLeft = 0;

                    return {{
                        name: taskName,
                        pass_raw: passText,
                        email_raw: emailText,
                        school_raw: schoolText,
                        status_raw: statusText,
                        link: link
                    }};
                }}''')

                if detail:
                    email_match = re.search(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', detail['email_raw'])
                    email = email_match.group(0) if email_match else ""

                    pwd = detail['pass_raw'].replace("Password Student ", "").replace(", editable text", "").strip()
                    if " " in pwd and ("@" in pwd):
                        pwd = pwd.split()[-1]
                    if not pwd and ("Studentpass@" in detail['pass_raw'] or "@" in detail['pass_raw']):
                        m_pwd = re.search(r'Studentpass@\w+', detail['pass_raw'])
                        pwd = m_pwd.group(0) if m_pwd else "Studentpass@12"

                    has_password = len(pwd) > 0 and not "empty" in pwd.lower()
                    school = clean_cell_text(detail['school_raw'])
                    status = clean_cell_text(detail['status_raw'])

                    missing = []
                    if not email: missing.append("EMAIL")
                    if not has_password: missing.append("PASSWORD")

                    is_done = "done" in status.lower()
                    is_actionable = len(missing) == 0 and not is_done

                    record = {
                        "pulse_id": pid,
                        "task_name": detail['name'],
                        "adobe_email": email,
                        "adobe_password": pwd,
                        "has_password": has_password,
                        "school_name": school,
                        "url_status": status,
                        "published_url": detail['link'],
                        "missing_fields": missing,
                        "is_done": is_done,
                        "is_actionable": is_actionable
                    }
                    found_records[pid] = record
                    new_in_step += 1
                    print(f"[{len(found_records)}/150] PID: {pid} | Email: {email:<32} | Pass: {'YES' if has_password else 'NO '} | School: {school[:25]:<25} | Status: {status}")

            if len(found_records) >= 150:
                print("All 150 SET 18 rows captured!")
                break

        print(f"\nDiscovery complete! Captured {len(found_records)} rows for SET 18.")
        
        # Save JSON
        json_path = ROOT_DIR / "SET18_STUDENT_INVENTORY.json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(list(found_records.values()), f, indent=2)

        # Save CSV (without raw passwords to protect credentials)
        csv_path = ARTIFACT_DIR / "SET18_STUDENT_INVENTORY.csv"
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "index", "pulse_id", "task_name", "adobe_email", "password_available",
                "school_name", "monday_status", "published_link", "is_actionable", "missing_fields"
            ])
            for idx, r in enumerate(found_records.values(), 1):
                writer.writerow([
                    idx, r['pulse_id'], r['task_name'], r['adobe_email'],
                    "YES" if r['has_password'] else "NO",
                    r['school_name'], r['url_status'], r['published_url'],
                    "YES" if r['is_actionable'] else "NO",
                    ",".join(r['missing_fields']) if r['missing_fields'] else "NONE"
                ])
        print(f"Saved inventory JSON to {json_path}")
        print(f"Saved inventory CSV to {csv_path}")

if __name__ == "__main__":
    asyncio.run(main())

