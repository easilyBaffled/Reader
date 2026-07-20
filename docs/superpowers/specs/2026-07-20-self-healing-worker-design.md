# Self-Healing Worker — Design

**Date:** 2026-07-20
**Status:** Approved, ready for implementation plan

## Problem

The background worker (`audibleweb/worker.py`) is single-threaded and processes
one job at a time. Two failure modes were observed in production and neither
recovers on its own:

1. **Orphaned in-flight jobs survive restarts.** A job left in a non-terminal
   status (`generating`) since 2026-07-02 was still stuck after the server
   restarted on 2026-07-10. `CLAUDE.md` claims "intermediate-state resets to
   queued on startup" — this behavior is **not implemented**. `create_app`
   runs `migrate()` on boot but never requeues orphaned jobs.

2. **The poll loop dies silently on an unhandled exception.** On 2026-07-20 the
   worker claimed a job, logged `chunked into 244 segments`, then went silent
   for ~2h40m. A queued job submitted afterward was never claimed. Root cause:
   `_run_with_heartbeat` catches pipeline errors and calls `fail_job`, but
   `fail_job` itself is unprotected. When the job row was deleted from a Flask
   route mid-pipeline (`ON DELETE CASCADE`), a subsequent `fail_job` write hit
   `database is locked`; that exception propagated up through `_main`'s `while`
   loop, `conn.close()` ran, and the worker thread exited. Flask stayed up (UI
   still rendered), but no worker polled the queue.

**Note:** A per-request TTS timeout already exists — `kokoro.py:29`
`REQUEST_TIMEOUT_SEC = 120.0`, applied to the httpx client (all timeout
categories). No chunk hangs past ~120s/attempt. TTS timeout is **not** part of
this work.

## Goal

The worker self-heals from both failure modes, autonomously (no manual restart
required), while never double-processing a job or touching a deliberately
`paused` job.

## Job status model

- **In-flight (orphanable):** `extracting`, `normalizing`, `generating`,
  `publishing`
- **Terminal:** `done`, `failed`
- **Deliberate / not orphaned:** `paused` (user intent), `queued`

## Design

Three parts plus one shared helper.

### Shared: requeue helper (`audibleweb/pipeline/queue.py`)

```python
IN_FLIGHT_STATUSES = ("extracting", "normalizing", "generating", "publishing")

def requeue_job(conn, job_id, data_dir, *, reason: str) -> None:
    # Reset one orphaned in-flight job to queued for a clean re-run.
    #   DELETE FROM chunks WHERE job_id = ?         -> drop partial chunk rows
    #   UPDATE jobs SET status='queued', error=NULL,
    #       stage_detail=NULL, heartbeat_at=NULL, updated_at=?
    #   cleanup_job_audio(data_dir, job_id)         -> wipe partial WAVs
    # commit; log "requeued orphaned job (<reason>)"

def requeue_orphaned_jobs(conn, data_dir) -> int:
    # Requeue every job in IN_FLIGHT_STATUSES. Returns count. Leaves paused/
    # done/failed/queued untouched.
```

Requeue means **full re-run from `queued`**, not resume — partial chunk rows and
WAVs are cleared so regeneration starts clean. Matches the existing
"all-or-nothing per episode" design decision.

### A. Startup-requeue (`audibleweb/app.py` `create_app`)

After `migrate(conn)` and before `worker.start()`, call
`requeue_orphaned_jobs(conn, db_path.parent)` on the boot connection. This is
the `CLAUDE.md`-promised behavior. It clears orphans left by an unclean
shutdown or a previously-dead worker on every boot.

### B. Crash-proof poll loop (`audibleweb/worker.py`)

- In `_run_with_heartbeat`, wrap the `fail_job(...)` call in its own
  try/except so a failing `fail_job` (e.g. `database is locked`) cannot escape.
  Log it and move on.
- In `_main`'s `while not self._stop_event.is_set()` loop, wrap the
  claim + `_run_with_heartbeat` body in try/except. Any escaping exception is
  logged (`logger.exception`) and the loop `continue`s after a brief sleep
  (avoid hot-looping on a persistent error). **The poll thread can no longer
  die from any single job's failure.**
- Add `Worker.is_alive() -> bool`:
  `self._thread is not None and self._thread.is_alive()`.

### C. Watchdog thread (`audibleweb/watchdog.py`, new file)

A plain `threading.Thread` with its own sqlite connection and a `time.sleep`
loop — deliberately **not** on the worker's asyncio event loop, so a dead or
blocked worker cannot stop it.

Every `interval` (default 60s):

1. Query in-flight jobs whose `heartbeat_at` is NULL or older than
   `stale_after` (default 300s / 5m — 10 missed 30s heartbeats).
2. If any job is stale **OR** `worker.is_alive()` is false, the active worker
   is presumed wedged or dead:
   - Spawn a **fresh** `Worker` via a `worker_factory` closure (same config,
     engine, pronunciation, rss_extractor). Abandon the old worker's daemon
     thread — it dies with the process. Swap the watchdog's worker reference.
   - Requeue each stale job via `requeue_job(..., reason="stale-heartbeat")`.

   Handling stale-job and dead-thread together covers all three cases: dead
   thread, thread blocked forever on an `await`, and thread alive but the
   heartbeat task starved.

Ownership / lifecycle:
- `create_app` builds the `Worker`, starts it, then constructs the `Watchdog`
  with the worker + a `worker_factory` and starts it.
- `atexit` stops the watchdog; the watchdog stops its current worker.
- `app.extensions["worker"]` may become stale after a respawn — acceptable; the
  watchdog owns the live reference.

Why no false positives: `stitch_chunks` uses `asyncio.create_subprocess_exec` +
`await proc.communicate()` (non-blocking), so the heartbeat task keeps firing
during stitching. Only a genuinely stuck/dead worker lets a heartbeat go 5m
stale.

Why no double-processing: a 5m-stale heartbeat means the 30s heartbeat task is
dead, i.e. that job's worker context is gone. Respawning a fresh worker and
requeuing is safe. The abandoned daemon thread (if any) is stuck/idle and
cannot commit a conflicting `done`.

## Testing

- `test_queue.py`: `requeue_orphaned_jobs` resets in-flight → queued, clears
  chunk rows, wipes audio dir, and leaves a `paused` job untouched.
- `test_worker.py`: monkeypatch `fail_job` to raise → the poll loop survives and
  processes the next queued job.
- `test_watchdog.py`: (1) in-flight job with a stale `heartbeat_at` → one
  watchdog tick requeues it and a fresh worker is spawned; (2) worker thread
  killed → one tick respawns it.

## Files

- `audibleweb/pipeline/queue.py` — `IN_FLIGHT_STATUSES`, `requeue_job`,
  `requeue_orphaned_jobs`
- `audibleweb/app.py` — boot requeue + start watchdog
- `audibleweb/worker.py` — loop crash-isolation, `is_alive()`
- `audibleweb/watchdog.py` — new
- `tests/test_queue.py`, `tests/test_worker.py`, `tests/test_watchdog.py`

## Non-goals

- TTS request timeout (already exists).
- Resume-from-partial (requeue is full re-run by design).
- Multi-worker / concurrent jobs (out of scope; one-at-a-time is intentional).
