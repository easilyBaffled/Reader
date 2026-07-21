# Progress & Learnings

This file maintains context between autonomous iterations.
**READ THIS FIRST** to understand recent decisions and roadblocks.

---

## Recent Context (Last 3 Iterations)

<!-- This section is a rolling window - keep only the last 3 entries -->
<!-- Move older entries to archive.md -->

### Iteration: reader-h8j.4 [Self-Healing Worker] Watchdog thread + wiring (closed)
NEW `audibleweb/watchdog.py` + `audibleweb/app.py` (start_worker block) + NEW
`tests/test_watchdog.py` (3 tests). 350 total (+3). No new deps. EPIC reader-h8j DONE.

Key decisions:
- Followed plan docs/superpowers/plans/2026-07-20-self-healing-worker.md Task 4 verbatim (TDD).
- `Watchdog(db_path, worker, data_dir, worker_factory, *, interval=60, stale_after=300)`
  on own OS thread (daemon), NOT worker asyncio loop — a dead/blocked worker loop
  must not disable recovery.
- `_check`: gather stale in-flight jobs (heartbeat NULL or < now-stale_after). If none
  AND worker.is_alive() → noop. Else requeue stale (reason="stale-heartbeat") + respawn
  via factory. Old daemon thread abandoned (stuck/idle, can't claim, dies with process).
- `_stale_job_ids` string-compares ISO heartbeat_at < cutoff — safe since all timestamps
  are `datetime.now(UTC).isoformat()` (lexicographic == chronological for fixed-offset UTC).
- Wired into create_app: extracted `_build_worker()` closure (captures db_path/config/
  engine/pronunciation), used for BOTH initial worker + factory. atexit now registers
  `watchdog.stop` (calls `worker.stop` internally) instead of worker.stop directly.
- 3 tests use `_FakeWorker` (is_alive/start/started flag) + `_check(conn)` directly —
  no real thread/sleep, deterministic. Covers: stale→requeue+respawn, dead-worker→respawn
  (no stale), alive+fresh→noop.

Roadblock: SAME 8 PRE-EXISTING format-dirty files (core/pipeline.py, kokoro.py, stitch.py,
web/routes.py, test_kokoro/test_pipeline/test_publishers/test_web_ui). Not mine — my 3
files format-clean. Left them (Single Focus). Future: `ruff format .` sweep needed.

Files: audibleweb/watchdog.py (new), audibleweb/app.py (modified), tests/test_watchdog.py (new).

### Iteration: reader-h8j.3 [Self-Healing Worker] Startup-requeue wiring (closed)
`audibleweb/app.py` boot block + `tests/test_app.py` (append). 1 new test (347 total). No new deps.

Key decisions:
- Followed plan docs/superpowers/plans/2026-07-20-self-healing-worker.md Task 3 verbatim (TDD).
- `create_app` boot: after `migrate(conn)`, before `conn.close()`, call
  `requeue_orphaned_jobs(conn, db_path.parent)` — orphaned in-flight jobs
  (extracting/normalizing/generating/publishing) reset to queued on every boot,
  BEFORE any worker starts. data_dir = db_path.parent (matches audio/ + uploads/ convention).
- Runs unconditionally (not gated on start_worker) — a fresh `create_app` with
  start_worker=False still recovers orphans; worker gating is orthogonal.
- Test `test_create_app_requeues_orphaned_jobs_on_boot`: inserts a 'generating' job,
  calls create_app(start_worker=False), asserts status=='queued'. Self-contained
  _FakeEngine (silence WAV) — no real TTS/Kokoro.
- Ruff-formatted app.py: fixed PRE-EXISTING long line (L48 db_path assignment) from the
  9-file dirty list — it's a file I touched, so left it better. Single Focus respected
  (only my file, no unrelated sweeps).
- reader-h8j.4 (watchdog) is the last epic task, independently ready.

Files: audibleweb/app.py (modified), tests/test_app.py (modified).

### Iteration: reader-h8j.2 [Self-Healing Worker] Crash-proof worker loop + is_alive() (closed)
`audibleweb/worker.py` + `tests/test_worker.py` (append). 2 new tests (346 total). No new deps.

Key decisions:
- Followed plan docs/superpowers/plans/2026-07-20-self-healing-worker.md Task 2 verbatim (TDD).
- `Worker.is_alive() -> bool`: `self._thread is not None and self._thread.is_alive()`.
  Watchdog (reader-h8j.4) consumes this to detect a dead/wedged worker thread.
- Isolated `fail_job` in `_run_with_heartbeat`'s `except Exception`: nested try so a
  failing fail_job (e.g. sqlite "database is locked") is logged, not re-raised — the
  heartbeat/pipeline error path can never kill the loop.
- Crash-proofed `_main` poll loop: wrapped each iteration body in `try/except Exception`
  → log + `asyncio.sleep(poll_interval)` + continue. One bad job (RSS poll, claim,
  run) no longer tears down the worker thread. `_stop_event`/graceful shutdown intact
  (outer `while not self._stop_event.is_set()` unchanged, `finally: conn.close()` kept).
- Test `test_worker_loop_survives_failing_fail_job`: monkeypatches run_pipeline (raises)
  AND fail_job (raises) → job stays 'queued', re-claimed each poll; asserts is_alive True
  and seen>=2. Proves no single job kills the thread.
- Unblocks reader-h8j.4 (watchdog thread + wiring).

Roadblock: `ruff format --check .` still flags same 9 PRE-EXISTING unrelated files
(app.py/core/pipeline.py/kokoro.py/stitch.py/web/routes.py/test_kokoro/test_pipeline/
test_publishers/test_web_ui). Not mine — my 2 files pass. Left them (Single Focus).
Future: someone should `ruff format .` sweep those.

Files: audibleweb/worker.py (modified), tests/test_worker.py (modified).

---

## Active Roadblocks

<!-- No current roadblocks -->

---

## Project Learnings

Patterns, gotchas, and decisions that affect future work:

### Conventions established by the scaffold
- DB path: `data/audibleweb.db` (gitignored), override via `AUDIBLEWEB_DB_PATH` env var
  — use this for tests via `create_app(db_path=tmp_path / "test.db")`.
- New schema changes = new `audibleweb/migrations/00N_description.sql` file, NOT edits
  to 001_initial.sql. db.migrate() picks up anything with version > current
  PRAGMA user_version.
- Eng D2: vendored TTS-pipeline utilities go in `audibleweb/lib/` (not `core/`) to
  avoid a naming collision with docs/design.md's existing `core/` module names
  (core/pipeline.py, core/job_queue.py etc. per docs/design.md sec 11). Don't create
  a top-level `core/` package for vendored voice/cleaning/chunking code — use `lib/`.
- Eng D13: Flask app stays fully sync. Background work happens in a separate worker
  thread with its own asyncio event loop (reader-z4v/eng-T3). Routes never await —
  they read/write the `jobs`/`chunks` SQLite tables and the worker thread polls them.
- Feedback loop is wired and green: `uv run pytest`, `uv run ruff check .`,
  `uv run ruff format --check .` — keep all three passing before every commit.
- `audibleweb/extractors/base.py` (reader-8f2.3) is THE shared core abstraction
  for all 4 extractors: `Article`, `Extractor` Protocol, `ExtractionError`,
  `derive_title()`, `make_article()`. reader-8f2.14 (web.py) and reader-8f2.15
  (rss.py) should import from here, not redefine. PyMuPDF (`fitz`) added via
  `uv add pymupdf` — that pattern (uv add updates pyproject.toml + uv.lock
  together) works fine for adding new extractor/engine deps going forward
  (trafilatura/httpx/feedparser for 8f2.14/8f2.15).
- `audibleweb/lib/voice.py` (reader-tt4) is ready for reader-8f2.4 (kokoro
  engine): `parse_voice_spec(str) -> VoiceSpec` (raises `InvalidVoiceSpecError`)
  + `mix_weighted_blend(buffer_a, weight_a, buffer_b, weight_b) -> bytes`. Added
  `pydub` dep (`uv add pydub`); ffmpeg already on PATH so pydub WAV export/overlay
  works out of the box.
- `audibleweb/engines/{base,kokoro}.py` (reader-8f2.4) is ready for reader-8f2.10
  (queue.py wiring): `TTSEngine` Protocol (`synthesize(text, voice, speed) ->
  bytes` raw WAV, `list_voices() -> list[str]`) + `KokoroEngine(base_url, model=,
  api_key=, max_parallel=, client=)`. `KokoroEngine.synthesize` raises
  `InvalidVoiceSpecError` (from lib/voice.py) for bad voice specs and
  `KokoroEngineError` after retries exhaust. Added `httpx` dep (`uv add httpx`)
  — mock TTS in tests via `httpx.MockTransport`, no real server needed
  (tests/test_kokoro.py pattern). `apply_phoneme_hints` is NOT in kokoro.py —
  re-scoped to reader-8f2.12 (normalize.py), see that section + archive.md.
- `audibleweb/publishers/{base,local,github_pages}.py` + `audibleweb/core/feed.py`
  (reader-8f2.6) ready for reader-8f2.10 (queue wiring): `Publisher` Protocol +
  `Episode` dataclass + `episode_slug()` in publishers/base.py;
  `FeedConfig`/`generate_feed()`/`validate_feed()` in core/feed.py;
  `LocalPublisher(data_dir, base_url, feed_config)` and
  `GitHubPagesPublisher(repo, token, work_dir, branch=, feed_config=,
  remote_url=)`. Caller fills `Episode.public_url`/`file_size_bytes` from
  `publish()`'s return + the MP3's `stat().st_size` before calling
  `update_feed()`. Test gh-pages pushes against a local bare repo
  (`git init --bare -b gh-pages`) via `remote_url=` override — no live network.
- `audibleweb/pipeline/stitch.py` (reader-8f2.5) ready for reader-8f2.10 (queue
  wiring): `stitch_chunks(chunk_paths: list[Path], output_path: Path) ->
  float` (returns duration_sec). New `pipeline/` package — put
  reader-8f2.10's queue.py and reader-8f2.12's normalize.py here too (not
  `core/`), matching the issue titles' naming, not design.md sec11's
  `core/tts.py`/`core/pipeline.py` (core/pipeline.py already exists as the
  reader-z4v stub and stays — `pipeline/` is for the new per-stage modules).
  Raises `StitchError`.
- `audibleweb/config.py` (reader-8f2.9) is ready for reader-8f2.10 (queue
  wiring) and reader-8f2.7.1 (settings endpoint): `load_config(config_path=
  Path("config.yaml"), env_path=Path(".env")) -> AppConfig` with sections
  `feed/voice/tts/publisher/extraction/normalization/server` matching
  docs/design.md sec 8. Secrets (`publisher.token`, `tts.api_key`,
  `extraction.jina_api_key`, `normalization.llm_api_key`, `server.api_key`)
  come from `.env` (`_ENV_OVERRIDES`), never from config.yaml in practice —
  any future code that serializes `AppConfig` back to config.yaml (e.g.
  reader-8f2.7.1's PUT /api/settings) MUST exclude these 5 fields.

- `audibleweb/pipeline/normalize.py` (reader-8f2.12) ready for queue wiring:
  `normalize_text(text, config, *, _client=None) -> str` (async). Skip if
  `config.llm_enabled=False` or `base_url=""` or `model=""`. Any LLM error →
  returns original text (never raises). Chunks by paragraph (2000 chars).
  Imports from `audibleweb.config.NormalizationConfig`. No new deps.

- `audibleweb/extractors/web.py` (reader-8f2.14) ready for queue wiring:
  `WebExtractor(jina_fallback=True, jina_api_key="", _client=None)`. httpx for
  HTML fetch (not trafilatura.fetch_url — httpx gives clean HTTPError for
  "Could not fetch URL"). trafilatura.extract(..., output_format="python") for
  extraction. Jina Reader: `https://r.jina.ai/{url}`. Tests mock via
  httpx.MockTransport + `unittest.mock.patch("trafilatura.extract")`.

### Vendoring sources (local paths, confirmed to exist)
- `/Users/Daniel.Michaelis/abogen/abogen/chunking.py` — source for reader-8f2.2
  (done — see closed iteration above).
- `/Users/Daniel.Michaelis/abogen/abogen/{kokoro_text_normalization.py,
  normalization_settings.py,llm_client.py}` — source for reader-8f2.12
  (lib/text_normalization.py, slimmed per reader-8f2.2's scope decision above);
  `apply_phoneme_hints` portion goes to reader-8f2.4 (engines/kokoro.py) instead.
- `/Users/Daniel.Michaelis/abogen/abogen/word_substitution.py` — source for
  reader-8f2.1 (lib/cleaning.py).
