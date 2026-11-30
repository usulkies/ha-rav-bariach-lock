"""Constants for Rav-Bariach LockApp integration."""

DOMAIN = "rav_bariach_lock"

# API — com-token is the Rav-Bariach app identifier embedded in the public APK.
# It is not a user secret; it identifies the white-label app to the DESI backend.
API_BASE_URL = "https://desismart.io/api/mobile/"
API_COM_TOKEN = "rb4ab7c2-d9e5-419d-8ef3-32728e01b940"
# Sign-in is refused with HTTP 400 when the push-registration field is empty.
# This client receives no pushes, so it sends a fixed placeholder.
API_REGISTRATION_TOKEN = "home-assistant"
API_LOGIN_ENDPOINT = "v5/login"
API_REFRESH_ENDPOINT = "v4/login/user-token"
API_SYNC_ENDPOINT = "v9/devices/sync"      # returns full device list for account
API_LOCK_ENDPOINT = "v1/smart-lock/rav-bariach-lockapp/lock-unlock"
API_STATUS_ENDPOINT = "v2/smart-lock/rav-bariach-lockapp/get-status"

# Config entry keys
CONF_EMAIL = "email"
# Only read to strip it from entries made by versions that stored the password.
CONF_PASSWORD = "password"
CONF_LOCK_ID = "lock_id"
CONF_DEVICE_ID = "device_id"
CONF_USER_TOKEN = "user_token"       # DESI long-lived token, stored in config entry

# Options keys
CONF_POLLING_ENABLED = "polling_enabled"
CONF_POLL_INTERVAL = "poll_interval"      # minutes
CONF_UNLOCK_CODE = "unlock_code"                    # form field only; never stored
CONF_UNLOCK_CODE_VERIFIER = "unlock_code_verifier"  # salted hash kept in options
CONF_CLEAR_UNLOCK_CODE = "clear_unlock_code"
CONF_UNLOCK_USERS = "unlock_users"                  # Home Assistant user ids allowed to unlock
UNLOCK_CODE_PATTERN = r"^\d{4,8}$"
# Declared only so the lock card shows its code prompt. It accepts anything,
# because Home Assistant rejects a lock service whose code does not match and
# a lock command must never be rejected; the code itself is checked on unlock.
CODE_PROMPT_PATTERN = r"^[\s\S]*$"

# Polling defaults
POLL_INTERVAL_DEFAULT = 5      # minutes
POLL_INTERVAL_MIN = 5
POLL_INTERVAL_MAX = 60
POLL_INTERVAL_STEP = 5

# JWT
JWT_EXPIRY_BUFFER_SECONDS = 300   # Re-auth 5 min before JWT expiry

# Whole-request deadline, so a stalled cloud call cannot hang a door command.
REQUEST_TIMEOUT_SECONDS = 20

# Replies are small; anything larger is refused rather than loaded into memory.
RESPONSE_LIMIT_BYTES = 256 * 1024
DISCOVERY_RESPONSE_LIMIT_BYTES = 4 * 1024 * 1024

# How long to leave the cloud alone after HTTP 429 when it does not say, and at most.
RATE_LIMIT_COOLDOWN_DEFAULT_SECONDS = 60
RATE_LIMIT_COOLDOWN_MAX_SECONDS = 900

# Lock state values (from API)
LOCK_STATE_LOCKED = 1
LOCK_STATE_UNLOCKED = 0

