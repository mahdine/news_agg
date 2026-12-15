# "Same story posted N times" — diagnosis + restore playbook

## Diagnosis (in this order; each root cause is independent — fixing one layer does not close the others)

1. **State diff across the suspect commits.** `git fetch origin && git log --oneline origin/main`, find the state commits bracketing the duplicate posts, `git show <sha>:state.json` for each, and diff `seen` / `stories` / `history` / `posts` between adjacent commits with Python (JSON), not by eye.
   - A post with NO `stories` row → its signature was empty (step 2).
   - The posting run's `seen` gained a uid of a DIFFERENT source than an earlier post of the same article → cross-source dup (uids are source-scoped by design; the cross-run safety net is the story layer, not `seen`).
   - Caps matter: `seen` caps at 3000 and `stories` at 300 — an old uid/row may have been evicted; absence of a row is evidence only within the window.
   - **Cluster membership:** `_archive` marks the lead's uid AND every member's uid in the posting run. Diff `seen` between the state commit just before the posting run and the posting run's own commit — the added uids ARE the cluster. This is how you spot a within-run false merge (e.g. an unrelated social post clustered with the announcement because the announcement's signature was tiny). Read `at://` members back via the public Bluesky API: `https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread?uri=at://<did>/app.bsky.feed.post/<rkey>&depth=0` → `record.text` + `embed`.
   - **Locating the run's commit:** a new `stories` row's `at` ≈ the posting run's state-commit time (remember_story runs during publish; the commit lands at run end). `git log --since/--until` parses dates in the LOCAL timezone, not UTC — for a UTC window grep the `state: <UTC>` commit subjects instead.
   - Channel-post content (Persian title, url, label, topics, `message_id`) is already in `posts` — map channel message → pid there first; don't fetch t.me post pages (often 403/blocked from this host).

2. **Reproduce the signature from the REAL feed entry.** `curl -sL` the source's FEED url with a browser UA, extract the `<item>` whose link matches, and run `cluster.signature_of` over the item text the fetcher would build (title + summary) — not just the article `<title>`, since the signature is built from `Item.text` at collect time. Then check two failure shapes:
   - **Empty/tiny signature:** <3 surviving tokens (stopword + len<3 + digit filters) → no dedupe footprint at all; 3–4 tokens → overlap/min() is noisy both ways (false within-run merges with any post sharing a product name, cross-run misses).
   - **Unicode punctuation:** the token regex only knows ASCII hyphen/dot, so non-breaking/en-dash characters (U+2010–U+2015, U+2212 — vendor feeds use non-breaking hyphens in product names) split version tokens: `GPT‑6.3` → `gpt` + `6.3`, which never matches another source's ASCII `gpt-6.3` (measured 0.25 raw vs 0.67 cross-run similarity after dash normalization — the split was the whole miss).
   The text signatures are built from differs per source (see SKILL.md "Item text per source") — e.g. HN external links are title-only, so a weak title has no body to fall back on.

3. **Run timing from the Actions logs** (retrieval in running-and-deploying.md). For each run note created_at, started_at, and the checkout "resolved to <sha>" line. A run that queued long (slow runner or concurrency slot) starts on trigger-time state: if the earlier run's post is absent from that state AND step 2 left no footprint, it re-posts. Verify the workflow at that commit has BOTH the concurrency group and the `sync main` step — the group serializes runs but does NOT refresh their state; only the sync does.

4. Only propose fixes after all three; name which bug (empty signature / cross-source uid / stale state / unicode split) each fix closes. Quantify before proposing: compute the exact pairwise similarity between the stored story sigs and the reproduced item sig — with AND without the proposed normalization — and quote the numbers. Never lower `SIMILARITY` without simulating the candidate threshold over the real ~300 story rows first (measure the false-positive rate). Status of candidate fixes (check before re-proposing): unicode-dash normalization in `signature_of` is still worth doing as 2 lines of tokenization hygiene, but the user explicitly rejected it AS THE dedup strategy (whack-a-mole — a new normalization variant every day); the flat "last ~10 posted titles" guard inside `summarize` was rejected because duplicates can sit 17+ posts back — the dedup window must be time-based, not count-based (72h lexical; the semantic window was later extended to 7d by user decision — see below). The leading direction was an embedding-based **semantic layer**: see "Semantic dedup layer" below — probe verified, full-corpus calibration DONE (thresholds measured), IMPLEMENTED 2026-12-14 (`src/semantic.py` + gate in `publish()` + `embeddings.json` sidecar + `translate.same_story` tiebreak — see as-built below). Normalized version tokens / IDF-weighted overlap remain soft-signal options if the lexical layer ever needs a second signal.

## Semantic dedup layer — calibrated on the full corpus, IMPLEMENTED (thresholds measured; as-built below)

Lexical signatures cannot separate "same event" from "same topic" at any threshold safe for both: measured same-event cross-source sig overlap was 0.20–0.30 (0.375 title-only) — under the 0.42 hard filter. User direction: class-level semantic mechanism, not per-case normalization; every proposal must carry measurements from the project's own data.

Verified probe recipe (works from this host):
- `POST https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents`, `x-goog-api-key` header, body `{"requests": [{"model": "models/gemini-embedding-001", "content": {"parts": [{"text": T}]}, "outputDimensionality": 256}]}`; from this machine route via `GEMINI_HTTP_PROXY` (privoxy on 127.0.0.1:8118); Actions (US) needs no proxy. One batch call handles dozens of texts, but free-tier limits bite at replay scale: sustained ~2 batches of 50 texts/min through the shared proxy IP → 429s. Pace batches ≥15 s apart, back off 10→60 s over a few retries, and checkpoint the vector cache to disk after every batch so an interrupted replay resumes. Production footprint (~1–2 calls/run) stays comfortably under limits.
- Measured separation (9 labeled English source titles): same-event pairs 0.86–0.89; a reaction post about the same event 0.74–0.80; different-story pairs — including the dangerous same-company/same-day pair (model announcement vs revenue slowdown) — 0.53–0.68. Real but thin; one cluster is not a threshold.
- Anti-bot challenge pages ("Just a moment...", "Attention Required!") embed as near-duplicates of each other — never embed scraped page text as corpus; feeds are the source of truth for item text.

Calibration replay — DONE on the full corpus (334 stored Persian `posts[*].title`s → 55,611 pairs, gemini-embedding-001@256d). Method: dump state.json from origin/main → embed every unique stored title (disk-cache the vectors — the rate limit is the cost, not the calls) → pairwise cosine → audit anchors, distribution, and the top-30 pairs BY HAND: both the zero-false-positive verdict above 0.88 and the band's mixed verdict came from reading titles, not numbers alone. Pure Python sufficed (venv has no numpy; 334×334 ≈ 30 s) — no ANN, no numpy, no DB at this scale.

Measured against the channel's own ground truth:
- Duplicate triple (same model launch, three outlets, 26 h apart): 0.896–0.954 — the 26 h pair scores 0.923, confirming the time-based window covers what a recent-N count would miss.
- Distinct-same-company pair (revenue-slowdown vs model-launch, 3 h apart): 0.605–0.706 — never reaches the band.
- Distribution: p50 0.602 · p90 0.667 · p95 0.688 · p99 0.733 · p99.9 0.808 · max 0.954. Counts: ≥0.80 → 69 · ≥0.85 → 25 · ≥0.88 → 12.
- ≥0.88: 12/12 true duplicates, ZERO false positives (nearest false-positive-shaped pair sits at 0.866).
- 0.82–0.88 band is MIXED: true double-posts (0.848–0.866) AND same-entity-different-event pairs (0.837–0.866 — platform migration vs platform outage; two different legal cases at one company). No single threshold separates them — the empirical justification for the LLM tie-break tier.

Thresholds — model-pinned to gemini-embedding-001@256d; recalibrate via this replay on any embedding-model change. The as-built gate logs every decision (score + matched pid) as INFO lines in the run log — that log is the re-check data source for ~2 weeks after launch (a scorecard/`--explain` surface was deferred; add one only if the logs prove insufficient):

| Layer | Threshold | Behavior |
|---|---|---|
| Hard drop | ≥ 0.88 | drop, reuse the existing story |
| Tie-break band | 0.82–0.88 | LLM "same story?" on THAT pair (two titles in, yes/no out) via `translate.same_story` — fail-open: no answer → the post goes |
| Pass | < 0.82 | lexical dedupe only |

Historical value on this corpus: ~10–12 surplus duplicate posts of 334 (~3.5%) would have been suppressed — the triple plus earlier same-story two-hour-repeat clusters that lexical dedup missed.

Design constraints — as built (deviations from the discussion noted):
- Check pre-publish — after `summarize` (Persian title exists), BEFORE `state.register_post` (a blocked candidate consumes no pid); block path = `_archive` + skip, same as the lexical recheck (NOT `count_skip` — dedup, not editorial SKIP). Chosen candidates only: ~1 embedding call per run; the post path reuses the gate's vector, so indexing a new story costs no extra call.
- Vectors in a sidecar `embeddings.json` (256-dim float16+base64 ≈ 700 B/story via `struct` format "e" — the `array` module has NO float16 typecode; 7d window ≈ 80 KB), 168h TTL, cap 150; store the model id with vectors — a model rename invalidates the index by design, re-embed the window only (1 batch call). publish.yml commits it alongside state.json (existence-guarded `git add` — `bash -e` kills the step on a missing-path add); the worker never writes it.
- ~~Text-hash cache~~ — NOT built, NOT needed as designed: the gate runs only on selected publish candidates (never on hourly re-collection), so an unposted item is embedded at most once per run in which it reaches publish. Add a cache only if embed volume ever grows.
- Fail-open: any embedding/tiebreak/index error → lexical-only dedup, never block a post (same philosophy as `_pretranslate`); covered by regression test.
- Two-tier threshold: ≥ hard → drop; soft band → LLM tie-break on the specific pairs the index surfaces (NOT a flat recent-N list). Scores surface in run-log INFO lines (scorecard tab deferred).
- No external DB (Supabase et al.) for vectors: the window is ~50 vectors (~1 ms brute force) and state.json is loaded every run anyway — a DB only adds a network hop to the state path. Git+JSON uniquely provides the per-run commit audit trail the dedup playbooks diagnose with, zero credentials/infra, and the worker's file-handoff isolation; Supabase free tier additionally pauses after ~1 week idle, turning a pipeline outage into a manual-recovery double outage. Revisit triggers: >~50k vectors, multi-channel shared memory, or user-facing semantic search — and even then prefer a derived, rebuildable SQLite before an external DB.

## As-built (2026-12-14) + regression pattern
- `src/semantic.py` — constants (`EMBED_MODEL`/`EMBED_DIM`/`HARD` 0.88/`SOFT` 0.82/`WINDOW_H` 168/`MAX_ENTRIES` 150), `SemanticIndex` (load/save/add/best; float16+base64 via `struct` format "e"), `embed`/`embed_one` (batchEmbedContents via `translate._GEMINI_CLIENT or client`; 429 → one 15s retry, then fail-open), `is_duplicate` (best-2 → hard/band/pass; every exception caught → False).
- Window decision 2026-12-15 (user): the semantic window is 7d, deliberately longer than the 72h lexical window — news diversity is high, so a follow-up to the same story within a week is not new news. Anchor: GitHub Sponsors pair (msgs 1900/1967, 95h apart, cosine 0.879 — the second post explicitly referenced the first incident, yet was posted because 95h > the old 72h window). Capacity: ~16 posts/day × 7 ≈ 112 entries < cap 150.
- `src/translate.py` — `SAME_PROMPT` + `same_story()`: generateContent on the configured model chain, temperature 0, maxOutputTokens 8, verdict = startswith("بله"/"yes"); never raises (fail-open).
- `src/main.py` — index load in `main()` (fail-open); `sem_index.save()` next to `state.save()` (dry-run saves neither; a save failure never breaks the run); gate in `publish()` between the model-SKIP check and `images.resolve`; `sem_index.add(pid, title, vec)` after both post paths (dry-run + real).
- Regression pattern (scratch script, deleted after use per project convention): disk-cache the REAL title vectors once (the rate limit is the cost, not the calls) → assert verdicts on known corpus pairs WITHOUT LLM (the 26h-apart duplicate pair scores hard-block; the same-company/different-story pair scores below-soft with no LLM call) and with `translate.same_story` monkeypatched at the module attribute (a band pair → mock-no → post; another band pair → mock-yes → block) + index unit tests (TTL, cap, model mismatch, float16 roundtrip) + ONE live embed call. No LLM quota spent in tests.
- First production run creates `embeddings.json` and the workflow commits it; the index starts empty, so protection accrues from the first new post. After ~2 weeks, read the run-log gate lines (every decision logs score + matched pid) and recalibrate only on evidence.

## Restore an erased post record

A late run's commit step resets to origin/main and overwrites `state.json` with state built on its stale base — records committed in the meantime get erased while the channel message stays alive (message_id gap). Restore by editing the state on origin/main with a NEW pid:

1. `git fetch origin`; base everything on `origin/main` state.json (pull first — the local tree is usually stale; parallel sessions touch this repo).
2. `posts[str(new_pid)] = {label, pool, topics, title[:120], url, at, votes: {}, message_id, chat_id}` — values from the channel post / the earlier run's log.
3. Bump `next_post_id` past the new pid.
4. Re-insert the `history[]` row at its chronological position (title = first sentence of the Persian post; `score: 0.0` when unknown — it then sorts out of the weekly-digest ranking, which is the honest state for a restored record).
5. Add the `stories[]` row the current code would have written (`{sig, at, url: url_key}`) so the 72h dedup window still protects the story against a 4th post.
6. Regenerate the scorecard with the project venv: `scorecard.generate(State(path), config, config_text, ROOT/"scorecard.html")` with config yaml-loaded from config.yaml.
7. Commit + push (summary + approval first, per standing rules), then verify the NEXT run preserved the record: after its state commit lands, re-read `posts` on origin/main.
