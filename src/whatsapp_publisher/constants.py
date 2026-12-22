"""Fixed values of the WAHA API, the statistics API and of this tool."""

SESSION_PATH = "/api/sessions/{session}"
IMAGE_STATUS_PATH = "/api/{session}/status/image"
STATUS_MESSAGE_PATH = "/api/{session}/chats/status@broadcast/messages/{message_id}"
WEBSOCKET_PATH = "/ws"

API_KEY_HEADER = "x-api-key"
SESSION_WORKING = "WORKING"
EVENT_REACTION = "message.reaction"
# WAHA accepts the socket first and then closes it with this code when the API key is wrong.
WS_POLICY_VIOLATION = 1008

IMAGE_MIMETYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

STATUS_LIFETIME_SECONDS = 24 * 60 * 60
VIEW_POLL_SECONDS = 5 * 60
SUBMIT_SECONDS = 60 * 60
RECONNECT_DELAY_SECONDS = 5
# WAHA answers only after WhatsApp Web has uploaded the image.
REQUEST_TIMEOUT_SECONDS = 120

SUPPLIER_TYPE = "whatsapp"
ENV_STATISTICS_API_URL = "WAP_STATISTICS_API_URL"
ENV_STATISTICS_API_KEY = "WAP_STATISTICS_API_KEY"
# UTC days sent per run, today included.
SUBMIT_DAYS = 30
