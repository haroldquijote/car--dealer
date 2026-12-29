"""Error reporting. Off unless SENTRY_DSN is set; customer data stays out of reports."""

import sentry_sdk

COLLECT_NOTHING_PERSONAL = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "database_query_data": False,
    "stack_frame_variables": False,
}


def scrub(event, hint):
    """Second safety net: remove request details before anything is sent."""
    request = event.get("request") or {}
    for key in ("data", "cookies", "headers", "query_string", "env"):
        request.pop(key, None)
    event.pop("user", None)
    return event


def init_sentry(dsn):
    if not dsn:
        return
    sentry_sdk.init(
        dsn=dsn,
        data_collection=COLLECT_NOTHING_PERSONAL,
        max_request_body_size="never",
        max_breadcrumbs=0,
        server_name="car-dealer",
        before_send=scrub,
    )
