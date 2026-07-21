from audibleweb.db import get_connection, migrate
from audibleweb.pipeline.queue import requeue_job, requeue_orphaned_jobs


def _insert_job(conn, job_id, status):
    now = "2026-07-20T00:00:00+00:00"
    conn.execute(
        "INSERT INTO jobs (id, status, input_type, input_value, created_at, updated_at) "
        "VALUES (?, ?, 'raw_text', 'x', ?, ?)",
        (job_id, status, now, now),
    )
    conn.commit()


def test_requeue_orphaned_resets_in_flight_and_spares_others(tmp_path):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    migrate(conn)
    _insert_job(conn, "g", "generating")
    _insert_job(conn, "p", "publishing")
    _insert_job(conn, "paused", "paused")
    _insert_job(conn, "done", "done")

    n = requeue_orphaned_jobs(conn, tmp_path)

    assert n == 2
    statuses = {
        r["id"]: r["status"]
        for r in conn.execute("SELECT id, status FROM jobs").fetchall()
    }
    assert statuses == {
        "g": "queued",
        "p": "queued",
        "paused": "paused",
        "done": "done",
    }
    conn.close()


def test_requeue_job_clears_chunks_audio_and_heartbeat(tmp_path):
    db_path = tmp_path / "t.db"
    conn = get_connection(db_path)
    migrate(conn)
    _insert_job(conn, "g", "generating")
    conn.execute(
        "UPDATE jobs SET heartbeat_at = '2026-07-20T00:00:00+00:00', "
        "stage_detail = 'x', error = 'boom' WHERE id = 'g'"
    )
    conn.execute(
        "INSERT INTO chunks (job_id, chunk_index, text, status, created_at, updated_at) "
        "VALUES ('g', 0, 'x', 'done', ?, ?)",
        ("2026-07-20T00:00:00+00:00", "2026-07-20T00:00:00+00:00"),
    )
    conn.commit()
    audio = tmp_path / "jobs" / "g"
    audio.mkdir(parents=True)
    (audio / "chunk_000.wav").write_bytes(b"wav")

    requeue_job(conn, "g", tmp_path, reason="test")

    assert (
        conn.execute("SELECT COUNT(*) FROM chunks WHERE job_id='g'").fetchone()[0] == 0
    )
    assert not audio.exists()
    row = conn.execute(
        "SELECT status, heartbeat_at, stage_detail, error FROM jobs WHERE id='g'"
    ).fetchone()
    assert row["status"] == "queued"
    assert row["heartbeat_at"] is None
    assert row["stage_detail"] is None
    assert row["error"] is None
    conn.close()
