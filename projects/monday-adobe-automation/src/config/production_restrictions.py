"""
Re-export production restrictions from src.workflow.production_restrictions
for compatibility with both import paths.
"""
from src.workflow.production_restrictions import (
    GOOGLE_FORM_SUBMISSION_ENABLED,
    ADOBE_SHARE_LINK_GENERATION_ENABLED,
    ADOBE_PUBLISHING_ENABLED,
    MONDAY_DONE_UPDATE_FOR_NEW_TASKS,
    DESIGN_CREATION_ENABLED,
    STATUS_AWAITING_DELIVERY_AUTHORIZATION,
    CHECKPOINT_AWAITING_DELIVERY_AUTHORIZATION,
    assert_adobe_publishing_allowed,
    assert_google_form_submission_allowed,
    assert_monday_done_update_allowed,
    get_restriction_status_dict
)

