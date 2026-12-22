# WhatsApp Publisher

Command line tool that posts images to your WhatsApp status through a local
[WAHA](https://waha.devlike.pro/) server and records views and likes in a SQLite file.

## Requirements

- Windows with [uv](https://docs.astral.sh/uv/)
- A running WAHA server using the WEBJS engine, with a session that is logged in (status `WORKING`)

Python packages: `httpx`, `pydantic`, `websockets`.

## Setup

1. Run `install.bat`.
2. Copy `.env.example` to `.env` and fill in the WAHA URL, API key, session name and database path.
3. Open the WAHA dashboard (`<WAHA_URL>/dashboard`), start the session and scan the QR code with your phone.

## Usage

```bat
start.bat publish "D:\path\to\images" --dry-run
start.bat listen
start.bat publish "D:\path\to\images"
start.bat sync
start.bat stats
```

| Command | What it does |
|---|---|
| `publish <folder>` | Posts all jpg, jpeg and png files one after another, in filename order. `--dry-run` only lists them. |
| `listen` | Records likes as they arrive and updates views every 5 minutes, until you press Ctrl-C. |
| `sync` | Updates the views of all posts from the last 24 hours once. |
| `stats` | Prints views and likes per post. |

**Start `listen` before you publish and keep it running.** WAHA reports likes only as live events, so
likes given while `listen` is not running can be lost. Views can be fetched at any time during the 24 hours.

If posting fails, `publish` stops. Check on your phone whether the last image went online, then run the
same command again: files recorded in the last 24 hours are skipped.

Details: [docs/STATUS_PUBLISHING.md](docs/STATUS_PUBLISHING.md).

## Limits

- The audience is whatever the status privacy setting on your phone allows.
- WhatsApp does not report viewers who turned off read receipts.
- Viewers are stored as WhatsApp IDs, which can be anonymous (`@lid`), not as names.

Exit codes: 0 success, 1 failure, 2 invalid arguments, 130 interrupted.

## Development

```bat
tools\run_tests.bat
tools\run_integration_tests.bat
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## License

[MIT](LICENSE)
