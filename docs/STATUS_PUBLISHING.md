# Status Publishing and Tracking

How the tool posts images to WhatsApp status and records views and likes. For setup and the command
overview, see the [README](../README.md).

## How the commands work together

| Command | Runs | Talks to WAHA through | Writes |
|---|---|---|---|
| `publish <folder>` | Until all images are posted | HTTP | `posts` |
| `listen` | Until Ctrl-C | Websocket for likes, HTTP for views | `views`, `reactions` |
| `sync` | Once | HTTP | `views` |
| `stats` | Once | Nothing, reads the database only | Nothing |
| `submit` | Once | Nothing, sends the database content to statistics-api | Nothing |

`listen` is separate because WAHA has no request that returns likes. It announces each like once, over
the websocket, so likes given while `listen` is not running can be lost. Views can be requested at any
time while the status is live. `listen` does so every 5 minutes, `sync` once.

`submit` and the hourly submit of `listen` are described in [STATISTICS_API.md](STATISTICS_API.md).

## Publishing

1. Select the jpg, jpeg and png files of the folder, sorted by filename.
2. Skip files whose SHA-256 hash matches a post from the last 24 hours, or an earlier file in the folder.
3. Check that the WAHA session is `WORKING`.
4. Post one image at a time and record it before sending the next.

`--dry-run` stops after step 2 and does not contact WAHA.

Publishing stops at the first error, because continuing would break the order. There is no automatic
retry: after a timeout the image may already be online. Check the phone, then run the same command
again to continue with the images that were not recorded.

## WAHA endpoints

Used with WAHA 2026.11.1, engine WEBJS.

| Purpose | Call |
|---|---|
| Session status | `GET /api/sessions/{session}` |
| Post an image | `POST /api/{session}/status/image` with a base64 `file` |
| Viewers | `GET /api/{session}/chats/status@broadcast/messages/{id}`, field `_data.receipts.read` |
| Likes | `ws://<host>/ws?session=…&events=message.reaction` |

- WEBJS rejects the `contacts` field. The phone's status privacy setting decides who sees the status.
- `receipts: null` means the lookup failed. It is reported as an error, not as zero views.
- The raw message also has a `hasReaction` flag, but it does not say who reacted or with which emoji.

Posting and views were confirmed with real posts on 2026-12-22. Likes are covered by tests with a fake
WAHA server, but had not yet been seen from a real status at that time.

## Database

SQLite file at `DB_PATH`. Times are Unix seconds.

| Table | Columns | Key |
|---|---|---|
| `posts` | `message_id`, `session`, `file_path`, `sha256`, `posted_at` | `message_id` |
| `views` | `message_id`, `viewer`, `viewed_at` | `message_id`, `viewer` |
| `reactions` | `message_id`, `sender`, `emoji`, `reacted_at` | `message_id`, `sender` |

- `message_id` is only the middle part of WAHA's `true_status@broadcast_<id>_<participant>`. The
  participant can differ between payloads (`@lid` or `@c.us`), so the full ID is not a safe key.
- Each person counts once per post. A changed reaction replaces the old one, a withdrawn one is deleted.
- Reactions to statuses that this tool did not post are ignored.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Session … is SCAN_QR_CODE` or `FAILED` | Start the session in the WAHA dashboard and scan the QR code |
| `WAHA refused the websocket` | `WAHA_API_KEY` in `.env` is wrong |
| Views stay at 0 | Run `sync`. Viewers without read receipts are never reported |
| Likes stay at 0 | `listen` was not running when the like was given |

## Code

All in `src/whatsapp_publisher/`: `cli.py` (commands), `publisher.py` (posting), `collector.py` (views and
likes), `submitter.py` (statistics API), `waha_client.py` (HTTP), `store.py` (SQLite), `models.py` (payload validation).
