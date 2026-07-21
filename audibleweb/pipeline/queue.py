"""Job audio artifact helpers: directory convention + cleanup on delete/fail."""

import logging
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

IN_FLIGHT_STATUSES = ("extracting", "normalizing", "generating", "publishing")


def job_audio_dir(data_dir: str | Path, job_id: str) -> Path:
    """Per-job directory where TTS chunk WAVs are written during synthesis."""
    return Path(data_dir) / "jobs" / job_id


def cleanup_job_audio(data_dir: str | Path, job_id: str) -> None:
    """Remove the job's audio chunk directory if it exists."""
    d = job_audio_dir(data_dir, job_id)
    if d.exists():
        shutil.rmtree(d)


def upload_dir(data_dir: str | Path, job_id: str) -> Path:
    """Per-job directory where uploaded source files (PDF/TXT/MD) are saved.

    Deliberately separate from job_audio_dir: that one is wiped by
    cleanup_job_audio on every failure (fail_job below), but a retry needs
    the original source file to still be there."""
    return Path(data_dir) / "uploads" / job_id


def cleanup_upload(data_dir: str | Path, job_id: str) -> None:
    """Remove the job's uploaded source file directory, if any."""
    d = upload_dir(data_dir, job_id)
    if d.exists():
        shutil.rmtree(d)


def fail_job(
    conn: sqlite3.Connection, job_id: str, error: str, data_dir: str | Path
) -> None:
    """Mark job as failed in DB and remove its audio chunk directory."""
    conn.execute(
        "UPDATE jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
        (error, datetime.now(UTC).isoformat(), job_id),
    )
    conn.commit()
    cleanup_job_audio(data_dir, job_id)


def requeue_job(
    conn: sqlite3.Connection, job_id: str, data_dir: str | Path, *, reason: str
) -> None:
    """Reset one orphaned in-flight job to 'queued' for a clean re-run.

    Drops partial chunk rows and WAVs so regeneration starts fresh (the
    pipeline is all-or-nothing per episode). The uploaded source file is left
    intact so a file/PDF job can re-extract. `reason` is logged.
    """
    conn.execute("DELETE FROM chunks WHERE job_id = ?", (job_id,))
    conn.execute(
        "UPDATE jobs SET status = 'queued', error = NULL, stage_detail = NULL, "
        "heartbeat_at = NULL, updated_at = ? WHERE id = ?",
        (datetime.now(UTC).isoformat(), job_id),
    )
    conn.commit()
    cleanup_job_audio(data_dir, job_id)
    logger.info("requeued orphaned job %s (%s)", job_id, reason)


def requeue_orphaned_jobs(conn: sqlite3.Connection, data_dir: str | Path) -> int:
    """Requeue every job stuck in an in-flight status (startup recovery).

    Leaves paused/done/failed/queued untouched. Returns the count requeued.
    """
    placeholders = ",".join("?" * len(IN_FLIGHT_STATUSES))
    rows = conn.execute(
        f"SELECT id FROM jobs WHERE status IN ({placeholders})", IN_FLIGHT_STATUSES
    ).fetchall()
    for row in rows:
        requeue_job(conn, row["id"], data_dir, reason="startup")
    return len(rows)
