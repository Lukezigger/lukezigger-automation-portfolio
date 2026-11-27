# Monday.com × Adobe Express — Dual-Worker Automation

A desktop automation system built for a client operations team. It reads work items from a monday.com board, produces a design in Adobe Express for each item from a prompt workbook, publishes a share link, records the result in a Google Form, and marks the monday.com row `Done`. It only marks a row `Done` after checking that the update actually saved.

Two browser workers run at the same time on one machine. They share a single SQLite task coordinator, so no item is processed twice and no external write is repeated.

> **Sanitized showcase copy.** Credentials, proxy lists, databases, browser profiles, logs, run evidence, client workbooks and build artifacts are not in this folder. Board IDs, form IDs, document IDs, item IDs, people's names and test passwords have been swapped for placeholders (`<BOARD_ID>`, `<GOOGLE_FORM_ID>`, `<TEST_PASSWORD>`, `1000000001…`). This copy is not wired to any live account.

---

## Architecture

```
                 ┌──────────────────────────────────────┐
                 │  LukeZiggerStudio (Tkinter dashboard)│
                 │  app_launcher.py · src/gui/          │
                 └───────────────┬──────────────────────┘
                                 │ locks board, maps columns, starts shift
          ┌──────────────────────┼───────────────────────┐
          ▼                      ▼                       ▼
 ┌─────────────────┐   ┌──────────────────┐   ┌──────────────────┐
 │ Monday session  │   │   Worker 1       │   │   Worker 2       │
 │ Chrome CDP 9240 │   │ Chrome CDP 9241  │   │ Chrome CDP 9242  │
 │ board read/write│   │ Adobe Express    │   │ Adobe Express    │
 └────────┬────────┘   └────────┬─────────┘   └────────┬─────────┘
          │                     │                      │
          │        ┌────────────▼──────────────────────▼───┐
          └───────►│  Task Coordinator V2 (SQLite)         │
                   │  BEGIN IMMEDIATE claims · fencing     │
                   │  tokens · leases/heartbeats ·         │
                   │  checkpoints · quarantine             │
                   └───────────────────────────────────────┘
                   CrossProcessLock ── shared clipboard / UI mutex
```

### Pipeline for one item

1. **Claim.** A worker claims an item in one SQLite `BEGIN IMMEDIATE` transaction and gets a UUID **fencing token**. Any later write that doesn't carry a valid token is refused.
2. **Mark in progress.** The monday.com row is set to `Working on it`.
3. **Design.** The worker opens the Adobe Express template and applies the prompt from the Excel workbook. A rotation engine picks the palette, font and icon so that consecutive designs differ.
4. **Visual QA.** The worker takes screenshots before and after publishing and runs OpenCV checks. These are mandatory steps: the item can't move on without them.
5. **Publish.** Adobe Express generates the share link, and the worker validates its URN format.
6. **Record.** The worker submits the Google Form receipt once. An idempotency check prevents a second submission for the same item.
7. **Done + readback.** The worker sets the monday.com status to `Done`, reloads, and reads the status back from both the **live DOM cell and the page's Redux store** (`window.globalStore.getState()`). The item counts as complete only when both sources agree.

Every step writes a checkpoint. If a worker crashes **before** any external write, its lease expires and the item can be reclaimed safely. If it crashes **after** an external write has started, the item is never returned to `PENDING`. It goes to `MANUAL_RECONCILIATION_REQUIRED` so a person can check it.

## Key engineering pieces

| Concern | Implementation |
|---|---|
| **CDP isolation** | Each role gets its own Chrome instance, profile and remote-debugging port (9240 monday session, 9241/9242 workers), driven through Playwright `connect_over_cdp`. Ports and profiles never overlap, so one worker can't attach to another's browser. See `src/browser/manager.py`, `config/app_config.json`. |
| **Cross-process clipboard lock** | `src/utils/proc_lock.py` is a mutex built on atomic `mkdir`. It behaves the same on macOS and Windows and recovers stale locks by timestamp. It serializes the clipboard and other shared OS resources across worker processes. |
| **Task coordination** | `src/workflow/task_coordinator_v2.py`: SQLite with immediate transactions, fencing tokens, 15-second heartbeats and leases, ordered checkpoints, and checks that block duplicate claims. |
| **Done readback** | `src/browser/monday_board_controller.py` compares the DOM status cell with the Redux store after a reload, and retries if they disagree. |
| **Reconciliation** | `scripts/reconcile_*.py` and `continuous_reconciliation_daemon.py` compare the coordinator DB, the board and the form receipts, and flag drift. |
| **Scheduling** | `src/workflow/pacing_scheduler.py` enforces a configurable operating window, cycle pacing, a scheduled start (launchd plist on macOS), and a graceful drain at the end of the day. |
| **Cross-platform** | `src/platform/{macos,windows,linux}.py` handle Chrome paths, app-data folders and process handling for each OS. |

## Packaging (macOS & Windows)

- `app_launcher.py` is the entry point for the operator dashboard. The operator locks a board, sees the mapped columns, and starts or pauses the two-worker shift.
- `LukeZiggerStudio.spec` is the PyInstaller spec for the macOS `.app` bundle.
- `build_installer.py` builds native binaries with Nuitka/PyInstaller (`--dry-check` checks dependencies and entry points; `--build-local` builds for the current OS). It produces `LukeZiggerStudio.app` on macOS and `LukeZiggerStudio.exe` on Windows.
- `OPERATOR_SETUP_GUIDE.md` is the handover guide for operator workstations.

Build outputs (`dist_mac/`, `dist_win_source/`, `build/`, zips) are not committed.

## Tests

`tests/` covers adversarial coordination: parallel claims, lost leases, a crash while publishing, worker impersonation, the strict no-duplicate rule, Excel prompt rotation, production restrictions, proxy-leak protection, scheduler lifecycle and the end-of-day drain.

```bash
pip install -r requirements.txt
python -m playwright install chromium
python -m pytest tests -q
```

**Test run in this repository** ([log](test-results/2026-11-27-linux-pytest.txt)): this sanitized copy was run on 27 Nov 2026 on Linux (Python 3.13, pytest 9.1) with no client data. **All public/unit tests pass: 81 passed, 0 failed, 15 skipped.**

- **The 15 skips need private client assets** that are not published: the prompt workbook, the student inventory CSV, the production database, the launchd plist, the frozen V1 install and its backup, and macOS `plutil`. Each skip is labelled `PRIVATE CLIENT ASSET ABSENT` in the log. On the operator machine these assets exist and the tests run; set `LZ_ISOLATED_ROOT` to point the suite at a real install.
- **Five tests were updated** because they still checked pilot-era settings. They now match the current CDP layout (Monday session 9240, Worker 1 9241, Worker 2 9242), the 06:01–22:00 IST shift window and production-mode delivery flags. The pilot-mode safety checks are kept as patched variants: with the pilot flags restored, the delivery guards still fail closed and a task stops at `AWAITING_DELIVERY_AUTHORIZATION`.

None of this is a live run against monday.com, Adobe Express or Google Forms. Production run evidence belongs to the client and is not published.

## Layout

```
src/
  browser/     adobe.py, monday_*.py, google_forms.py, manager.py (CDP)
  workflow/    task_coordinator_v2.py, worker_engine_v2.py, pacing_scheduler.py,
               prompt_rotation_engine.py, ui_contract.py, ui_map.json
  utils/       proc_lock.py (cross-process lock), paths.py
  platform/    macOS / Windows / Linux adapters
  gui/         Tkinter dashboard
scripts/       launchers, reconciliation, read-only board inspection tools
tests/         coordination & safety test suite
config/        app_config.json (placeholder values)
```

**Stack:** Python · Playwright over Chrome DevTools Protocol · SQLite · OpenCV · pandas/openpyxl · Tkinter · PyInstaller/Nuitka
