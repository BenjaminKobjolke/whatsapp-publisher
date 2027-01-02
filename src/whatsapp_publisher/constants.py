"""Fixed values of the WAHA API, the statistics API and of this tool."""

SESSION_PATH = "/api/sessions/{session}"
MEDIA_STATUS_PATH = "/api/{session}/status/{kind}"
STATUS_CHAT = "status@broadcast"
STATUS_MESSAGE_PATH = "/api/{session}/chats/" + STATUS_CHAT + "/messages/{message_id}"
WEBSOCKET_PATH = "/ws"

API_KEY_HEADER = "x-api-key"
SESSION_WORKING = "WORKING"
EVENT_REACTION = "message.reaction"
EVENT_MESSAGE = "message.any"  # unlike message, it includes own ones: the only sign of a status posted elsewhere
# WAHA accepts the socket first and then closes it with this code when the API key is wrong.
WS_POLICY_VIOLATION = 1008

# A plain .txt is not read: it can be the text for another platform.
CAPTION_SUFFIX = ".whatsapp.txt"
IGNORED_SUFFIXES = {".txt"}

# WAHA accepts 50 MB of JSON. 4 KB are kept for the fields around the data; base64 turns 3 bytes into 4.
MAX_FILE_BYTES = (50 * 1024 * 1024 - 4096) // 4 * 3
# Larger videos are shrunk to this size and quality.
MAX_VIDEO_SHORT_SIDE_PX = 720

STATUS_LIFETIME_SECONDS = 24 * 60 * 60
VIEW_POLL_SECONDS = 5 * 60
SUBMIT_SECONDS = 60 * 60
RECONNECT_DELAY_SECONDS = 5
# Windows delivers Ctrl-C only between two waits for a message.
MAX_RECEIVE_WAIT_SECONDS = 1
# WAHA answers only after WhatsApp Web has uploaded the image.
REQUEST_TIMEOUT_SECONDS = 120
# WAHA also converts a video before it uploads it.
VIDEO_TIMEOUT_SECONDS = 600

SUPPLIER_TYPE = "whatsapp"
ENV_STATISTICS_API_URL = "WAP_STATISTICS_API_URL"
ENV_STATISTICS_API_KEY = "WAP_STATISTICS_API_KEY"
ENV_STATISTICS_SERIES = "WAP_STATISTICS_SERIES"
# UTC days sent per run, today included.
SUBMIT_DAYS = 30
# First full UTC day on which replies were recorded. Without a recorded reply, earlier counts are unknown, not zero.
REPLIES_RECORDED_SINCE = "2026-12-25"
