"""Watchdog thread: recovers a wedged or dead worker without a restart.

Runs on its own OS thread (deliberately NOT the worker's asyncio loop) so a
blocked or dead worker cannot stop it. Every `interval` seconds it looks for
in-flight jobs whose heartbeat has gone stale. A stale heartbeat (or a dead
worker thread) means the active worker is wedged, so it spawns a fresh worker
via `worker_factory` and requeues the stale jobs for a clean re-run.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from audibleweb.db import get_connection
from audibleweb.pipeline.queue import IN_FLIGHT_STATUSES, requeue_job
from audibleweb.worker import Worker

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SEC = 60.0
DEFAULT_STALE_AFTER_SEC = 300.0


class Watchdog:
    def __init__(
        self,
        db_path: str | Path,
        worker: Worker,
        data_dir: str | Path,
        worker_factory: Callable[[], Worker],
        *,
        interval: float = DEFAULT_INTERVAL_SEC,
        stale_after: float = DEFAULT_STALE_AFTER_SEC,
    ):
        self.db_path = db_path
        self.data_dir = data_dir
        self._worker = worker
        self._worker_factory = worker_factory
        self.interval = interval
        self.stale_after = stale_after
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="audibleweb-watchdog", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._worker.stop()

    def _run(self) -> None:
        conn = get_connection(self.db_path)
        try:
            while not self._stop.is_set():
                try:
                    self._check(conn)
                except Exception:
                    logger.exception("watchdog check failed; continuing")
                self._stop.wait(self.interval)
        finally:
            conn.close()

    def _stale_job_ids(self, conn: sqlite3.Connection) -> list[str]:
        cutoff = (datetime.now(UTC) - timedelta(seconds=self.stale_after)).isoformat()
        placeholders = ",".join("?" * len(IN_FLIGHT_STATUSES))
        rows = conn.execute(
            f"SELECT id, heartbeat_at FROM jobs WHERE status IN ({placeholders})",
            IN_FLIGHT_STATUSES,
        ).fetchall()
        return [
            row["id"]
            for row in rows
            if row["heartbeat_at"] is None or row["heartbeat_at"] < cutoff
        ]

    def _check(self, conn: sqlite3.Connection) -> None:
        stale = self._stale_job_ids(conn)
        if not stale and self._worker.is_alive():
            return
        # A stale in-flight heartbeat (or a dead thread) means the active
        # worker is wedged or gone. Requeue the stale jobs and replace the
        # worker with a fresh one. The old daemon thread, if any, is abandoned
        # and dies with the process; it is stuck/idle and cannot claim work.
        logger.warning(
            "watchdog: worker wedged/dead (stale=%d, alive=%s); respawning",
            len(stale),
            self._worker.is_alive(),
        )
        for job_id in stale:
            requeue_job(conn, job_id, self.data_dir, reason="stale-heartbeat")
        self._worker = self._worker_factory()
        self._worker.start()
