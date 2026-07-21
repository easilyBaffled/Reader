from datetime import UTC, datetime

from audibleweb.db import get_connection, migrate
from audibleweb.watchdog import Watchdog


class _FakeWorker:
    def __init__(self, alive=True):
        self._alive = alive
        self.started = False

    def is_alive(self):
        return self._alive

    def start(self):
        self.started = True


def _insert_inflight(conn, job_id, heartbeat_at):
    now = "2026-07-20T00:00:00+00:00"
    conn.execute(
        "INSERT INTO jobs (id, status, input_type, input_value, created_at, "
        "updated_at, heartbeat_at) "
        "VALUES (?, 'generating', 'raw_text', 'x', ?, ?, ?)",
        (job_id, now, now, heartbeat_at),
    )
    conn.commit()


def test_watchdog_requeues_stale_job_and_respawns(tmp_path):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    migrate(conn)
    _insert_inflight(conn, "g", "2020-01-01T00:00:00+00:00")  # ancient heartbeat

    spawned = []

    def factory():
        w = _FakeWorker()
        spawned.append(w)
        return w

    wd = Watchdog(db_path, _FakeWorker(alive=True), tmp_path, factory)
    wd._check(conn)

    assert (
        conn.execute("SELECT status FROM jobs WHERE id='g'").fetchone()["status"]
        == "queued"
    )
    assert len(spawned) == 1 and spawned[0].started is True
    conn.close()


def test_watchdog_respawns_dead_worker_without_stale_jobs(tmp_path):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    migrate(conn)

    spawned = []

    def factory():
        w = _FakeWorker()
        spawned.append(w)
        return w

    wd = Watchdog(db_path, _FakeWorker(alive=False), tmp_path, factory)
    wd._check(conn)

    assert len(spawned) == 1 and spawned[0].started is True
    conn.close()


def test_watchdog_noop_when_worker_alive_and_heartbeat_fresh(tmp_path):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    migrate(conn)
    _insert_inflight(conn, "g", datetime.now(UTC).isoformat())  # fresh heartbeat

    spawned = []

    def factory():
        spawned.append(1)
        return _FakeWorker()

    wd = Watchdog(db_path, _FakeWorker(alive=True), tmp_path, factory)
    wd._check(conn)

    assert spawned == []
    assert (
        conn.execute("SELECT status FROM jobs WHERE id='g'").fetchone()["status"]
        == "generating"
    )
    conn.close()
