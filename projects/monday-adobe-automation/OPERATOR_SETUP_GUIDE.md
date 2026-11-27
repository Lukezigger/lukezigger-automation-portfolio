# LukeZigger AI Studio — Operator Setup & Handover Guide
**Desktop Automation System for 10 Operator Workstations (macOS & Windows)**

---

## Overview

**LukeZiggerStudio** is a cross-platform desktop application designed to run two human-paced automation workers concurrently on Monday.com and Adobe Express. Each of the 10 operators runs their own assigned Monday.com board using their personal Google/Gmail accounts, with zero API tokens required.

---

## 4-Step Operator Quick Start

### Step 1: Launch the Application
- **On macOS:** Double-click `LukeZiggerStudio.app` (or launch via `python3 app_launcher.py`).
- **On Windows:** Double-click `LukeZiggerStudio.exe` (or launch via `python app_launcher.py`).
- Upon launch, the dashboard will display your unique **Operator Machine ID** (e.g., `OPERATOR-XXXXXXXX`).

### Step 2: Open Monday & Lock Your Board
1. Click the **🔑 Open Monday & Lock Board** button in the dashboard.
2. A dedicated Chrome browser will open automatically on port `9240`.
3. Sign in to Monday.com using your personal **Google / Gmail account**.
4. Click on your **assigned Monday.com board** (e.g., *Week 3 - Set 378*).
5. The system will detect the board URL, extract the board title, dynamically map all columns (`Student Name`, `Email`, `Password`, `Status`, `Owner`), and lock onto the board.
6. The dashboard will update showing **Board Name**, **Board ID**, and **Mapped Columns**.

### Step 3: Start the 2-Worker Shift
1. Click **▶ Start 2-Worker Shift**.
2. The system automatically launches:
   - **Worker 1 (CDP 9241):** Processes items in Sequence 0 – 299.
   - **Worker 2 (CDP 9242):** Processes items in Sequence 300 – 599.
3. Both workers run in full end-to-end production mode:
   - ✅ Sets Monday row to `Working on it` before login.
   - ✅ Adobe Express automated login & prompt styling (15-color non-repeating palette + 10-font rotation).
   - ✅ Generates live share link (`ADOBE_PUBLISHING_ENABLED = True`).
   - ✅ Submits proof receipt to Google Form (`GOOGLE_FORM_SUBMISSION_ENABLED = True`).
   - ✅ Updates Monday.com status to `Done` (`MONDAY_DONE_UPDATE_FOR_NEW_TASKS = True`) and verifies server persistence via page reload.
   - 🛡️ Permanently protects and skips Pulse `1000000001` (*Protected Student A*).

### Step 4: Multi-Set Auto-Advance, Switching Boards, or Pausing
- **Automatic Multi-Set Polling:** When all rows in the active set are completed, the workers will automatically stay alive and poll the board every **3–5 minutes** for newly added rows during shift hours.
- **Switching Boards:** If you are assigned a new Monday.com board, click **🔄 Switch Board**. This will clear the current board lock and allow you to click onto your newly assigned board without re-entering your Gmail password.
- **Pausing / Stopping Shift:** Click **⏹ Stop / Drain** to safely activate drain mode. In-flight tasks will complete cleanly, and no new tasks will be started.

---

## 15-Hour Shift Schedule & Human Pacing

The engine strictly follows human operator behavior during the **07:01 AM – 10:00 PM IST** shift:

| Event | Time / Frequency | Duration | Behavior |
| :--- | :--- | :--- | :--- |
| **Operating Window** | `07:01 AM – 10:00 PM IST` | 15 Hours | Active production window. Outside this window, workers stay in standby. |
| **Cycle Pacing** | Between every student design | `360s – 600s` (6–10 min) | Non-uniform randomized delay (never repeats the same delay consecutively). |
| **Micro-Breaks** | Every 3 to 5 completed designs | `240s – 540s` (4–9 min) | Simulates short desk breaks. Automatically resumes work when done. |
| **Meal Break 1 (Lunch)** | Between `12:30 PM – 2:30 PM IST` | `1500s – 2700s` (25–45 min) | Triggers once daily during lunch window. |
| **Meal Break 2 (Dinner)** | Between `6:30 PM – 8:30 PM IST` | `1200s – 2100s` (20–35 min) | Triggers once daily during dinner window. |

---

## Packaging Binaries with `build_installer.py`

To compile standalone binaries with zero exposed Python source files:

```bash
# 1. Pre-flight dependency check (instant, no compile wait)
python build_installer.py --dry-check

# 2. Compile standalone native package for current OS
python build_installer.py --build-local
```

- **On macOS:** Produces `dist_mac/LukeZiggerStudio.app` and `dist_mac/LukeZiggerStudio-macOS.zip`.
- **On Windows:** Produces `dist_win/LukeZiggerStudio.exe` (standalone onefile executable).

---

## Summary of Safety & Portability Guarantees

1. **Zero Hardcoded Paths:** All directories resolve relative to the application folder.
2. **Zero Monday.com API Dependencies:** All interactions occur directly through the operator's authenticated browser session via Playwright CDP.
3. **Disjoint Port Allocation:**
   - Monday Session: Port `9240` (`profiles/monday_session/`)
   - Worker 1: Port `9241` (`profiles/worker_1/`)
   - Worker 2: Port `9242` (`profiles/worker_2/`)
4. **Permanent Skip:** Pulse `1000000001` (*Protected Student A*) is permanently marked `DONE` and bypassed across all scanning, leasing, and status update mechanisms.
5. **Drain Protection:** The system starts in paused drain state (`coordinator.drain = 1`). Production execution is activated only when the operator clicks **▶ Start 2-Worker Shift**.
