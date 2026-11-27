"""Google Forms automation for activity submission."""

import time
import logging
from typing import Dict, Any, Optional, Callable
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

logger = logging.getLogger(__name__)


class GoogleFormClient:
    """Automates filling the November Activity Submission Google Form."""

    def __init__(self, page: Page, form_url: str):
        self.page = page
        self.form_url = form_url

    def navigate_to_form(self, timeout_ms: int = 60000) -> None:
        """Navigate to Google Form and wait for load."""
        from src.workflow.production_restrictions import (
            GOOGLE_FORM_SUBMISSION_ENABLED,
            assert_google_form_submission_allowed
        )
        if not GOOGLE_FORM_SUBMISSION_ENABLED:
            assert_google_form_submission_allowed()

        logger.info(f"Navigating to Google Form: {self.form_url}")
        self.page.goto(self.form_url, wait_until="domcontentloaded", timeout=timeout_ms)
        time.sleep(2)

    def fill_form(
        self,
        adobe_email: str,
        activity_link: str,
        spoc_group: str = "Group 7",
        participant_name: str = "Operator Name",
        require_approval: bool = True,
        approval_callback: Optional[Callable[[], bool]] = None
    ) -> bool:
        """
        Fill the fields across all pages of the form.
        If require_approval is True, pauses before clicking the final Submit button.
        """
        logger.info("Filling Google Form fields...")
        self.navigate_to_form()

        # Handle pages sequentially
        has_next = True
        page_num = 1

        while has_next:
            logger.info(f"Inspecting form page {page_num}...")
            self._fill_current_page(adobe_email, activity_link, spoc_group, participant_name)
            time.sleep(1)

            # Check for 'Next' button
            next_button = self.page.query_selector(
                "div[role='button']:has-text('Next'), button:has-text('Next'), span:has-text('Next')"
            )
            if next_button and next_button.is_visible():
                logger.info(f"Moving to next page from page {page_num}...")
                next_button.click()
                time.sleep(2)
                page_num += 1
            else:
                has_next = False

        # Look for final Submit button
        submit_btn = self.page.query_selector(
            "div[role='button']:has-text('Submit'), button:has-text('Submit'), span:has-text('Submit')"
        )

        if not submit_btn:
            logger.error("Could not find Submit button on Google Form.")
            return False

        if require_approval:
            logger.info("Form populated. Awaiting explicit user approval before final submission.")
            if approval_callback:
                approved = approval_callback()
                if not approved:
                    logger.warning("Google Form submission aborted by user.")
                    return False
            else:
                logger.info("No approval callback; keeping form filled in tab without submitting.")
                return False

        # Click Submit
        logger.info("Submitting Google Form...")
        submit_btn.click()
        time.sleep(3)

        # Verify confirmation message (never mark completed merely because button was clicked)
        confirmation = False
        try:
            conf_elem = self.page.wait_for_selector(
                ".vHW8du, .freebirdFormviewerViewResponseConfirmationMessage, div[role='heading']:has-text('recorded')",
                timeout=12000
            )
            if conf_elem and conf_elem.is_visible():
                confirmation = True
        except Exception:
            try:
                text_elem = self.page.get_by_text("Your response has been recorded")
                if text_elem.count() > 0 and text_elem.first.is_visible():
                    confirmation = True
            except Exception:
                pass

        url_confirmed = "formResponse" in (self.page.url or "")
        success = bool(confirmation or url_confirmed)
        logger.info(f"Google Form submission status: {success} (Confirmation: {confirmation}, URL: {url_confirmed})")
        return success

    def _fill_current_page(
        self,
        adobe_email: str,
        activity_link: str,
        spoc_group: str,
        participant_name: str
    ) -> None:
        """Inspect and populate question items on the current visible form page."""
        # 1. Direct entry ID targeting if present in DOM
        email_inp = self.page.query_selector("input[name='entry.<EMAIL_FIELD_ID>'], input[name*='<EMAIL_FIELD_ID>']")
        if email_inp and email_inp.is_visible():
            email_inp.fill(adobe_email)
            time.sleep(0.3)

        link_inp = self.page.query_selector("input[name='entry.<LINK_FIELD_ID>'], textarea[name='entry.<LINK_FIELD_ID>'], input[name*='<LINK_FIELD_ID>']")
        if link_inp and link_inp.is_visible():
            link_inp.fill(activity_link)
            time.sleep(0.3)

        group_radio = self.page.query_selector(
            "[data-value='Group 7'], [aria-label*='Group 7' i], input[value='Group 7'], [name='entry.54883650'][value='Group 7']"
        )
        if group_radio and group_radio.is_visible():
            group_radio.click()
            time.sleep(0.3)

        name_radio = self.page.query_selector(
            "[data-value*='Operator Name' i], [aria-label*='Operator Name' i], input[value*='Operator Name' i], [name='entry.1114140839'][value*='Operator Name' i]"
        )
        if name_radio and name_radio.is_visible():
            name_radio.click()
            time.sleep(0.3)

        # 2. Heuristic listitem scanning for resilience
        all_items = self.page.query_selector_all("div[role='listitem'], div.Qr7Oae")
        items = [el for el in all_items if el.is_visible()]

        for item in items:
            title_elem = item.query_selector("div[role='heading'], .M7eMe, span.ExportedText")
            title = title_elem.inner_text().strip().lower() if title_elem else ""

            # 1. Adobe email
            if "email" in title or "adobe id" in title or "mail" in title:
                inp = item.query_selector("input[type='text'], input[type='email'], textarea")
                if inp and inp.is_visible() and not inp.input_value():
                    inp.fill(adobe_email)
                    time.sleep(0.3)

            # 2. Activity Link
            elif "link" in title or "url" in title or "activity" in title:
                inp = item.query_selector("input[type='text'], textarea")
                if inp and inp.is_visible() and not inp.input_value():
                    inp.fill(activity_link)
                    time.sleep(0.3)

            # 3. SPOC Group (Page 1) - e.g. "SPOC Group"
            elif "group" in title and "name" not in title:
                grp_num = "".join(c for c in spoc_group if c.isdigit()) or spoc_group
                grp_targets = [f"Group {grp_num}", grp_num, spoc_group]
                radio = None
                for tgt in grp_targets:
                    candidate = item.query_selector(f"[role='radio'][aria-label*='{tgt}' i], [data-value*='{tgt}' i]")
                    if candidate and candidate.is_visible():
                        radio = candidate
                        break
                if radio:
                    radio.click()
                    time.sleep(0.3)
                else:
                    inp = item.query_selector("input[type='text']")
                    if inp and inp.is_visible() and not inp.input_value():
                        inp.fill(spoc_group)
                        time.sleep(0.3)

            # 4. SPOC Name / Participant (Page 2) - e.g. "SPOC Name", "SPOC 1", "Participant"
            elif "name" in title or "participant" in title or "spoc" in title:
                radio = None
                candidate = item.query_selector(f"[role='radio'][aria-label*='{participant_name}' i], [data-value*='{participant_name}' i]")
                if candidate and candidate.is_visible():
                    radio = candidate
                else:
                    parts = participant_name.split()
                    for p in parts:
                        if len(p) > 2:
                            c = item.query_selector(f"[role='radio'][aria-label*='{p}' i], [data-value*='{p}' i]")
                            if c and c.is_visible():
                                radio = c
                                break
                if radio:
                    radio.click()
                    time.sleep(0.3)
                else:
                    inp = item.query_selector("input[type='text']")
                    if inp and inp.is_visible() and not inp.input_value():
                        inp.fill(participant_name)
                        time.sleep(0.3)
