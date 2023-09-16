# tg-study-and-flashcard-srs-bot

A production-grade Telegram bot that turns lecture PDFs, slide exports, Markdown files and pasted
notes into study decks, then quizzes you on a schedule computed by a faithful SuperMemo-2
implementation. Questions come in two flavours: free-response Q&A cards and four-option
multiple-choice cards with explanations. Every rating is persisted immediately, so a review can be
resumed after a restart or interrupted callback.

The bot is deliberately private: only Telegram user ids in `ALLOWED_USER_IDS` can talk to it. It
runs as one async Python process with SQLite in WAL mode, an APScheduler cron job for daily
reminders, and a single injectable HTTPX client for the OpenAI-compatible model endpoint.

## Features

- **Document to deck pipeline.** PDF text extraction with PyMuPDF, Markdown/TXT decoding, a 2 MB
  upload cap, 12,000-character chunks with 500-character overlap, and page counts.
- **Strict card generation.** The configured model is asked for a JSON object, the response is
  cleaned of code fences, validated with pydantic, deduplicated by normalised question, capped at
  `MAX_CARDS_PER_DOCUMENT`, and every multiple-choice card must have exactly four distinct options,
  an in-range answer index and an explanation. Long documents are read chunk by chunk (up to five
  12,000-character windows) so content after the first window still reaches the model.
- **Deterministic fallback.** If the provider is missing, slow, rate-limited or returns invalid
  JSON, the generator produces fill-in-the-blank cloze cards directly from document sentences and
  marks them with `source="fallback"` so the preview says so.
- **Exact SM-2 scheduling.** First success: 1 day, second: 6 days, then `round(interval * EF)`.
  A rating below 3 resets repetitions and interval to 1 day and counts a lapse, while still applying
  the ease formula. Ease is clamped at 1.3. Ratings map Again=2, Hard=3, Good=4, Easy=5.
- **Resumable quiz sessions.** Quiz state lives in SQLite (`quiz_sessions`, `session_items`). The
  FSM only remembers which card is on screen, so stale or duplicate callbacks are rejected instead
  of double-rating a card, and `/review <deck>` resumes an unfinished session after a restart.
- **Analytics.** `/stats` renders a 30-day rolling retention line and deck mastery bars as a PNG
  (cards with an interval of at least 21 days divided by the deck total), with readable no-data
  charts instead of exceptions.
- **Daily reminders.** An APScheduler cron job runs at `REVIEW_HOUR:REVIEW_MINUTE` in `TZ`,
  notifies only users with due cards, suppresses duplicates per user per day through a persistent
  ledger, and isolates per-user send failures.
- **Private by default.** Allowlist middleware covers messages and callback queries; every callback
  is answered, even on the deny path.

## Architecture

```mermaid
flowchart TD
    TG[Telegram Bot API] -->|long polling| DP[aiogram Dispatcher]
    DP --> MW[AccessMiddleware<br/>allowlist + services injection]
    MW --> CR[common router]
    MW --> DR[decks router]
    MW --> QR[quiz router]
    MW --> SR[stats router]
    MW --> FR[fallback router]

    DR --> EX[nlp.card_generator.extract_text]
    EX --> PDF[PyMuPDF]
    EX --> TXT[Markdown / TXT decode]
    DR --> GEN[CardGenerator]
    GEN --> LLM[AsyncLLMClient<br/>OpenAI-compatible API]
    GEN --> FB[Extractive cloze fallback]

    DR --> DS[DeckStore]
    QR --> QS[QuizStore]
    QR --> CS[CardStore]
    QR --> SM2[srs.sm2_engine]
    SR --> CH[analytics.charts<br/>matplotlib Agg]
    SR --> CS
    SR --> DS

    DS --> DB[(SQLite WAL)]
    QS --> DB
    CS --> DB
    RS[ReminderStore] --> DB

    JOB[DailyReviewJob<br/>APScheduler cron] --> CS
    JOB --> RS
    JOB -->|due reminders| TG

    DP --> EH[Global error handler]
```

The application is composed in `bot/factory.py`. Handler routers are built per dispatcher through
`build_router()` functions, the services container is attached by middleware, and all outbound HTTP
traffic for the model goes through `services/llm.py`.

## Quiz FSM

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> WaitingFile: /new
    WaitingFile --> Preview: document extracted and cards drafted
    WaitingFile --> WaitingFile: invalid file or short notes
    Preview --> Preview: Regenerate
    Preview --> Creating: Create deck
    Preview --> Idle: Cancel
    Creating --> Idle: deck saved

    Idle --> PreviewingAnswer: /review or Review button
    PreviewingAnswer --> AwaitingRating: Show answer (Q&A card)
    PreviewingAnswer --> McqAnswering: question shown (MCQ card)
    McqAnswering --> McqAnswering: option chosen, explanation shown
    McqAnswering --> PreviewingAnswer: Next card
    AwaitingRating --> PreviewingAnswer: Again / Hard / Good / Easy
    AwaitingRating --> Finished: last card rated
    McqAnswering --> Finished: last card answered
    PreviewingAnswer --> Finished: /cancel or End session
    Finished --> PreviewingAnswer: Review again
    Finished --> Idle: All decks
    WaitingFile --> Idle: /cancel
    Preview --> Idle: /cancel
    Finished --> Idle: /cancel
```

## Bot commands

| Command | What it does |
| --- | --- |
| `/start` | Welcome text, feature summary and command list. |
| `/help` | Full command reference, rating map and workflow notes. |
| `/new` | Starts the upload state; accepts a PDF, Markdown or TXT document, or pasted notes. |
| `/decks` | Paginated deck list showing card and due counts; each deck opens a detail view. |
| `/review` | Without arguments shows due decks; `/review <deck name or id prefix>` starts or resumes a session. |
| `/due` | Lists only decks with cards due right now and offers a Start review button per deck. |
| `/stats` | Text summary plus the retention and mastery PNG. |
| `/delete` | Paginated deck deletion list; always asks for confirmation. |
| `/cancel` | Leaves any upload or quiz state and clears transient FSM data. |

## Inline buttons

| Callback data | Button | Behaviour |
| --- | --- | --- |
| `upload:create` | Create deck | Persists the previewed cards as a new deck. |
| `upload:regen` | Regenerate | Re-runs generation on the stored extracted text. |
| `upload:cancel` | Cancel | Clears the upload state and edits the message. |
| `deck:page:<n>` | Previous / Next | Moves between deck list pages, clamped to bounds. |
| `deck:open:<id>` | Deck title | Opens deck detail with counts and actions. |
| `deck:cards:<id>:<n>` | Browse cards | Paginated card browser with delete buttons. |
| `deck:delete:<id>` | Delete deck | Asks for confirmation before removing a deck. |
| `card:delete:<id>` | Delete card n | Asks for confirmation before removing a card. |
| `confirm:yes` | Yes, delete | Performs the pending deletion. |
| `confirm:no` | Cancel | Abandons the pending deletion and offers a way back. |
| `delete:page:<n>` | Previous / Next | Paginates the `/delete` deck picker. |
| `quiz:start:<deck>:<mode>` | Review due / Practice all | Creates or resumes a session and sends the first card. |
| `quiz:show:<sid>` | Show answer | Reveals the answer plus Again/Hard/Good/Easy buttons. |
| `quiz:rate:<sid>:<q>` | Again / Hard / Good / Easy | Persists the rating, advances or finishes the session. |
| `quiz:mcq:<sid>:<i>` | A / B / C / D | Answers a multiple-choice card immediately and shows feedback. |
| `quiz:next:<sid>` | Next card / See results | Advances after MCQ feedback or shows the summary. |
| `quiz:end:<sid>` | End session | Completes the open session early with a summary. |
| `stats:refresh` | Refresh | Recomputes the text summary and renders a fresh PNG. |

All buttons are handled by typed aiogram `CallbackData` factories; raw callback strings are never
split by hand. Every callback path calls `callback.answer()`, including stale and denied paths.

## Quickstart

Requirements: Python 3.11 or newer, a Telegram bot token from @BotFather, and the numeric Telegram
user ids that should be allowed.

```bash
git clone https://github.com/Aria-Abbasi/tg-study-and-flashcard-srs-bot.git
cd tg-study-and-flashcard-srs-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# edit .env: BOT_TOKEN, ALLOWED_USER_IDS and optionally the model endpoint.
# For a local run set DATABASE_PATH=./data/study.db; /data is the container default.
python main.py --check
python main.py
```

The same flow is available through Make:

```bash
make install          # creates .venv and installs .[dev]
make test             # ruff-friendly pytest run with the venv interpreter
make check            # validates configuration and exits without network
make run              # starts long polling
make docker-up        # builds and starts the compose stack
```

The bot works without a model key: leave `OPENAI_API_KEY` empty and the deterministic extractive
fallback generates cloze cards. Add a key to enable the richer Q&A and multiple-choice cards.

## Environment

All settings are read once in `config.py` through `Settings.from_env()`, which loads `.env` only
when no explicit mapping is supplied. Validation errors name the offending variable and stop the
process before any network call.

| Variable | Default | Purpose |
| --- | --- | --- |
| `BOT_TOKEN` | none (required) | Telegram bot token; `main.py --check` fails without it. |
| `ALLOWED_USER_IDS` | none (required) | Comma-separated numeric Telegram user ids allowed to use the bot. |
| `DATABASE_PATH` | `/data/study.db` | SQLite file; parent directories are created automatically. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API root; `/chat/completions` is appended. |
| `OPENAI_API_KEY` | empty | Bearer token; empty disables model calls and uses the fallback. |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model id sent with every completion request. |
| `REVIEW_HOUR` | `9` | Hour of the daily reminder in `TZ` (0-23). |
| `REVIEW_MINUTE` | `0` | Minute of the daily reminder in `TZ` (0-59). |
| `TZ` | `UTC` | IANA time zone for the reminder schedule and date rendering. |
| `MAX_CARDS_PER_DOCUMENT` | `20` | Hard cap on generated cards per deck (1-50). |
| `MAX_UPLOAD_BYTES` | `2097152` | Upload cap enforced before and after download. |
| `LLM_TIMEOUT_SECONDS` | `60` | Per-request HTTPX timeout for model calls. |
| `LLM_MAX_RETRIES` | `3` | Total attempts for transient model failures (1-10). |
| `LOG_LEVEL` | `INFO` | Root log level: DEBUG, INFO, WARNING, ERROR or CRITICAL. |
| `LOG_JSON` | `false` | Emit one JSON object per log line when true. |
| `ENVIRONMENT` | `production` | Free-form deployment label included in startup logs. |

## Data model

SQLite is opened with `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000` and
`synchronous=NORMAL`. Schema changes are ordered migrations recorded in `schema_migrations`; there
is no ORM and no `create_all`.

| Table | Columns that matter |
| --- | --- |
| `decks` | `id`, `user_id`, `title`, `source_name`, `card_count`, `created_at`. |
| `cards` | `id`, `deck_id`, `question`, `answer`, `explanation`, `options_json`, `correct_index`, `kind`, `ease_factor`, `interval_days`, `repetitions`, `lapses`, `due_at`, `created_at`, `last_reviewed_at`. |
| `reviews` | `id`, `card_id`, `rating`, `reviewed_at`, `prev_interval`, `next_interval`, `prev_ease`, `next_ease`. |
| `quiz_sessions` | `id`, `user_id`, `deck_id`, `mode`, `started_at`, `completed_at`, `answered`, `correct`. |
| `session_items` | `(session_id, card_id)` primary key, `position`, `answered_at`, `rating`. |
| `review_reminders` | `(user_id, sent_on)` primary key, `sent_at`; the once-per-day ledger. |

Timestamps are ISO-8601 UTC strings. New cards are due immediately. Deleting a deck cascades to its
cards, reviews, sessions and session items through foreign keys. A rating writes the card state,
the review row and the session counters in one transaction.

## SM-2 details

For a rating `q` (0-5), the ease factor becomes:

```text
EF' = EF + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
EF' = max(1.3, EF')
```

The next interval uses the ease factor the card had before this review:

| Situation | Next interval |
| --- | --- |
| `q < 3` | 1 day, repetitions reset to 0, lapse counter incremented |
| first success (`q >= 3`, repetitions was 0) | 1 day |
| second success | 6 days |
| later successes | `round(previous_interval * previous_ease)`, minimum 1 day |

The due date is exactly `now + interval` days in UTC. `is_due` treats a missing due date as due, and
`retention_rate` reports the share of ratings at or above 3 (0.0 for an empty history).

## Privacy

- The bot is allowlisted. Users outside `ALLOWED_USER_IDS` receive a single denial message or a
  callback alert and no feature handler runs.
- Uploaded documents are held in memory while text is extracted and cards are drafted. Only the
  extracted text excerpts are sent to the OpenAI-compatible endpoint configured through
  `OPENAI_BASE_URL`; no other network service is contacted.
- The database stores deck titles, card text, ratings and timestamps on the host volume. Review
  reminders are the only proactive messages the bot sends.
- Set `OPENAI_API_KEY` empty to keep document text entirely local; the fallback generator then
  derives cloze cards without any outbound model request.
- Logs include user ids and error context; API keys are never logged and document text is not
  written to logs during normal operation. JSON logging is opt-in through `LOG_JSON`.
- No telemetry, advertising or analytics service is embedded. Delete a deck through `/delete` to
  remove its cards and review history.

## Deployment

```bash
cp .env.example .env
# fill BOT_TOKEN and ALLOWED_USER_IDS
docker compose up -d --build
docker compose logs -f bot
```

The image runs as an unprivileged user, stores the database in the named volume
`tg-study-and-flashcard-srs-bot-data` mounted at `/data`, and uses the compose healthcheck
`python main.py --check` to verify configuration without touching Telegram. Run exactly one bot
instance per token: polling and the reminder cron are designed for a single process. Back up the
SQLite file by copying it while the process is stopped, or checkpoint WAL first. The daily reminder
time and time zone are controlled by `REVIEW_HOUR`, `REVIEW_MINUTE` and `TZ`; APScheduler is
configured with `coalesce=True` and `max_instances=1` so a missed run does not fan out.

## Testing

The suite is fully offline and deterministic. It builds real aiogram `Update` objects, records
outgoing Bot API methods with a custom `BaseSession`, drives the production dispatcher through
`await dispatcher.feed_update(bot, update)`, injects an explicit clock, and replaces every model
call with `httpx.MockTransport`. No token, network access, sleep or real filesystem outside
`tmp_path` is required.

```bash
python -m pytest -q
ruff check .
python main.py --check
```

Thirty-five test functions cover SM-2 formulas and clamping, PDF/TXT extraction and chunk overlap,
LLM JSON validation, duplication and fallback, HTTP retries with backoff, upload preview and deck
creation, HTML escaping, quiz ratings and persistence, MCQ right/wrong paths, stale and foreign
callbacks, session resumption, no-due handling, reminder filtering and idempotency, per-user failure
isolation, chart rendering, mastery counts, stat refresh, pagination bounds, card and deck deletion
confirmation, configuration validation and allowlist denial.

## Project layout

```text
tg-study-and-flashcard-srs-bot/
├── analytics/
│   └── charts.py             # retention and mastery PNG rendering
├── bot/
│   ├── factory.py            # bot, dispatcher, commands, error handler
│   ├── keyboards.py          # typed CallbackData factories and keyboards
│   ├── middlewares.py        # allowlist + services injection
│   ├── quiz_session.py       # resumable session orchestration
│   ├── services.py           # dependency container and analytics helpers
│   ├── states.py             # UploadDocument and QuizStates
│   ├── texts.py              # HTML-escaped user-facing copy
│   ├── ui.py                 # edit/answer helpers
│   └── handlers/             # common, decks, quiz, stats, fallback routers
├── db/
│   ├── database.py           # WAL connection, migrations, transactions
│   ├── models.py             # typed row dataclasses
│   ├── deck_store.py         # decks, browsing, mastery, deletion
│   ├── card_store.py         # due queries, atomic review persistence
│   ├── quiz_store.py         # sessions, items, completion
│   └── reminder_store.py     # once-per-day reminder ledger
├── nlp/
│   └── card_generator.py     # extraction, validation, dedupe, fallback
├── scheduler/
│   └── daily_review.py       # APScheduler cron job and report
├── services/
│   └── llm.py                # retrying OpenAI-compatible JSON client
├── srs/
│   └── sm2_engine.py         # pure SM-2 functions
├── tests/                    # offline pytest suite and fake Telegram session
├── config.py                 # the only module that reads the environment
├── logging_setup.py          # text or JSON logging
├── time_utils.py             # UTC ISO-8601 helpers
├── main.py                   # polling entrypoint and --check mode
├── Dockerfile
├── docker-compose.yml
├── Makefile
├── pyproject.toml
└── README.md
```

## License

MIT. See [LICENSE](LICENSE).
