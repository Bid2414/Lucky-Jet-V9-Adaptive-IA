LUCKY JET V9 ADAPTIVE IA — FADEHOST BUILD02
========================================

This package is a FadeHost deployment adaptation of the newest supplied V9
Build06 engine. It does not depend on Replit.

FILES
-----
main.py                       V9 prediction, Telegram and API engine
static/index.html              Separate responsive Telegram Mini App interface
v9_registry.py                Append-only round/prediction/outcome registry
v9_backtest.py                 Chronological registry backtests
v9_app_storage.py              Local integrity-checked backup/restore adapter
wsgi.py                        Gunicorn WSGI entry point
start_v9.sh                    Single-worker launcher
requirements.txt               Lean runtime dependencies, including Gunicorn
requirements-advanced.txt      Optional ML/PostgreSQL dependencies

FADEHOST SETUP
--------------
1. Upload/extract the complete ZIP while preserving the static/ folder.
   The Mini App is served from static/index.html at both / and /miniapp.
2. Create a FadeHost App (Python) from this repository.
3. Set the Start command to:
      bash start_v9.sh
4. Leave Build command empty for the lean install. FadeHost installs
   requirements.txt automatically.
5. Set these environment variables in FadeHost Settings -> Environment:

   BOT_TOKEN=your Telegram bot token
   WEBHOOK_URL_BASE=https://your-app-name.fadehost.app
   GAMEDATA365_API_KEY=your GameData365 API key

   Optional Parse.bot fallback:
   PARSE_API_KEY=...
   PARSE_API_URL=...       (or PARSE_SCRAPER_ID and PARSE_ENDPOINT)
   PARSE_HTTP_METHOD=GET   (or POST, according to your Parse endpoint)
   PARSE_ORDER=oldest_first or newest_first when timestamps are incomplete

   Optional dedicated PostgreSQL (must be a NEW, V9-only database):
   LUCKY_JET_V9_DATABASE_URL=postgresql://...
   LUCKY_JET_V9_REQUIRE_POSTGRES=1

   Do not set a shared generic DATABASE_URL. The engine reads PostgreSQL only
   from LUCKY_JET_V9_DATABASE_URL to avoid importing another project's data.

6. Deploy. Telegram webhook registration is performed and verified at startup.

PERSISTENT DATA AND CLEAN START
-------------------------------
The initial data path is:
   /data/lucky_jet_v9_fadehost_clean/data_v9
Backups are written to:
   /data/lucky_jet_v9_fadehost_clean/backups

Both are on FadeHost's persistent /data volume. The new installation does not
import data_v8, Build05/Build06 legacy folders, Replit App Storage, old
feedback_history.pkl, pending.pkl, or any generic/shared database.
Learning starts from new rounds and feedback received after this deployment.
The local backup adapter keeps the newest 10 verified snapshots and checks
SHA256 before restoring missing files. It never overwrites existing files.

DATA SOURCES AND POLLING
-----------------------
GameData365 is primary; Parse.bot is a configured fallback. The collector runs
independently of prediction requests, stores unique round events and preserves
provider round IDs/timestamps when the provider supplies them.

GameData365's /v1/meta endpoint is queried at startup. The currently published
free key allows 300 requests/month and the last 50 results; the 10,000-request
plan is advertised at about one request every four minutes. The collector
reserves at most 40% of the remaining monthly request quota; the rest is left
for user-triggered predictions and other calls. With a 300-request free key,
that budget produces roughly one collector call every six hours. A short poll
cannot be sustained on that plan, and its 50-result history window can leave
unrecoverable holes between polls. The registry records provider gaps and
estimates gaps caused by a history window that no longer overlaps the last
stored round.

The interval can be explicitly set with LUCKY_JET_V9_COLLECTOR_INTERVAL_SECONDS,
but only set a short interval after checking both the API request quota and
history window. One successful API call consumes one request. A 30-second
interval is not the default; with the 40% quota reserve it generally requires
at least a 500,000-request monthly plan. The collector requests up to 1,000
rounds per history page, but GameData365 lowers this to the history window of
the account's plan.

Hourly and 10x+/20x+/30x+ analytics use provider timestamps only. If a source
returns no usable timestamp, the round is retained but is not assigned a
fabricated hour. Historical hour classifications are descriptive, not a
prediction or guarantee about the next round.

MODES AND ACCESS
----------------
2X-10X: 2x–10x
Grosse Cote: 2x–30x
Ultra: 5x–100x; prediction is not locked behind 60 Ultra feedbacks. Feedback
volume changes the displayed evidence level, not whether a prediction exists.
Assurance and reliability are independent multiplier estimates; no artificial
ordering or minimum gap is imposed.

The permanent owner/admin ID is fixed in the engine: 5898261434.
All other accounts receive temporary access only. Available quick durations
include 5, 6, 7 days/one week, 1, 2, 3 and 6 months, 1 year, or a custom period.
Every Mini App API route and the Telegram prediction/feedback paths check access.

OCR and manual round entry are removed. Prediction history is fetched from the
configured APIs. The user can still submit the actual maximum multiplier as
feedback after a prediction; this is feedback, not prediction input.

OPTIONAL ADVANCED ML
--------------------
The lean requirements avoid loading scikit-learn/XGBoost/LightGBM into a
256-MB free container. The statistical engine remains active without them.
For a paid plan with sufficient memory, set the FadeHost Build command to:
   pip install -r requirements-advanced.txt
This enables the optional ML backends and dedicated PostgreSQL driver.

RESOURCE WARNING
----------------
FadeHost's free app plan has 256 MB RAM and the web address sleeps when idle.
It is suitable for a basic deployment test, not reliable continuous collection
or the full advanced-ML runtime. For an always-on collector, use a paid plan;
FadeHost Starter currently provides 1 GB RAM and an always-on web address.

VALIDATION STATUS
-----------------
BUILD02 serves the Mini App from the separate static/index.html file. Its visual theme is midnight navy (#080F20), electric cyan (#12D9F5), and Ultra purple (#8B5CF6). The Python UI string was removed from main.py; both / and /miniapp serve the static file.

The package is statically compiled and the local registry/storage test suite is
run before delivery. A live Telegram token, live GameData365/Parse.bot keys,
FadeHost deployment, real API quota, and production backup restore cannot be
verified from this workspace; these require the user's FadeHost environment.
