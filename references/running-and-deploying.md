# Running, dispatching, verifying

## Manual dispatch
- `POST /repos/mahdine/news_agg/actions/workflows/publish.yml/dispatches` (or the numeric workflow id) body `{"ref":"main"}` → 204. NOT `POST /repos/.../dispatches` — that is repository_dispatch and 422s without `event_type`. Token: GCM `get` — invoke as `printf 'protocol=https\nhost=github.com\n\n' | git-credential-manager.exe get` and read the `password=` line from stdout (the bash `<<<` here-string does NOT reach GCM; a pipe does).
- Poll `GET /actions/runs?per_page=2` for status/conclusion/head_sha. A full run takes ~1–3 min once a runner is up; runner queue time is unbounded (an hour+ has happened).
- **Identify the run's `head_sha` against `git log --oneline` before assuming a parallel session pushed**: worker iv/feedback pushes and your own E2E test pushes also land on main within seconds of a dispatch — an unfamiliar sha is usually your own artifact, so resolve it (`git log -1 <sha>`) before suspecting another session.

## Reading run logs
- `curl -sL -H "Authorization: token <t>" -o <file> https://api.github.com/repos/mahdine/news_agg/actions/runs/<id>/logs` — the URL 302s to a signed download; urllib mangles the signature following the redirect, curl -sL does not.
- **Windows path pitfall**: bash `$TMPDIR`/`/tmp` values are passed to native curl/python untranslated (MSYS conversion is off) → curl exit 23 or the file landing somewhere unexpected. Convert before handing to native tools: `S=$(cygpath -w "$TMPDIR/logs-<id>")` and pass `$S\\file` (or the literal `C:\...` path) to curl/python.
- The zip contains per-step files (`publish/6_run bot.txt` etc.); step 3 is `sync main`.

## Diagnosing failed runs (weekly cron + manual)
- Failed runs in the last N days: `GET /actions/runs?per_page=40` → filter `conclusion == "failure"` + `created_at` in window (GCM token; dump JSON to a file before parsing — Persian `display_title` values carry control characters).
- Logs: **run-level endpoint only** (`/actions/runs/<id>/logs` → zip, `curl -sL`). The job-level endpoint (`/actions/jobs/<id>/logs`) 403s "Must have admin rights" even with a push-capable token.
- Classify each failure BEFORE touching code: **(a) transient** (network reset, timeout, one-off third-party feed 403, runner flake — note it, no code change; the `telegram._call` retry already covers transport flakes) / **(b) recurring code bug** → implement the fix / **(c) data-source** (dead feed, broken dep, expired URL) → propose in the report; fix only if it is a one-line config change.
- Fixes go on a FRESH branch `fix/ci-<YYYY-MM-DD>-<slug>` off `origin/main` (fetch first; the user works parallel sessions in this repo); `git add` only the changed files (untracked parallel-session files stay alone); commit on the branch. **Never push or merge** — the user approves the report first («کامیت و پوش شود»).
- A weekly Hermes cron job does exactly this (Fridays 09:00 Asia/Tehran, continuity on, report delivered to the user); its full instructions live in the Hermes home dir as `ci-weekly-instructions.md`, referenced from the cron prompt (not in this repo).
- Example (2026-12-15, run 49607962170): first post died on `httpx.ConnectError: [Errno 104] Connection reset by peer` in `telegram._call` → transient at the time; fixed structurally with the 3-attempt TransportError retry (commit 6384236). A feed `403` like Import AI's is a WARNING only — it does not fail the run.

## Cron schedule (cron-job.org)
- Job expression `23 5-21 * * *` runs in the **Asia/Tehran** timezone: 5:23–21:23 Tehran = 01:53–17:53 UTC. Dispatches therefore land at minute **:53 UTC, not :23**.
- Before declaring the timer broken: fetch /actions/runs and check created_at against that pattern (hour range in Tehran, :53 UTC minute). "Missing" :23-UTC dispatches are simply outside the schedule — the false alarm cost a needless manual dispatch.

## Outage: why did posts stop (nothing in the channel for hours/days)
The heartbeat of a successful run is the `state: <UTC>` commit on origin/main. Diagnose in this order:
1. `git fetch origin && git log origin/main --format="%h %ci %s" -8` → the newest `state:` commit's timestamp is the last successful run. If it is hours stale, the pipeline is down.
2. Fetch `GET /actions/runs?per_page=15` — GCM token first; if GCM 401s (a stale/truncated stored OAuth entry), fall back to `.env` `GITHUB_TOKEN` (works for reads). Dump the JSON to a file before parsing — Persian `display_title` values carry control characters that break terminal-piped JSON.
3. **No runs at all (hours of silence)** → the dispatch side (cron-job.org) is dead, most commonly because the GitHub API token stored in the job was revoked/rotated: dispatches 401 and no run is ever created. This machine CANNOT verify cron-job.org without the user's login (no saved vault login; the console needs a session) — ask the user to check the job's run history in console.cron-job.org for auth errors and to rotate the token with a fine-grained PAT for `mahdine/news_agg` with `Actions: read & write`.
4. **Runs exist but fail** → read the log and distinguish: a failure in the FINAL Pages-deploy step only ("Fetching artifact metadata failed", "No artifacts named github-pages") is a transient GitHub-side flake — the bot post may still have gone out; verify via that run's state commit and the "ارسال شد" line in the bot step. Real failure = no state commit AND no "ارسال شد" — then read the failing step.
5. Recovery by manual dispatch: token order GCM OAuth (full perms) → .env PAT (usually lacks Actions scope → 401/403 on the dispatch POST). If both are refused, the user must supply a new Actions-capable token; do not keep retrying.

## Local code tests
- Anything importing `src.main` needs the project venv: `.venv/Scripts/python.exe` from the repo root (the execute_code kernel interpreter lacks project deps such as trafilatura and fails at import).
- Dedup regression pattern: construct `Item`s (src.models), run `cluster.build(...)` then `main._drop_repeats(items, state.recent_stories(now), state.recent_story_url_keys(now))` against a COPY of the real state.json with the suspect story row removed (simulates pre-post state). Assert: (a) same URL with `.html` dropped, (b) same story dropped, (c) unrelated story kept, (d) fuzzy-signature match still works for strong titles. Delete the test script after (repo has no tests/ dir).
- Local dry-run: `.venv/Scripts/python.exe -m src.main --dry-run` — no Telegram calls, state not saved, but it still fetches all feeds (watch for 429s).
- A local dry-run may show 403s on Gemini, hn.algolia.com, or feeds: this machine's residential IP is sometimes blocked (Google answers with a 403 HTML error page, not a JSON API error). Confirm with a raw curl using the key — same failure = network, not code; the Actions network is unaffected, so do not "fix" working code for it.

## Commit discipline for state.json edits
- Before committing any state.json edit, check `/actions/runs` for an in-progress run: its commit step fetches, resets to origin/main, then overwrites `state.json` with state built from ITS checkout — a state edit pushed while a run is in flight gets silently clobbered (same mechanism as the erase in the restore playbook). If a run is in progress, wait for it to finish, then re-apply the edit to the fresh state.
- A local run is a production run: same `.env`, same bot, same channel — test posts go to the owner's private chat, get deleted via deleteMessage after, and are tracked by pid/message_id if they slip into the channel.
