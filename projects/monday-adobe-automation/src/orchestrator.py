"""Task execution pipeline and orchestrator for LukeZigger Adobe Automation Agent."""

import time
import logging
import re
import threading
from typing import Optional, Callable, Dict, Any

from src.config import AppConfig
from src.db import DatabaseManager
from src.workbook import PromptWorkbook
from src.browser.manager import BrowserSessionManager
from src.browser.monday import MondayBoardClient
from src.browser.adobe import AdobeExpressClient, extract_adobe_document_id
from src.browser.google_forms import GoogleFormClient

logger = logging.getLogger(__name__)


class AutomationOrchestrator:
    """Controls the end-to-end workflow execution, thread safety, and lifecycle events."""

    def __init__(self, config: Optional[AppConfig] = None):
        self.config = config or AppConfig.load()
        self.db = DatabaseManager(self.config.database_path)
        self.browser_manager = BrowserSessionManager(
            chrome_path=self.config.chrome_path,
            user_data_dir=self.config.browser_user_data_dir,
            headless=self.config.browser_headless,
            action_timeout_ms=self.config.action_timeout_ms
        )

        # Threading and control states
        self._running = False
        self._paused = False
        self._stop_requested = False
        self._pause_cond = threading.Condition()
        self._worker_thread: Optional[threading.Thread] = None

        # Callbacks for UI updates
        self.on_status_update: Optional[Callable[[str, str], None]] = None
        self.on_metrics_update: Optional[Callable[[Dict[str, Any]], None]] = None
        self.on_task_event: Optional[Callable[[str, str, Optional[str]], None]] = None
        self.approval_callback: Optional[Callable[[str, str], bool]] = None

    def _notify_status(self, task_id: str, message: str) -> None:
        """Helper to send status message to UI/logger."""
        logger.info(f"[{task_id}] {message}")
        if self.on_status_update:
            self.on_status_update(task_id, message)

    def _notify_metrics(self) -> None:
        """Helper to update UI metrics."""
        if self.on_metrics_update:
            metrics = self.db.get_daily_metrics()
            self.on_metrics_update(metrics)

    def sync_workbook_prompts(self) -> int:
        """Parse Excel workbook and insert any missing prompts into SQLite."""
        self._notify_status("INIT", "Reading prompt workbook...")
        try:
            parser = PromptWorkbook(self.config.workbook_path)
            prompts = parser.load_prompts()
            inserted = self.db.insert_prompts(prompts)
            counts = self.db.get_prompt_counts()
            logger.info(f"Prompts synced: {inserted} new inserted. Total: {counts['TOTAL']} ({counts['AVAILABLE']} available).")
            return inserted
        except Exception as err:
            logger.error(f"Failed to read prompt workbook: {err}")
            raise

    def start_pipeline(self, single_task_only: bool = False, login_only: bool = False) -> None:
        """Start automation execution loop in a dedicated background thread."""
        if not login_only:
            raise RuntimeError("R4_RELEASE_INTERLOCK: editing/submission pipeline disabled")
        if self._running:
            logger.warning("Pipeline is already running.")
            return

        self._running = True
        self._paused = False
        self._stop_requested = False

        self._worker_thread = threading.Thread(
            target=self._run_loop,
            args=(single_task_only, login_only),
            daemon=True
        )
        self._worker_thread.start()

    def pause(self) -> None:
        """Pause the automation execution loop."""
        with self._pause_cond:
            self._paused = True
            self._notify_status("SYSTEM", "Pipeline execution PAUSED.")

    def resume(self) -> None:
        """Resume paused automation loop."""
        with self._pause_cond:
            self._paused = False
            self._pause_cond.notify_all()
            self._notify_status("SYSTEM", "Pipeline execution RESUMED.")

    def stop(self) -> None:
        """Signal pipeline to stop and close browsers."""
        self._stop_requested = True
        with self._pause_cond:
            self._paused = False
            self._pause_cond.notify_all()
        self._notify_status("SYSTEM", "Pipeline STOP requested.")

    def _check_pause_and_stop(self) -> bool:
        """Check pause condition and return True if stop was requested."""
        with self._pause_cond:
            while self._paused and not self._stop_requested:
                self._pause_cond.wait(timeout=1.0)
        return self._stop_requested

    def _run_loop(self, single_task_only: bool = False, login_only: bool = False) -> None:
        """Main worker loop running in background thread."""
        try:
            self.sync_workbook_prompts()
            self._notify_status("SYSTEM", "Initializing browser sessions...")
            self.browser_manager.start()

            # Initialize monday.com client
            monday_client = MondayBoardClient(
                page=self.browser_manager.monday_page,
                board_url=self.config.monday_board_url
            )

            self._notify_status("SYSTEM", "Connecting to monday.com board...")
            is_logged_in = monday_client.navigate_to_board()
            if not is_logged_in:
                self._notify_status("SYSTEM", "Please sign into monday.com in the browser window.")
                if not monday_client.wait_for_user_login():
                    self._notify_status("SYSTEM", "monday.com login timed out. Aborting run.")
                    return

            self._notify_metrics()

            # Check if running in LOGIN-ONLY PILOT MODE
            is_login_only = login_only or self.config.login_only_mode
            if is_login_only:
                self._notify_status("DISCOVERY", "Discovering 1 pending task for LOGIN-ONLY PILOT...")
                pending_tasks = monday_client.discover_pending_tasks(max_tasks=5)
                if not pending_tasks:
                    self._notify_status("SYSTEM", "No pending tasks found on monday.com for login test.")
                    return

                task_info = pending_tasks[0]
                self._execute_login_only_pilot(task_info, monday_client)
                self._stop_requested = True
                return

            # Discovery and processing
            while not self._stop_requested:
                if self._check_pause_and_stop():
                    break

                # Check daily target
                metrics = self.db.get_daily_metrics()
                if metrics["completed_count"] >= self.config.daily_target:
                    self._notify_status("SYSTEM", f"Daily target of {self.config.daily_target} tasks achieved!")
                    break

                self._notify_status("DISCOVERY", "Discovering pending tasks from monday.com board...")
                pending_tasks = monday_client.discover_pending_tasks(max_tasks=10)

                if not pending_tasks:
                    self._notify_status("SYSTEM", "No pending tasks found on monday.com. Waiting 30s...")
                    time.sleep(15)
                    if single_task_only:
                        break
                    continue

                for task_info in pending_tasks:
                    if self._check_pause_and_stop():
                        break

                    task_id = task_info["monday_task_id"]
                    # Upsert task record in SQLite
                    db_task, is_new = self.db.upsert_discovered_task(task_info)
                    if db_task["status"] == "DONE":
                        continue

                    self._execute_single_task(task_info, monday_client)

                    self._notify_metrics()

                    if single_task_only or self.config.pilot_mode:
                        self._notify_status("SYSTEM", "Pilot task completed. Waiting for approval before next task.")
                        self._stop_requested = True
                        break

                    time.sleep(self.config.rate_limit_delay_seconds)

        except Exception as err:
            logger.exception(f"Unhandled error in pipeline: {err}")
            self._notify_status("ERROR", f"Pipeline error: {err}")
        finally:
            self._running = False
            self.browser_manager.stop()
            self._notify_status("SYSTEM", "Pipeline stopped.")

    def _execute_login_only_pilot(self, task_info: Dict[str, Any], monday_client: MondayBoardClient) -> bool:
        """
        Execute LOGIN-ONLY PILOT MODE:
        1. Reads email and password from the same monday.com row.
        2. Opens a completely fresh isolated Chrome Incognito window.
        3. Navigates to the template URL.
        4. Executes email-first, password-second authentication ("Continue with email").
        5. Verifies genuine authentication.
        6. Stops and notifies 'ADOBE LOGIN VERIFIED'.
        7. Keeps the authenticated Adobe window open until user confirmation is given.
        8. Safely closes the isolated Incognito context afterward.
        9. Does NOT edit design, generate images, publish links, submit forms, or update monday.com.
        10. Does NOT count as completed task or consume assigned prompt.
        """
        task_id = task_info["monday_task_id"]
        adobe_email = task_info["adobe_email"]
        adobe_password = task_info.get("adobe_password", "")

        if not adobe_email or not adobe_password:
            err_msg = "Task rejected: both Adobe email and password must be present in the same monday.com row."
            self._notify_status(task_id, err_msg)
            return False

        self._notify_status(task_id, f"[LOGIN-ONLY PILOT] Starting test for account {adobe_email}...")

        try:
            # Create fresh isolated incognito window
            adobe_context, adobe_page = self.browser_manager.create_isolated_adobe_context(task_id)
            adobe_client = AdobeExpressClient(adobe_page, self.config.adobe_template_url)

            self._notify_status(task_id, "Navigating to Adobe Express template...")
            adobe_client.navigate_to_template()

            def login_challenge_callback(challenge_msg: str):
                self._notify_status(task_id, f"AUTH CHALLENGE: {challenge_msg}")

            self._notify_status(task_id, "Executing email-first, password-second sign-in ('Continue with email')...")
            logged_in = adobe_client.handle_login(
                email=adobe_email,
                password=adobe_password,
                timeout_ms=self.config.action_timeout_ms,
                pause_callback=login_challenge_callback
            )

            if not logged_in:
                raise RuntimeError("Adobe Express authentication failed verification.")

            # Stop and display ADOBE LOGIN VERIFIED
            self._notify_status(task_id, "ADOBE LOGIN VERIFIED")
            logger.info(f"[{task_id}] ADOBE LOGIN VERIFIED: Authentication genuinely confirmed.")

            # Bring window to absolute front on Windows desktop
            self.browser_manager.bring_window_to_front()

            # User-controlled confirmation gate: keep open until user explicitly confirms
            self.wait_for_user_inspection_confirmation(task_id, adobe_email)

            return True

        except Exception as err:
            logger.exception(f"Login-only pilot failed for {task_id}: {err}")
            self._notify_status(task_id, f"Login-Only Pilot Failed: {err}")
            return False
        finally:
            # Safely close the entire isolated Incognito context
            self.browser_manager.close_isolated_adobe_context()
            # Ensure no prompt was consumed or marked used
            self.db.release_prompt_reservation(task_id)
            self._notify_status(task_id, "Adobe Incognito window closed. No task completed or prompt consumed.")

    def wait_for_user_inspection_confirmation(self, task_id: str, email: str) -> None:
        """
        User-controlled confirmation gate:
        Ensures the Chrome window is unminimized, restored, and brought to front.
        Keeps the Adobe Incognito window open until the user explicitly confirms inspection.
        Works in GUI (via approval_callback) and CLI / background script (via native dialog & flag file).
        """
        # Ensure window is in front and visible
        self.browser_manager.bring_window_to_front()

        # If GUI callback is registered, invoke it
        if self.approval_callback:
            try:
                self.approval_callback(task_id, f"ADOBE LOGIN VERIFIED: {email}")
                return
            except Exception as err:
                logger.debug(f"GUI approval callback error: {err}")

        # CLI / script mode: show non-blocking topmost Windows MessageBox and poll for confirm_close.flag
        self._notify_status(task_id, "CONFIRMATION GATE: Adobe window is OPEN for inspection.")
        self._notify_status(task_id, "Window will remain open until confirmed via dialog or confirm_close.flag.")

        from pathlib import Path
        flag_file = Path("confirm_close.flag")
        if flag_file.exists():
            try:
                flag_file.unlink()
            except Exception:
                pass

        import threading
        dialog_confirmed = threading.Event()

        def show_native_dialog():
            try:
                import ctypes
                # MB_OK (0x0) | MB_ICONINFORMATION (0x40) | MB_TOPMOST (0x40000) | MB_SETFOREGROUND (0x10000)
                flags = 0x00000000 | 0x00000040 | 0x00040000 | 0x00010000
                msg = (
                    f"ADOBE LOGIN VERIFIED!\n\n"
                    f"Task ID: {task_id}\n"
                    f"Account: {email}\n\n"
                    f"The authenticated Adobe Incognito window is now OPEN on your Windows desktop.\n\n"
                    f"Please inspect the window. Click OK when you have finished inspecting to close it."
                )
                ctypes.windll.user32.MessageBoxW(0, msg, "Adobe Login Verified - Inspection Gate", flags)
                dialog_confirmed.set()
            except Exception as err:
                logger.debug(f"Native dialog error: {err}")

        dlg_thread = threading.Thread(target=show_native_dialog, daemon=True)
        dlg_thread.start()

        # Keep open indefinitely until user confirms
        while not dialog_confirmed.is_set() and not self._stop_requested:
            if flag_file.exists():
                logger.info("Confirmation flag file detected.")
                break
            time.sleep(0.5)

    def _execute_single_task(self, task_info: Dict[str, Any], monday_client: MondayBoardClient) -> bool:
        """
        Execute one full task through the isolated Adobe workflow, Google Form, and monday.com.
        Guarantees private context closure and prompt assignment safety.
        """
        task_id = task_info["monday_task_id"]
        adobe_email = task_info["adobe_email"]
        adobe_password = task_info.get("adobe_password", "")

        if not adobe_email or not adobe_password:
            err_msg = "Task rejected: both Adobe email and password must be present in the same monday.com row."
            self._notify_status(task_id, err_msg)
            self.db.update_task_status(task_id, "FAILED", error_message=err_msg)
            return False

        # Check existing per-task checkpoint to resume without repeating operations
        checkpoint = self.db.get_task_checkpoint(task_id)
        current_status = checkpoint.get("status", "PENDING")
        if current_status in ("FAILED_UNCERTAIN_FORM", "FAILED_UNCERTAIN_MONDAY"):
            self._notify_status(task_id, "Uncertain external write: manual reconciliation required")
            return False
        # Enforce retry limits even when a caller bypasses the disabled UI entry point.
        # Uncertain external writes are never retried automatically (guarded above).
        retry_count = int(checkpoint.get("retry_count") or 0)
        max_retries = max(0, int(self.config.max_retries))
        if current_status == "FAILED" and retry_count >= max_retries:
            self._notify_status(task_id, "RETRY_LIMIT_REACHED: manual intervention required")
            return False
        if current_status == "DONE":
            self._notify_status(task_id, "Task already completed (DONE). Skipping duplicate execution.")
            return True

        self._notify_status(task_id, f"Starting task for account {adobe_email} (Current State: {current_status})...")

        # 1. Assign or retrieve unused prompt
        prompt = self.db.assign_prompt_for_task(task_id)
        if not prompt:
            err_msg = "No available prompts remaining in workbook/database."
            self._notify_status(task_id, err_msg)
            self.db.update_task_status(task_id, "FAILED", error_message=err_msg)
            return False

        prompt_id = prompt["id"]
        self._notify_status(task_id, f"Assigned prompt #{prompt_id} (Sheet: {prompt['sheet_name']}, Row: {prompt['row_index']})")

        adobe_context = None
        adobe_page = None
        share_link = checkpoint.get("generated_link") or ""

        # Check if Adobe Express editing & publishing already succeeded previously
        skip_adobe = bool(share_link and current_status in ("ADOBE_COMPLETED", "PUBLISHED", "FORM_COMPLETED", "FORM_SUBMITTED"))
        if skip_adobe and not AdobeExpressClient._validate_adobe_link(share_link):
            self._notify_status(task_id, "LEGACY_LINK_REJECTED: published link failed strict validation")
            return False

        if not skip_adobe:
            try:
                # 2. Create isolated Adobe context
                adobe_context, adobe_page = self.browser_manager.create_isolated_adobe_context(task_id)
                existing_document = self.db.get_student_document(task_id)
                target_url = (existing_document["document_url"] if existing_document
                              else self.config.adobe_template_url)
                adobe_client = AdobeExpressClient(adobe_page, target_url)

                # 3. Navigate & Sign in
                self._notify_status(task_id, f"Navigating to Adobe Express template: {target_url}...")
                adobe_client.navigate_to_template()

                def login_challenge_callback(challenge_msg: str):
                    self._notify_status(task_id, f"AUTH CHALLENGE: {challenge_msg}")

                self._notify_status(task_id, "Authenticating with authorized Adobe credentials...")
                logged_in = adobe_client.handle_login(
                    email=adobe_email,
                    password=adobe_password,
                    timeout_ms=self.config.action_timeout_ms,
                    pause_callback=login_challenge_callback
                )
                if not logged_in:
                    raise RuntimeError("Adobe Express authentication failed verification.")

                # 4. Confirm document identity and wait for editor
                # Each authorized account must receive its own saved Adobe document.
                # Never navigate to a globally hard-coded production document.
                self._notify_status(task_id, "Waiting for the student's unique editable document...")
                if not adobe_client.wait_for_editor():
                    raise RuntimeError("Editor not ready; template copy must be created and verified")
                adobe_client.dismiss_onboarding_tours()
                final_doc_id = extract_adobe_document_id(adobe_page.url)
                if not re.search(r"/id/urn:aaid:sc:AP:", adobe_page.url, re.I) or not final_doc_id:
                    raise RuntimeError("STUDENT_DOCUMENT_NOT_CREATED: no unique saved /id/ document")
                template_id = extract_adobe_document_id(self.config.adobe_template_url)
                if final_doc_id == template_id:
                    raise RuntimeError("TEMPLATE_ID_REUSED: refusing to edit source template")
                if existing_document and final_doc_id != existing_document["document_id"]:
                    raise RuntimeError("DOCUMENT_ID_CHANGED: refusing cross-student or stale document")
                if not existing_document:
                    self.db.bind_student_document(task_id, adobe_email, final_doc_id, adobe_page.url)
                # Binding does not prove the correct account owns this document, nor
                # that downstream Adobe editing functions are safe. Keep production
                # blocked until independently verified document-backed editing exists.
                raise RuntimeError("ADOBE_EDITOR_POSTCONDITIONS_NOT_VERIFIED: safe stop")

                # 5. Section One: Image Generation / Recovery (Zero Credit Guard)
                self._notify_status(task_id, f"Applying image generation / recovery for: {prompt['image_prompt'][:40]}...")
                def credit_approval_gate(verified_prompt: str) -> bool:
                    if self.approval_callback:
                        return self.approval_callback(task_id, f"GENERATE_IMAGE_CREDIT:{verified_prompt}")
                    return False

                img_ok = adobe_client.recover_or_apply_generated_image(
                    prompt_text=prompt["image_prompt"],
                    require_approval=True,
                    approval_callback=credit_approval_gate
                )
                if not img_ok:
                    raise RuntimeError("Image application/recovery failed.")

                # 6. Section Two: Message Replacement & Author Placeholder Removal
                self._notify_status(task_id, f"Replacing message text: {prompt['message_text'][:30]}...")
                msg_ok = adobe_client.replace_message_text(prompt["message_text"])
                if not msg_ok:
                    raise RuntimeError("Message text replacement failed.")
                adobe_client.remove_author_placeholder()

                # 7. Section Three: Heading Font Change (Fredoka)
                self._notify_status(task_id, "Changing heading font to Fredoka...")
                font_ok = adobe_client.change_heading_font(font_name="Fredoka")
                if not font_ok:
                    raise RuntimeError("Heading font change failed.")

                # 8. Section Four: Background Colour Change
                self._notify_status(task_id, "Changing background colour...")
                bg_color = adobe_client.change_background_color()
                self._notify_status(task_id, f"Background colour changed to {bg_color}")

                # 9. Section Five: Icon Replacement (Column C)
                self._notify_status(task_id, f"Replacing icon with keyword: {prompt['icon_keyword']}...")
                icon_ok = adobe_client.add_icon(prompt["icon_keyword"])
                if not icon_ok:
                    raise RuntimeError(f"Icon replacement failed for keyword: {prompt['icon_keyword']}")

                # 10. Verify resulting design
                self._notify_status(task_id, "Verifying resulting design elements...")
                verif = adobe_client.verify_design(
                    image_prompt=prompt["image_prompt"],
                    message_text=prompt["message_text"],
                    icon_keyword=prompt["icon_keyword"],
                    background_color=bg_color,
                    document_title=None,
                    screenshot_path=f"data/task_{task_id}_design_verification.png"
                )
                logger.info(f"Design verification result: {verif}")
                if not isinstance(verif, dict) or verif.get("verified") is not True:
                    raise RuntimeError("DESIGN_VERIFICATION_FAILED: publishing prohibited")

                # 11. Publish and obtain shareable link
                self._notify_status(task_id, "Publishing and generating shareable activity link...")
                def publish_approval_gate(action: str) -> bool:
                    if self.approval_callback:
                        return self.approval_callback(task_id, action)
                    return False

                share_link = adobe_client.generate_shareable_link(
                    require_approval=True,
                    approval_callback=publish_approval_gate
                )
                self._notify_status(task_id, f"Obtained share link: {share_link}")

                # 12. Verify shareable link
                if not adobe_client.verify_shareable_link(share_link):
                    raise RuntimeError("PUBLISHED_LINK_VERIFICATION_FAILED")

                # Save checkpoint: ADOBE_COMPLETED
                self.db.save_task_checkpoint(
                    monday_task_id=task_id,
                    checkpoint_state="ADOBE_COMPLETED",
                    prompt_id=prompt_id,
                    generated_link=share_link
                )

            except Exception as err:
                logger.exception(f"Adobe Express task {task_id} failed: {err}")
                self._notify_status(task_id, f"Adobe error: {err}")
                self.db.update_task_status(task_id, "FAILED", prompt_id=prompt_id, error_message=str(err), increment_retry=True)
                return False
            finally:
                # Always close the isolated Adobe context and destroy private cookies
                self.browser_manager.close_isolated_adobe_context()
        else:
            self._notify_status(task_id, f"Reusing previously published share link: {share_link}")

        # 13. Populate Google Form (Guarded against duplicate submissions)
        form_already_submitted = checkpoint.get("form_submitted") == 1 or current_status in ("FORM_COMPLETED", "FORM_SUBMITTED")
        if not form_already_submitted:
            try:
                self._notify_status(task_id, "Submitting Google Form...")
                form_page = self.browser_manager.get_or_create_form_page()
                form_client = GoogleFormClient(form_page, self.config.google_form_url)

                def form_approval():
                    if self.approval_callback:
                        return self.approval_callback(task_id, "SUBMIT_GOOGLE_FORM")
                    return False

                form_submitted = form_client.fill_form(
                    adobe_email=adobe_email,
                    activity_link=share_link,
                    spoc_group=self.config.spoc_group,
                    participant_name=self.config.participant_name,
                    require_approval=self.config.require_form_approval,
                    approval_callback=form_approval
                )
                if not form_submitted:
                    raise RuntimeError("Google Form submission verification failed.")
                self.db.save_task_checkpoint(
                    monday_task_id=task_id,
                    checkpoint_state="FORM_COMPLETED",
                    prompt_id=prompt_id,
                    generated_link=share_link,
                    form_submitted=True
                )
                self._notify_status(task_id, "Google Form submitted successfully.")
            except Exception as err:
                logger.exception(f"Google Form step error for {task_id}: {err}")
                self._notify_status(task_id, f"Google Form failed; task stopped: {err}")
                self.db.update_task_status(task_id, "FAILED_UNCERTAIN_FORM", error_message=str(err))
                return False
        else:
            self._notify_status(task_id, "Google Form already submitted in a previous run. Skipping duplicate submission.")

        # 14. Update monday.com Board Row (Guarded against duplicate updates)
        monday_already_updated = checkpoint.get("monday_updated") == 1 or current_status == "DONE"
        if not monday_already_updated:
            try:
                self._notify_status(task_id, "Updating monday.com task row status and link...")
                def monday_approval(tid, link):
                    if self.approval_callback:
                        return self.approval_callback(tid, f"UPDATE_MONDAY_ROW:{link}")
                    return False

                updated = monday_client.update_task_done(
                    task_id=task_id,
                    shareable_link=share_link,
                    require_approval=self.config.require_monday_approval,
                    approval_callback=monday_approval
                )
                if not updated:
                    raise RuntimeError("Failed to update monday.com row.")
                self.db.save_task_checkpoint(
                    monday_task_id=task_id,
                    checkpoint_state="DONE",
                    prompt_id=prompt_id,
                    generated_link=share_link,
                    form_submitted=True,
                    monday_updated=True
                )
                self._notify_status(task_id, "Task marked Done on monday.com.")
            except Exception as err:
                logger.exception(f"monday.com update error for {task_id}: {err}")
                self._notify_status(task_id, f"monday.com update unconfirmed; task stopped: {err}")
                self.db.update_task_status(task_id, "FAILED_UNCERTAIN_MONDAY", error_message=str(err))
                return False
        else:
            self._notify_status(task_id, "monday.com already updated. Marking task complete.")
            self.db.save_task_checkpoint(
                monday_task_id=task_id,
                checkpoint_state="DONE",
                prompt_id=prompt_id,
                generated_link=share_link,
                form_submitted=True,
                monday_updated=True
            )

        self._notify_metrics()
        self.on_task_event and self.on_task_event(task_id, "SUCCESS", share_link)
        return True

