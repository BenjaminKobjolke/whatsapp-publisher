# Status Publishing and Tracking

How the tool posts images and videos to WhatsApp status and records views, likes and replies. For setup and the command
overview, see the [README](../README.md).

## How the commands work together

| Command | Runs | Talks to WAHA through | Writes |
|---|---|---|---|
| `publish <path>` | Until all files are posted | HTTP | `posts` |
| `listen` | Until Ctrl-C | Websocket for statuses posted elsewhere, likes and replies, HTTP for views | `posts`, `views`, `reactions`, `replies` |
| `sync` | Once, then submits if configured | HTTP | `views` |
| `stats` | Once | Nothing, reads the database only | Nothing |
| `submit` | Once | Nothing, sends the database content to statistics-api | Nothing |

`listen` is separate because WAHA has no request that returns likes. It announces each like and reply once,
over the websocket, so those sent while `listen` is not running can be lost. Views can be requested at any
time while the status is live. `listen` does so every 5 minutes, `sync` once.

`submit` and the submits of `sync` and `listen` are described in [STATISTICS_API.md](STATISTICS_API.md).

### Statuses posted elsewhere

WAHA announces every new status of the account, wherever it was posted. `listen` records each one in `posts`, so that views,
likes and replies are collected as for published files. WAHA cannot list own statuses, so one that was posted while
`listen` was not connected stays unknown.

- `file_path` holds the first 40 characters of the caption or text, or `Phone post (<type>)`. `sha256` is empty.
- `publish` triggers the same event. Whichever command records the status first, the file's path and hash win.
- Confirmed with a real video posted on the phone on 2027-01-02.

## Publishing

1. Take the given file, or list the files of the given folder, sorted by filename. In a folder,
   subfolders, `.txt` files, names starting with `.`, `Thumbs.db` and `desktop.ini` are ignored.
2. Stop if any file is not jpg, jpeg, png or mp4, is larger than 37.5 MB or has a caption file that is not UTF-8. The error
   names all of them.
   Larger mp4 files are accepted if `ffmpeg` and `ffprobe` are on the `PATH`.
3. Compare the SHA-256 hash of each file with all posts of the session. Skip a file that was posted in the last
   24 hours or that equals an earlier file in the folder. Stop if a file was posted longer ago, unless `--again` is given.
4. Check that the WAHA session is `WORKING`.
5. Shrink the mp4 files that are too large. If one fails, nothing is posted.
6. Post one file at a time and record it before sending the next.

`--dry-run` stops after step 3 and does not contact WAHA. It marks files for step 5 with `(will be shrunk)`.
Files that would stop the run are listed as `repeat` and the exit code stays 0, see below.

Publishing stops at the first error, because continuing would break the order. There is no automatic
retry: after a timeout the file may already be online. Check the phone, then run the same command
again to continue with the files that were not recorded.

### Files that were posted before

The hash depends only on the content, not on the name or folder. The most recent post of the same content decides:

| Last posted | `publish` | `publish --again` |
|---|---|---|
| Never | Posts it | Posts it |
| In the last 24 hours | Skips it | Skips it |
| Earlier | Posts nothing, also none of the other files | Posts it |

- The error names every such file: `Nothing was posted. Already posted before: 1.jpg on 2026-12-20 14:30. Add --again to
  post them anyway`.
- `--dry-run` shows `repeat  1.jpg  (already posted on 2026-12-20 14:30)`, and with `--again`
  `post  1.jpg  (already posted on 2026-12-20 14:30)`.
- After an error halfway, the same command with `--again` continues: files that just went online and were recorded are skipped.
- A file that was exported, resized or compressed again has another hash and counts as new. Statuses posted
  elsewhere or from another session are not compared.

### Captions

For each file that the run posts, image or video:

1. If a caption file exists, such as `beach.whatsapp.txt` for `beach.jpg`, its text is the caption. An empty file means no
   caption.
2. Otherwise the first posted file gets the text of `--caption "<text>"`, and later files get none. Files skipped in step 3
   do not count. An empty text sends no caption.

If the first posted file has a caption file, the text of `--caption` is not used at all. A plain `beach.txt` is not read,
because it can be the text for another platform: Instagram Publisher reads `beach.instagram.txt` or `beach.txt`.

- After an error, leave out `--caption` if the captioned file is already online. Otherwise the next file
  gets the caption too.
- `--dry-run` shows the start of each caption file, but not the text of `--caption`. The database stores neither.
- The `caption` field is taken from the WAHA API schema. It has not been confirmed with a real post yet.

### Progress

Each step is logged to stderr, with the elapsed time every 10 seconds while a file is being shrunk or sent.
WAHA does not report a percentage. Example, without the `time` and `level` fields:

```
{"message": "Shrinking video", "file": "clip.mp4"}
{"message": "Video shrunk", "file": "clip.mp4", "size_mb": 10.5}
{"message": "Sending to WAHA", "file": "clip.mp4"}
{"message": "Sending to WAHA, still running", "file": "clip.mp4", "seconds": 10}
```

### Shrinking videos

The copy is written to a temporary folder and deleted after the run. The original stays unchanged, and its path
and hash are recorded, so the next run skips it. The copy is H.264 with AAC sound. Its short side has at most
720 pixels, and smaller videos are not enlarged. The bitrate limit follows from the duration. Videos longer than
about 11 minutes would need less than 300 kbit/s for the picture and are rejected.

## WAHA endpoints

Used with WAHA 2026.11.1, engine WEBJS.

| Purpose | Call |
|---|---|
| Session status | `GET /api/sessions/{session}` |
| Post an image | `POST /api/{session}/status/image` with a base64 `file` and an optional `caption` |
| Post a video | `POST /api/{session}/status/video` with a base64 `file`, `convert: true` and an optional `caption` |
| Viewers | `GET /api/{session}/chats/status@broadcast/messages/{id}`, field `_data.receipts.read` |
| Likes, replies and own statuses | `ws://<host>/ws?session=…&events=message.reaction&events=message.any` |

- Videos need the Docker image `devlikeapro/waha:chrome`. `convert` makes WAHA re-encode them to H.264
  before the upload, so the tool waits up to 10 minutes for the answer.
- WAHA accepts request bodies up to 50 MB. Base64 adds a third, so a file can have 37.5 MB.
- WEBJS rejects the `contacts` field. The phone's status privacy setting decides who sees the status.
- `receipts: null` means the lookup failed. It is reported as an error, not as zero views.
- The raw message also has a `hasReaction` flag, but it does not say who reacted or with which emoji.
- A reply to a status, even a single emoji, is a normal chat message. Its `replyTo.id` is the bare message ID
  of the post. Confirmed with real replies on 2026-12-24.
- `message.any` reports every chat message, own ones included. Only own statuses and incoming messages that quote a
  recorded status are stored. Message texts are not logged, except that `Views not updated` names a status posted
  elsewhere by the start of its caption.
- An own status has `fromMe: true` and `to: status@broadcast`. Its `source` is `app` even when `publish` sent it.
- `GET /api/{session}/chats/status@broadcast/messages` returns an empty list, even while own statuses are online.

Posting images, their views and a like were confirmed with real posts from 2026-12-22.

The first real video was posted on 2026-12-24: a 70.4 MB file, shrunk before sending. It appeared
as a WhatsApp status, and its views were recorded.

## Database

SQLite file at `DB_PATH`. Times are Unix seconds.

| Table | Columns | Key |
|---|---|---|
| `posts` | `message_id`, `session`, `file_path`, `sha256`, `posted_at` | `message_id` |
| `views` | `message_id`, `viewer`, `viewed_at` | `message_id`, `viewer` |
| `reactions` | `message_id`, `sender`, `emoji`, `reacted_at` | `message_id`, `sender` |
| `replies` | `message_id`, `reply_id`, `sender`, `text`, `replied_at` | `message_id`, `reply_id` |

- `message_id` is only the middle part of WAHA's `true_status@broadcast_<id>_<participant>`. The
  participant can differ between payloads (`@lid` or `@c.us`), so the full ID is not a safe key.
- Views and likes count each person once per post. Replies count every message.
- A changed reaction replaces the old one, a withdrawn one is deleted.
- An empty `sha256` marks a status posted elsewhere.
- Reactions and replies to statuses that are not in `posts` are ignored.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Session … is SCAN_QR_CODE` or `FAILED` | Start the session in the WAHA dashboard and scan the QR code |
| `WAHA refused the websocket` | `WAHA_API_KEY` in `.env` is wrong |
| `Use "devlikeapro/waha:chrome" docker image` | WAHA runs on Chromium. Recreate the container from that image |
| `Nothing was posted. Fix or remove these files` | Convert, shrink or remove the named files, then run `publish` again |
| `Already posted before: …` | Remove the named files from the folder, or add `--again` to post them once more |
| `install ffmpeg to have it shrunk` | Install ffmpeg, open a new terminal and check that `ffmpeg` and `ffprobe` start |
| `too long to shrink` | Cut the video into parts of at most 11 minutes |
| Views stay at 0 | Run `sync`. Viewers without read receipts are never reported |
| Likes, replies or statuses posted elsewhere are missing | `listen` was not running when they were sent |

## Code

All in `src/whatsapp_publisher/`: `cli.py` (commands), `publisher.py` (posting),
`collector.py` (views, own statuses, likes and replies), `submitter.py` (statistics API), `waha_client.py` (HTTP), `store.py` (SQLite),
`models.py` (payload validation).

File listing and checks, the hash and repeat check, progress messages and ffmpeg are in
[`publisher-library`](../../publisher-library/README.md), which the other publishers use too.
