# WhatsApp Publisher

Command line tool that posts images and videos to your WhatsApp status through a local
[WAHA](https://waha.devlike.pro/) server and records views, likes and replies in a SQLite file, also for
statuses you post on the phone. It can also submit them to statistics-api, which feeds the statistics dashboard.

## Requirements

- Windows with [uv](https://docs.astral.sh/uv/)
- A running WAHA server using the WEBJS engine, with a session that is logged in (status `WORKING`).
  Videos need the Docker image `devlikeapro/waha:chrome`; the default image rejects them.
- Optional: [ffmpeg](https://ffmpeg.org/) with `ffprobe`, both on the `PATH`, to shrink videos above 37.5 MB.
- [`publisher-library`](../publisher-library/README.md), checked out next to this repository at `../publisher-library`
- The private `statistics-api-supplier-library`, checked out at `../../Intern/statistics-api-supplier-library`
  relative to this repository. Without access to it, the tool cannot be installed.

Python packages: `httpx`, `pydantic`, `websockets`.

## Setup

1. Run `install.bat`.
2. Copy `.env.example` to `.env` and fill in the WAHA URL, API key, session name and database path.
3. Open the WAHA dashboard (`<WAHA_URL>/dashboard`), start the session and scan the QR code with your phone.

## Usage

```bat
start.bat publish "D:\path\to\media" --dry-run
start.bat listen
start.bat publish "D:\path\to\media"
start.bat publish "D:\path\to\media\video.mp4" --caption "Hello"
start.bat sync
start.bat stats
start.bat submit
```

| Command | What it does |
|---|---|
| `publish <path>` | Posts a single jpg, jpeg, png or mp4 file, or all of them in a folder one after another, in filename order. `--dry-run` only lists them and marks videos that will be shrunk. `--caption "<text>"` adds a caption to the first file that is posted, see [Captions](#captions). Stops if a file was already posted earlier; `--again` posts it anyway. |
| `listen` | Records likes, replies and [statuses posted elsewhere](#statuses-posted-elsewhere) as they arrive and updates views every 5 minutes, until you press Ctrl-C. Submits to statistics-api every hour if configured. |
| `sync` | Updates the views of all posts from the last 24 hours once, then submits to statistics-api if configured. |
| `stats` | Prints views, likes and replies per post. Emoji-only replies are shown, others are only counted. |
| `submit` | Sends the recorded views, likes and replies of the last 30 days to statistics-api once. |

**Start `listen` before you publish and keep it running.** WAHA reports likes, replies and statuses posted elsewhere only
as live events, so those sent while `listen` is not running can be lost. Views can be fetched at any time during the 24 hours.

If posting fails, `publish` stops. Check on your phone whether the last file went online, then run the
same command again: files recorded in the last 24 hours are skipped. Leave out `--caption` if the captioned file is
already online.

**Files that were posted before:** `publish` recognizes a file by its content, so renaming, moving or copying it makes no
difference. While the earlier post is online, the file is skipped. After its 24 hours, `publish` names the file with the
date of the earlier post and posts nothing. Add `--again` to post it once more, or use `--dry-run` to check first.

### Captions

A UTF-8 text file next to a file, such as `beach.whatsapp.txt` for `beach.jpg`, is the caption of that file and replaces the text
of `--caption`. A plain `beach.txt` is not read, because it can be the text for another platform. `--dry-run` shows the
start of each caption file.

Details: [docs/STATUS_PUBLISHING.md](docs/STATUS_PUBLISHING.md).

### Statuses posted elsewhere

While `listen` runs, it also records every status you post on the phone, in WhatsApp Web or with another tool. Views, likes,
replies, `stats` and the statistics API then work as for published files. The start of the caption or text stands in for
the file name, or `Phone post (video)` without one.

- Statuses posted while `listen` is not running cannot be added later.
- Each one appears individually, never as part of a series.
- `publish` does not recognize their content, so it posts the same file again.

## Statistics API (optional)

1. In `statistics-api`, create a supplier. The key is printed once:
   `tools\create_supplier.bat whatsapp "<name>" --all`
2. Set the API URL and supplier key in `.env`, then restart `listen`.

| Variable | Meaning |
|---|---|
| `WAP_STATISTICS_API_URL` | Base URL of statistics-api, for example `http://localhost/statistics-api` |
| `WAP_STATISTICS_API_KEY` | Supplier key of type `whatsapp`. Never commit it. |
| `WAP_STATISTICS_SERIES` | `0`, blank or unset sends legacy reports. `1` adds series data to `submit`, `sync` and `listen`. |

Leave the API URL and supplier key empty to switch submitting off. Use one supplier per WhatsApp session.

Sent per post: message ID, file name, **complete file path**, posting time, views, likes and number of replies. For a status
posted elsewhere, **the first 40 characters of its caption or text** replace name and path. Everyone who may see the
supplier in the dashboard can read them. Viewer IDs, sender IDs, phone numbers and reply texts are never sent.

While `listen` cannot read from WAHA, it reports that to statistics-api once per hour. The dashboard shows it until
the tool submits again without a failure.

Details: [docs/STATISTICS_API.md](docs/STATISTICS_API.md).

### WhatsApp series

When one `publish` command has multiple eligible files, the Publisher records each success locally with a shared ID
and its send position, even while series reporting is off. Skipped files, dry runs and failed sends add no parts.
Every multi-file attempt gets a fresh ID, including retries of remaining files and reposts with `--again`.
Single successes and older posts without recorded membership appear individually.

An enabled report includes every part of a series if any part was posted in the last 30 UTC days (today included)
or received a view during the submitted days. Each part carries its view count by UTC viewing day, with omitted
days counting as zero. The report still sends raw daily totals across all messages and each post's lifetime counters.
The Statistics API calculates series averages.

The publication lock lets view and reply collection continue while files are sent. If an enabled report cannot acquire
the lock while a batch is sending, it skips the upload. `submit` and `sync` exit with code 1 and can be run again
after the publication finishes. `listen` keeps recording and attempts its next upload at the next hourly slot.

Enable the switch only after the Statistics API at your configured URL supports the WhatsApp series upload from
#22174. Set `WAP_STATISTICS_SERIES=1` in the `.env` of every Publisher that sends to that supplier, then restart
their listeners together. A later legacy upload for the same supplier can restore raw daily views in the dashboard.

## Limits

- A file can have at most 37.5 MB, because WAHA accepts requests up to 50 MB. Larger videos are shrunk
  automatically if ffmpeg is installed and they are not longer than about 11 minutes. The original stays unchanged.
- If the folder contains an unsupported file, or a too large one that cannot be shrunk, `publish` names it
  and posts nothing.
- A file that was exported or compressed again counts as new, and so does a file that was posted on the phone.
- The audience is whatever the status privacy setting on your phone allows.
- WhatsApp does not report viewers who turned off read receipts.
- WhatsApp sends replies as normal chat messages, so `listen` receives every incoming message. It stores only
  replies to recorded statuses, with text and sender, in the local SQLite file. It never logs message texts, except the
  start of your own caption when the views of a status posted elsewhere cannot be updated.
- Viewers are stored as WhatsApp IDs, which can be anonymous (`@lid`), not as names.

Exit codes: 0 success, 1 failure, 2 invalid arguments, 130 interrupted.

## Development

```bat
git submodule update --init   :: contract/, test input only
tools\run_tests.bat
tools\run_integration_tests.bat
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## License

[MIT](LICENSE)
