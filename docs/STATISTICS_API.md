# Statistics API Submission

How views, likes and replies get from this tool into the statistics dashboard. For setup, see the
[README](../README.md#statistics-api-optional). For how they are recorded, see
[STATUS_PUBLISHING.md](STATUS_PUBLISHING.md).

## Data flow

| Step | Project | What happens |
|---|---|---|
| 1 | `whatsapp-publisher` | Reads the SQLite file and sends one run |
| 2 | `statistics-api` | Checks the supplier key, stores posts and days |
| 3 | `statistics-dashboard` | Shows them at `/whatsapp/{id}` |

The request and response shapes live in `statistics-contract`. Here it is the submodule `contract/`, used by
the tests only. One supplier (type `whatsapp`, one key) stands for one WhatsApp session.

## When data is sent

| Command | Sends |
|---|---|
| `submit` | Once. Exit code 1 when it fails or when the settings are missing |
| `sync` | Once after updating the views, even if some posts failed, but not if WAHA is down. Exit code 1 when a post or the submit fails |
| `listen` | After its first view update, then every hour. A failure is logged as a warning and recording continues |

There is no immediate retry. The API updates existing rows, so the next run can repair a failed one. When the API
URL and supplier key are both empty, `sync` submits nothing and `listen` logs that once. When only one is set, every
command stops with an error.

The API accepts 60 submissions per hour per network address, shared with all other supplier tools.

## What is sent

`POST /api/v1/whatsapp/runs` with the header `X-Supplier-Key`:

| Field | Content |
|---|---|
| `fetched_at` | Time of the run, UTC |
| `posts` | `message_id`, `file_name`, `file_path`, `posted_at`, `views`, `likes`, `replies` |
| `daily` | `date`, `views`, `likes`, `replies` |

- A run covers the last 30 UTC days, today included, and only the session in `WAHA_SESSION`.
- Legacy reports select posts by posting time. Enabled reports can also include older members of a qualifying series
  and their views by UTC date. See [WhatsApp series](../README.md#whatsapp-series).
- `daily` counts a view, like or reply on the UTC day it was given.
- Days without views, likes or replies are sent as zeros, from the first post on. This lets a withdrawn like lower a
  day that was already sent.
- `likes` counts people, whatever the emoji.
- `replies` counts messages, so one person can count several times. Replies are recorded since 2026-12-24. For
  posts and days before 2026-12-25 without a recorded reply, null (unknown) is sent instead of 0.
- `file_path` is the complete path. For a [status posted elsewhere](STATUS_PUBLISHING.md#statuses-posted-elsewhere),
  `file_name` and `file_path` both hold **the first 40 characters of its caption or text**. Everyone who may see the
  supplier in the dashboard can read them.
- Viewer IDs, sender IDs, phone numbers and reply texts are never sent.

## Troubleshooting

| Message | Cause and fix |
|---|---|
| `WAP_STATISTICS_API_URL and WAP_STATISTICS_API_KEY are not set` | Fill in both in `.env` |
| `Statistics API rejected the run (401)` | The key is wrong. Create a new one with `tools\rotate_supplier_key.bat <id>` in `statistics-api` |
| `Statistics API rejected the run (403)` | The key belongs to another supplier type |
| `Statistics API rejected the run (422)` | Tool and API disagree on the format. The message names the fields |
| `Statistics API rejected the run (429)` | Too many submissions in this hour. The next run sends the data |
| `Statistics API unreachable` | The URL is wrong or the server is down |

New values in `.env` take effect after a restart of `listen`.

## Changing the format

Change `statistics-contract` first, then the API and the dashboard, then this tool. Afterwards update the
submodule and commit it:

```bat
git submodule update --remote contract
```

`tests/contract/test_contract.py` checks a generated run against the contract.

## Code

In `src/whatsapp_publisher/`: `submitter.py` (builds and sends the run), `collector.py` (hourly submit),
`store.py` (`stats`, `daily_counts`), `models.py` (`WhatsappRun`), `settings.py` (settings).
