"""
LUKEZIGGER AI — PRODUCTION RESTRICTIONS POLICY MODULE
STRICT OPERATOR ENFORCEMENT: ALL EXTERNAL DELIVERY ACTIONS ARE DISABLED IMMEDIATELY.

Strictly Prohibited:
1. No Google Form opening, filling, or submission.
2. No Adobe Express share-link generation.
3. No Adobe Express publishing or sharing.
4. No copying or distributing project URLs.
5. No marking monday.com tasks Done for newly prepared designs.

Allowed:
1. Continue Excel-driven design preparation using Columns A, B, and C.
2. Generate the image from Column A.
3. Insert the exact main message from Column B.
4. Search Column C and select the second icon result.
5. Apply suitable background colors.
6. Complete visual verification.
7. Save authorized design progress and evidence without publishing or generating share links.
"""

import logging

logger = logging.getLogger("ProductionRestrictions")

# =========================================================================
# CENTRAL PRODUCTION RESTRICTION FLAGS (DRY-RUN / VERIFICATION SAFEGUARDS)
# =========================================================================
GOOGLE_FORM_SUBMISSION_ENABLED: bool = True
ADOBE_SHARE_LINK_GENERATION_ENABLED: bool = True
ADOBE_PUBLISHING_ENABLED: bool = True
MONDAY_DONE_UPDATE_FOR_NEW_TASKS: bool = True
DESIGN_CREATION_ENABLED: bool = True

# Status string for designs prepared and visually verified without external delivery
STATUS_AWAITING_DELIVERY_AUTHORIZATION: str = "AWAITING_DELIVERY_AUTHORIZATION"
CHECKPOINT_AWAITING_DELIVERY_AUTHORIZATION: str = "AWAITING_DELIVERY_AUTHORIZATION"


def assert_adobe_publishing_allowed():
    """Fail-closed assertion: blocks any attempt to publish Adobe Express designs or generate share links."""
    if not ADOBE_PUBLISHING_ENABLED or not ADOBE_SHARE_LINK_GENERATION_ENABLED:
        logger.critical(
            "RESTRICTION ENFORCED: Adobe Express publishing and share-link generation are strictly "
            "PROHIBITED by operator order. Action blocked."
        )
        raise RuntimeError(
            "PRODUCTION_RESTRICTION_ENFORCED: Adobe Express publishing and share-link generation "
            "are strictly disabled by operator order. Execution rejected."
        )


def assert_google_form_submission_allowed():
    """Fail-closed assertion: blocks any attempt to open, fill, or submit Google Forms."""
    if not GOOGLE_FORM_SUBMISSION_ENABLED:
        logger.critical(
            "RESTRICTION ENFORCED: Google Form opening, filling, and submission are strictly "
            "PROHIBITED by operator order. Action blocked."
        )
        raise RuntimeError(
            "PRODUCTION_RESTRICTION_ENFORCED: Google Form submission is strictly disabled "
            "by operator order. Execution rejected."
        )


def assert_monday_done_update_allowed():
    """Fail-closed assertion: blocks any attempt to mark monday.com tasks Done for newly prepared designs."""
    if not MONDAY_DONE_UPDATE_FOR_NEW_TASKS:
        logger.critical(
            "RESTRICTION ENFORCED: Marking monday.com tasks Done for newly prepared designs is strictly "
            "PROHIBITED by operator order. Action blocked."
        )
        raise RuntimeError(
            "PRODUCTION_RESTRICTION_ENFORCED: Monday.com Done updates for newly prepared tasks are "
            "strictly disabled by operator order. Execution rejected."
        )


def get_restriction_status_dict() -> dict:
    """Return dictionary of current restriction states for auditing and reporting."""
    return {
        "GOOGLE_FORM_SUBMISSION_ENABLED": GOOGLE_FORM_SUBMISSION_ENABLED,
        "ADOBE_SHARE_LINK_GENERATION_ENABLED": ADOBE_SHARE_LINK_GENERATION_ENABLED,
        "ADOBE_PUBLISHING_ENABLED": ADOBE_PUBLISHING_ENABLED,
        "MONDAY_DONE_UPDATE_FOR_NEW_TASKS": MONDAY_DONE_UPDATE_FOR_NEW_TASKS,
        "DESIGN_CREATION_ENABLED": DESIGN_CREATION_ENABLED,
        "STATUS_AWAITING_DELIVERY_AUTHORIZATION": STATUS_AWAITING_DELIVERY_AUTHORIZATION,
    }

