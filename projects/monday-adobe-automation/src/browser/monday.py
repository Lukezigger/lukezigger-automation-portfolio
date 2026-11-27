"""monday.com board automation for robust task discovery and status updates."""

import time
import re
import logging
from typing import Dict, List, Optional, Any, Callable
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

logger = logging.getLogger(__name__)

# Matches standard email addresses
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")


class BoardState:
    """Board operational states."""
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    ACCESS_DENIED = "ACCESS_DENIED"
    STILL_LOADING = "STILL_LOADING"
    BOARD_READY = "BOARD_READY"
    SELECTORS_FAILED = "SELECTORS_FAILED"
    NO_ELIGIBLE_TASKS = "NO_ELIGIBLE_TASKS"


class MondayBoardClient:
    """Interacts with monday.com board UI to discover tasks and update completion status."""

    def __init__(self, page: Page, board_url: str):
        self.page = page
        self.board_url = board_url

    def navigate_to_board(self, timeout_ms: int = 60000) -> bool:
        """Navigate to monday.com board and wait for network/DOM load."""
        logger.info(f"Navigating to monday.com board: {self.board_url}")
        self.page.goto(self.board_url, wait_until="domcontentloaded", timeout=timeout_ms)
        self._wait_for_board_load()
        state = self.check_board_state()
        logger.info(f"monday.com board state after navigation: {state}")
        return state in (BoardState.BOARD_READY, BoardState.NO_ELIGIBLE_TASKS)

    def _wait_for_board_load(self, timeout_sec: int = 60) -> None:
        """
        Wait for monday.com board loading skeletons, spinners, and table data to hydrate.
        Modern monday.com renders table-skeleton for 20-30s before mounting real item rows.
        """
        t0 = time.time()
        # If rows are already attached and loaded, return immediately
        if self._query_row_elements():
            logger.debug("Rows already attached to DOM.")
            return

        # 1. Wait for loading skeletons to detach (if present)
        skeleton_selector = "[data-testid='table-skeleton'], .boardSkeleton--FGBxl, .loading-pulse"
        try:
            skeleton = self.page.query_selector(skeleton_selector)
            if skeleton and skeleton.is_visible():
                self.page.wait_for_selector(skeleton_selector, state="detached", timeout=45000)
        except Exception:
            pass

        # 2. Wait for actual board item rows to mount
        try:
            self.page.wait_for_selector(
                "[data-testid^='item-'], .pulse-component-wrapper, .pulse-component",
                state="attached",
                timeout=30000
            )
        except Exception:
            try:
                self.page.wait_for_selector("text='SET 247'", timeout=15000)
            except Exception:
                pass

        # Small pause for DOM stabilization
        time.sleep(1)
        elapsed = time.time() - t0
        logger.debug(f"Board load wait completed in {elapsed:.1f}s.")

    def check_board_state(self) -> str:
        """
        Distinguishes explicitly between:
        1. LOGIN_REQUIRED
        2. ACCESS_DENIED
        3. STILL_LOADING
        4. BOARD_READY
        5. SELECTORS_FAILED
        Never silently treats selector failures as an empty board.
        """
        # 1. Login required check
        login_indicators = [
            "input[type='email']",
            "input[name='email']",
            "button:has-text('Log in')",
            "button:has-text('Sign in')",
            ".login-wrapper",
            "#login-component"
        ]
        for sel in login_indicators:
            try:
                elem = self.page.query_selector(sel)
                if elem and elem.is_visible():
                    return BoardState.LOGIN_REQUIRED
            except Exception:
                pass

        current_url = self.page.url.lower()
        if "login" in current_url or "auth" in current_url:
            return BoardState.LOGIN_REQUIRED

        # 2. Access denied check
        try:
            body_text = self.page.inner_text("body").lower()
            access_denied_phrases = [
                "don't have access to this board",
                "you don't have permission",
                "request access to this board",
                "access denied",
                "board not found"
            ]
            for phrase in access_denied_phrases:
                if phrase in body_text:
                    return BoardState.ACCESS_DENIED
        except Exception:
            pass

        # 3. Loading / Skeleton check
        loading_indicators = [
            "[data-testid='table-skeleton']",
            ".boardSkeleton--FGBxl"
        ]
        for sel in loading_indicators:
            try:
                elem = self.page.query_selector(sel)
                if elem and elem.is_visible():
                    return BoardState.STILL_LOADING
            except Exception:
                pass

        # 4. Check if rows can be selected
        rows = self._query_row_elements()
        if rows:
            return BoardState.BOARD_READY

        # 5. Check if board clearly contains group/rows in DOM text but selectors missed them
        try:
            body_text = self.page.inner_text("body")
            if ("SET 247" in body_text or "Set 247" in body_text or "Student –" in body_text):
                return BoardState.SELECTORS_FAILED
        except Exception:
            pass

        # If board container is present but truly has no rows
        board_container = self.page.query_selector("[data-testid='board-component'], [data-testid='table-virtual-scroll'], .board-wrapper")
        if board_container:
            return BoardState.BOARD_READY

        return BoardState.STILL_LOADING

    def is_logged_in(self) -> bool:
        """Check if user is authenticated or if a login/SSO screen is present."""
        state = self.check_board_state()
        return state not in (BoardState.LOGIN_REQUIRED, BoardState.ACCESS_DENIED)

    def wait_for_user_login(self, check_interval_sec: int = 3, timeout_sec: int = 300) -> bool:
        """Wait for the user to complete login in the visible browser if required."""
        logger.warning("Employee login required on monday.com. Please log in in the opened browser window...")
        start_time = time.time()
        while time.time() - start_time < timeout_sec:
            state = self.check_board_state()
            if state in (BoardState.BOARD_READY, BoardState.NO_ELIGIBLE_TASKS):
                logger.info("monday.com login successful and board loaded.")
                return True
            time.sleep(check_interval_sec)
        return False

    def _query_row_elements(self) -> List[Any]:
        """
        Query candidate row elements across modern and legacy monday.com DOM structures.
        Excludes menu buttons, column headers, and group headers.
        """
        # Modern monday.com: [data-testid^='item-'] where testid is item-<id>
        modern_items = self.page.query_selector_all("[data-testid^='item-']")
        filtered_modern = []
        for el in modern_items:
            testid = el.get_attribute("data-testid") or ""
            # Exclude item-menu-button, item-collapse-button, etc.
            if testid.startswith("item-") and any(c.isdigit() for c in testid):
                filtered_modern.append(el)

        if filtered_modern:
            return filtered_modern

        # Fallback 1: .pulse-component-wrapper
        pulse_wrappers = self.page.query_selector_all(".pulse-component-wrapper")
        if pulse_wrappers:
            return pulse_wrappers

        # Fallback 2: Legacy [role='row'].pulse-component or [role='row'] without columnheaders
        legacy_rows = self.page.query_selector_all("[role='row'], .pulse-component")
        filtered_legacy = []
        for r in legacy_rows:
            if r.query_selector("[role='columnheader']"):
                continue
            filtered_legacy.append(r)

        return filtered_legacy

    def _scroll_board_down(self, step_px: int = 180) -> bool:
        """Scroll the nearest vertical scroll container by an overlapping step; returns True if moved."""
        try:
            moved = self.page.evaluate(
                """(stepPx) => {
                    const row = document.querySelector("[data-testid^='item-'], .pulse-component-wrapper, .pulse-component");
                    if (row) {
                        for (let el = row.parentElement; el; el = el.parentElement) {
                            const st = getComputedStyle(el);
                            if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 2) {
                                const before = el.scrollTop;
                                const safeStep = el.clientHeight > 0 ? Math.min(stepPx, Math.max(120, Math.floor(el.clientHeight * 0.45))) : stepPx;
                                el.scrollTop = Math.min(el.scrollHeight, before + safeStep);
                                return el.scrollTop > before;
                            }
                        }
                    }
                    const beforeWin = window.scrollY;
                    if (document.documentElement.scrollHeight > window.innerHeight + 2) {
                        const safeWinStep = Math.min(stepPx, Math.max(120, Math.floor(window.innerHeight * 0.45)));
                        window.scrollBy(0, safeWinStep);
                        return window.scrollY > beforeWin;
                    }
                    return false;
                }""",
                step_px,
            )
            return bool(moved)
        except Exception:
            return False

    def discover_pending_tasks(self, target_group: Optional[str] = "SET 247", max_tasks: int = 50) -> List[Dict[str, Any]]:
        """
        Scan monday.com board for pending rows with strict same-row credentials pairing:
        1. Distinguishes board state (LOGIN_REQUIRED, ACCESS_DENIED, STILL_LOADING, SELECTORS_FAILED, NO_ELIGIBLE_TASKS).
        2. Reads email AND password strictly from the SAME row element.
        3. Extracts complete un-truncated email and password even if visually truncated.
        4. Never logs, prints, or exposes passwords.
        5. Discards row if either email or password is missing (never mixes rows).
        6. Accurately determines URL Status (ignores completed tasks).
        7. Scrolls virtualized board containers safely when more rows are requested than mounted initially.
        """
        self._wait_for_board_load()
        state = self.check_board_state()

        if state == BoardState.LOGIN_REQUIRED:
            logger.warning("monday.com requires employee login.")
            return []
        elif state == BoardState.ACCESS_DENIED:
            raise RuntimeError("monday.com board access denied: You do not have permission to view this board.")
        elif state == BoardState.SELECTORS_FAILED:
            raise RuntimeError(
                "Board contains task rows on page, but DOM selectors failed to match item elements. "
                "Inspect board structure."
            )

        rows = self._query_row_elements()
        if not rows:
            # Re-check state before declaring empty
            state = self.check_board_state()
            if state == BoardState.SELECTORS_FAILED:
                raise RuntimeError("Board contains task rows, but selectors failed to detect any rows.")
            logger.info("No rows present on monday.com board.")
            return []

        tasks: List[Dict[str, Any]] = []
        seen_pulse_ids: set[str] = set()
        total_seen_rows = 0
        consecutive_empty_scrolls = 0
        max_scroll_steps = max(40, max_tasks * 3)

        for scroll_step in range(max_scroll_steps):
            if scroll_step > 0:
                rows = self._query_row_elements()

            new_ids_in_pass = 0
            for row in rows:
                if len(tasks) >= max_tasks:
                    break

                task_data = self._extract_task_from_row(row)
                if not task_data:
                    continue

                pulse_id = str(task_data.get("monday_task_id", ""))
                if pulse_id in seen_pulse_ids:
                    continue
                seen_pulse_ids.add(pulse_id)
                new_ids_in_pass += 1
                total_seen_rows += 1

                # Check if group filter applies
                if target_group:
                    # Exact normalized match only. Missing/ambiguous group must fail closed.
                    group_clean = " ".join((task_data.get("spoc_group") or "").casefold().split())
                    target_clean = " ".join(target_group.casefold().split())
                    if not group_clean or group_clean != target_clean:
                        continue

                # Check completion status
                url_status = task_data.get("url_status", "").lower()
                if "done" in url_status or "complete" in url_status or "http://" in url_status or "https://" in url_status:
                    # Task already completed
                    continue

                # Strict validation: Both email and password MUST come from the SAME row
                email = task_data.get("adobe_email", "")
                password = task_data.get("adobe_password", "")
                task_name = task_data.get("task_name", "Unknown")

                if email and not password:
                    logger.warning(
                        f"Row '{task_name}' ({pulse_id}) has email but missing password. "
                        "Skipping row to prevent mismatched credentials."
                    )
                    continue

                if not email and password:
                    logger.warning(
                        f"Row '{task_name}' ({pulse_id}) has password but missing email. "
                        "Skipping row to prevent mismatched credentials."
                    )
                    continue

                if email and password:
                    tasks.append(task_data)

            if len(tasks) >= max_tasks:
                break
            if scroll_step > 0 and new_ids_in_pass == 0:
                consecutive_empty_scrolls += 1
                if consecutive_empty_scrolls >= 3:
                    break
            else:
                consecutive_empty_scrolls = 0
            if not self._scroll_board_down():
                break
            time.sleep(0.6)

        if not tasks and total_seen_rows:
            logger.info(f"Inspected {total_seen_rows} rows on board, but 0 eligible pending tasks found (all completed or invalid).")
        else:
            logger.info(f"Discovered {len(tasks)} valid pending task(s) on monday.com board.")

        return tasks

    def _extract_task_from_row(self, row: Any) -> Optional[Dict[str, Any]]:
        """
        Extract clean task data from a single row container.
        Safely extracts credentials without exposing passwords.
        """
        try:
            # 1. Pulse ID
            testid = row.get_attribute("data-testid") or ""
            row_id = row.get_attribute("id") or ""
            pulse_id = row.get_attribute("data-pulse-id") or ""

            if not pulse_id:
                if testid.startswith("item-"):
                    digits = re.findall(r"\d+", testid)
                    if digits:
                        pulse_id = digits[0]
                elif row_id:
                    digits = re.findall(r"\d{6,}", row_id)
                    if digits:
                        pulse_id = digits[0]

            # 2. Task Name / Item Name
            name_cell = row.query_selector(".col-identifier-name, [id^='name-cell-'], .pulse-name-value, [data-col-type='name']")
            task_name = ""
            if name_cell:
                task_name = name_cell.inner_text().strip()
                task_name = re.sub(r",?\s*editable text\s*$", "", task_name, flags=re.IGNORECASE).strip()

            # Never invent an unstable hash-based identity for durable checkpoints.
            if not pulse_id or not pulse_id.isdecimal():
                logger.warning("Skipping row without a stable numeric monday pulse ID")
                return None

            # 3. Email Extraction
            email_cell = row.query_selector(".col-identifier-email, [data-col-id='email'], [data-col-type='email']")
            row_email = ""
            if email_cell:
                # Check innerText and aria-label
                text_content = email_cell.inner_text() or ""
                aria_content = email_cell.get_attribute("aria-label") or ""
                combined_email_text = f"{text_content} {aria_content}"
                matches = EMAIL_REGEX.findall(combined_email_text)
                if matches:
                    row_email = matches[0]

            # Do not infer credentials from arbitrary row text; another email
            # in a school name, note, or link may belong to a different account.

            # 4. Password Extraction
            pass_cell = row.query_selector(".col-identifier-password, [data-col-id='pass'], [data-col-type='password']")
            row_password = ""
            if pass_cell:
                # Check if input element exists
                inp = pass_cell.query_selector("input")
                if inp:
                    row_password = inp.input_value() or inp.get_attribute("value") or ""
                else:
                    raw_pass_text = pass_cell.inner_text() or pass_cell.get_attribute("aria-label") or ""
                    clean_pass = raw_pass_text.strip()
                    # Remove "Password" prefix
                    if clean_pass.startswith("Password"):
                        clean_pass = clean_pass[len("Password"):].strip()
                    # Remove task name prefix if present
                    if task_name and clean_pass.startswith(task_name):
                        clean_pass = clean_pass[len(task_name):].strip()
                    # Remove ", editable text" or "editable text" suffix
                    clean_pass = re.sub(r",?\s*editable text\s*$", "", clean_pass, flags=re.IGNORECASE).strip()
                    row_password = clean_pass

            # Fallback for password inputs inside row
            if not row_password:
                for inp in row.query_selector_all("input"):
                    inp_type = (inp.get_attribute("type") or "").lower()
                    inp_name = (inp.get_attribute("name") or "").lower()
                    if inp_type == "password" or "pass" in inp_name:
                        row_password = inp.input_value() or inp.get_attribute("value") or ""
                        break

            # 5. School Name
            school_cell = row.query_selector(".col-identifier-school_name, [data-col-id='school'], [data-col-type='text']")
            school_name = ""
            if school_cell:
                raw_school = school_cell.inner_text().strip()
                # Clean prefix and suffix
                clean_school = re.sub(r"^School Name\s*", "", raw_school, flags=re.IGNORECASE).strip()
                if task_name and clean_school.startswith(task_name):
                    clean_school = clean_school[len(task_name):].strip()
                clean_school = re.sub(r",?\s*editable text\s*$", "", clean_school, flags=re.IGNORECASE).strip()
                school_name = clean_school

            # 6. URL Status
            url_status_cell = row.query_selector(".col-identifier-url_status, .status-cell, [data-col-type='status'], .color-column-cell")
            url_status = ""
            if url_status_cell:
                raw_status = url_status_cell.inner_text().strip()
                clean_status = re.sub(r"^URL Status\s*", "", raw_status, flags=re.IGNORECASE).strip()
                if task_name and clean_status.startswith(task_name):
                    clean_status = clean_status[len(task_name):].strip()
                clean_status = re.sub(r",?\s*editable text\s*$", "", clean_status, flags=re.IGNORECASE).strip()
                url_status = clean_status

            # 7. Set / Group
            set_cell = row.query_selector(".col-identifier-set_name, .group-cell, [data-col-id='group']")
            spoc_group = ""
            if set_cell:
                raw_set = set_cell.inner_text().strip()
                # R11: strip the "Set" column LABEL ("Set Student ... Set 247", "Set SET 247")
                # but never the value's own word ("Set 247" / "SET 247" stay intact).
                clean_set = re.sub(r"^set\b(?!\s*:?\s*\d)\s*:?\s*", "", raw_set, flags=re.IGNORECASE).strip()
                if task_name and clean_set.startswith(task_name):
                    clean_set = clean_set[len(task_name):].strip()
                clean_set = re.sub(r",?\s*editable text\s*$", "", clean_set, flags=re.IGNORECASE).strip()
                spoc_group = clean_set
            if not spoc_group:
                # R11/Live: read the enclosing group heading cleanly without concatenating child column headers.
                spoc_group = (row.evaluate(
                    """r => {
                        for (let a = r.parentElement; a; a = a.parentElement) {
                            const h = a.querySelector(':scope > [data-testid*="group-header" i], :scope > [class*="group-header" i], :scope > [class*="group-name" i], :scope > [role="heading"]');
                            if (h) {
                                const titleEl = h.querySelector('[data-testid*="group-title" i], [data-testid*="group-name" i], [role="heading"], input');
                                if (titleEl) {
                                    const v = (titleEl.value !== undefined ? titleEl.value : titleEl.innerText || '').trim();
                                    const first = v.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean)[0];
                                    if (first) return first;
                                }
                                const lines = (h.innerText || '').split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
                                if (lines.length) return lines[0];
                            }
                        }
                        return '';
                    }""") or "").strip()

            return {
                "monday_task_id": pulse_id,
                "task_name": task_name or "Untitled Task",
                "school_name": school_name,
                "spoc_group": spoc_group,
                "url_status": url_status,
                "adobe_email": row_email,
                "adobe_password": row_password  # Stored in memory only, never logged or printed
            }
        except Exception as err:
            logger.debug(f"Error parsing row: {err}")
            return None

    def update_task_done(
        self,
        task_id: str,
        shareable_link: str,
        require_approval: bool = True,
        approval_callback: Optional[Callable[[str, str], bool]] = None
    ) -> bool:
        """
        Update the monday.com board row with the generated shareable link and mark status Done.
        During pilot/initial testing, requires user approval before modifying live records.
        """
        from src.workflow.production_restrictions import (
            MONDAY_DONE_UPDATE_FOR_NEW_TASKS,
            assert_monday_done_update_allowed
        )
        if not MONDAY_DONE_UPDATE_FOR_NEW_TASKS:
            assert_monday_done_update_allowed()
        # Fail-closed link validation: verify shareable_link matches verified Adobe published URL format
        if not shareable_link or not re.match(r"^https://express\.adobe\.com/publishedV2/urn:aaid:sc:AP:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", shareable_link):
            logger.error(f"Unverified or invalid shareable link: '{shareable_link}'. Aborting monday.com update.")
            return False

        if require_approval:
            logger.info(f"Pilot Mode: Requesting approval to update monday.com row {task_id} with link: {shareable_link}")
            if approval_callback:
                approved = approval_callback(task_id, shareable_link)
                if not approved:
                    logger.warning("monday.com update cancelled by user approval check.")
                    return False
            else:
                logger.error("Approval required but no callback provided. Denying update.")
                return False

        # Authoritatively update URL Status to Done with exact row readback
        try:
            pulse_id = str(task_id)
            # 1. Verify row element exists
            row_id_check = self.page.evaluate(f"""(pulseId) => {{
                const row = document.querySelector(`[id*="${{pulseId}}"], [data-pulse-id="${{pulseId}}"]`);
                if (!row) return null;
                return {{ id: row.id, hasPulseId: row.id.includes(pulseId) }};
            }}""", pulse_id)

            if not row_id_check or not row_id_check.get("hasPulseId"):
                logger.error(f"Row {pulse_id} not found on board")
                return False

            # 2. Scroll to bring url_status column into view
            self.page.evaluate("""() => {
                document.querySelectorAll('*').forEach(el => {
                    if (el.scrollWidth > el.clientWidth && el.clientWidth > 0) el.scrollLeft = 400;
                });
            }""")
            time.sleep(0.6)

            # 3. Mount status cell button
            status_col = self.page.locator(f"[id*='{pulse_id}'] [class*='col-identifier-url_status']").first
            if status_col.count() == 0:
                logger.error(f"Status cell for pulse {pulse_id} not found")
                return False
            status_col.click()
            time.sleep(0.5)

            # 4. Click inner status button to open status picker
            inner_btn = self.page.locator(f"#row-pulse-currentBoard-<BOARD_ID>-{pulse_id}-notplaceholder-focus-url_status-").first
            if inner_btn.count() == 0:
                logger.error(f"Inner status button for pulse {pulse_id} not mounted")
                return False
            inner_btn.click()
            time.sleep(1.0)

            # 5. Click Done option in status picker
            done_opt = self.page.locator("li.new-status-picker-color-option-viewing-v2:has-text('Done')").first
            if done_opt.count() == 0 or not done_opt.is_visible():
                inner_btn.focus()
                inner_btn.press("Enter")
                time.sleep(0.8)
                done_opt = self.page.locator("li.new-status-picker-color-option-viewing-v2:has-text('Done')").first

            if done_opt.count() == 0:
                logger.error("Done option not found in status picker")
                self.page.keyboard.press("Escape")
                return False
            done_opt.click()
            time.sleep(3.0)

            # 6. Reload board to verify persistence on server
            logger.info(f"Reloading board to verify persistence of row {pulse_id} Done status...")
            self.page.reload(wait_until="domcontentloaded", timeout=45000)
            time.sleep(4.0)

            # Close pulse slide panel if opened by direct navigation
            self.page.evaluate("""() => {
                const closeBtn = document.querySelector('[aria-label*="Close" i], [data-testid*="close" i], .close-button');
                if (closeBtn) closeBtn.click();
            }""")
            time.sleep(1.0)

            # Scroll horizontally to bring url_status column into view
            self.page.evaluate("""() => {
                document.querySelectorAll('*').forEach(el => {
                    if (el.scrollWidth > el.clientWidth && el.clientWidth > 0) el.scrollLeft = 400;
                });
            }""")
            time.sleep(1.0)

            # 7. Read back status from cell post-reload
            readback = self.page.evaluate(f"""(pulseId) => {{
                const row = document.querySelector(`[id*="${{pulseId}}"]`);
                if (!row) return {{ success: false, reason: 'row_not_in_dom_post_reload' }};
                row.scrollIntoView({{ block: 'center', inline: 'nearest' }});
                const cell = row.querySelector('[class*="col-identifier-url_status"]');
                if (!cell) return {{ success: false, reason: 'status_cell_missing' }};
                const text = cell.innerText.replace(/\\n/g, ' ').trim();
                const aria = cell.getAttribute('aria-label') || cell.querySelector('*[aria-label]')?.getAttribute('aria-label') || '';
                return {{
                    success: text.toLowerCase().includes('done') || aria.toLowerCase().includes('done'),
                    text: text,
                    aria: aria
                }};
            }}""", pulse_id)

            if not readback.get("success"):
                logger.error(f"Post-reload status readback mismatch for row {pulse_id}: {readback}")
                return False

            logger.info(f"Row {pulse_id} post-reload verified Done on monday.com (readback: {readback})")
            return True

        except Exception as err:
            logger.exception(f"Failed to update monday.com row {task_id}: {err}")
            return False
