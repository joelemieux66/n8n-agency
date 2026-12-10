"""Alerting numbers, with their reasons. Values match Manifest G1."""

KINDS = ("failure", "finding", "coverage", "cost", "queue", "system")
SEVERITIES = ("low", "medium", "high")
SEVERITY_ORDER = {"low": 1, "medium": 2, "high": 3}
STATES = ("open", "acknowledged", "closed")
TRANSITIONS = ("opened", "reminder", "recovered", "test")
ROUTES = ("owner", "source_admin", "subscription", "catch_all")
CHANNELS = ("slack", "discord", "webhook")
DESTINATION_TYPES = ("slack", "discord", "webhook")
FREQUENCIES = ("immediate",)

# Failure incidents.
FAILURE_ALERT_SEVERITY = "high"
FAILURE_GROUP_WAIT_SEC = 30            # "23 failures in 30 s" is one message saying 23
FAILURE_REPEAT_INTERVAL_SEC = 4 * 3600
FAILURE_CLOSE_AFTER_QUIET_SEC = 30 * 60
FAILURE_AUTO_CLOSE_SEC = 7 * 86400
SNOOZE_DURATIONS_SEC = (24 * 3600, 7 * 86400)

# Outbox and delivery.
NOTIFY_MIN_GAP_SEC = 15 * 60           # the idempotency bucket
DELIVERY_BATCH = 50
DELIVERY_BACKOFF_SEC = (60, 300, 1800, 7200, 43200)
DELIVERY_MAX_ATTEMPTS = 6
DELIVERY_ERROR_MAX_LENGTH = 500
OUTBOX_RETENTION_SEC = 30 * 86400
OUTBOX_SWEEP_BATCH = 1000
DELIVERY_TICK_SEC = 15.0
INCIDENT_TICK_SEC = 15.0

# Refusals: dead without an attempt, because retrying cannot change them.
REFUSALS = (
    "recipient_gone", "recipient_inactive", "destination_disabled", "destination_unreadable",
    "unreadable_payload", "interrupted", "receiver_gone",
)

# Destinations.
WEBHOOK_TIMEOUT_SEC = 10.0
WEBHOOK_SECRET_ROTATION_WINDOW_SEC = 7 * 86400
WEBHOOK_TOLERANCE_SEC = 5 * 60
WEBHOOK_PAYLOAD_VERSION = 1
DESTINATION_FAILING_AFTER_DEAD = 3
FLAP_REOPEN_WINDOW_SEC = 6 * 3600
LOG_PAGE_SIZE = 50

CLOSE_REASONS = (
    "normal", "rule_changed", "archived", "deleted", "aged_out", "disabled", "superseded", "auto_closed", "unreadable",
)
