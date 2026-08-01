"""Flask application factory and process entrypoint."""

import atexit
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from flask import Flask, abort, send_from_directory

from audibleweb.api.routes import api_bp
from audibleweb.api.sse import sse_bp
from audibleweb.web.routes import web_bp
from audibleweb.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from audibleweb.db import get_connection, migrate
from audibleweb.engines.base import TTSEngine
from audibleweb.engines.kokoro import KokoroEngine
from audibleweb.log import setup_logging
from audibleweb.pipeline.queue import requeue_orphaned_jobs
from audibleweb.plugins import PluginRegistry
from audibleweb.watchdog import Watchdog
from audibleweb.worker import Worker

DEFAULT_DB_PATH = Path("data/audibleweb.db")
DEFAULT_PLUGINS_DIR = Path("plugins")
DEFAULT_PRONUNCIATION_PATH = Path("pronunciation.json")


def build_tts_engine(config: AppConfig) -> TTSEngine:
    if config.tts.engine == "kokoro":
        return KokoroEngine(
            base_url=config.tts.base_url,
            api_key=config.tts.api_key or "not-needed",
            max_parallel=config.tts.max_parallel,
        )
    raise ValueError(f"Unsupported TTS engine: {config.tts.engine!r}")


def create_app(
    db_path: str | Path | None = None,
    start_worker: bool = True,
    config: AppConfig | None = None,
    tts_engine: TTSEngine | None = None,
    pronunciation_path: str | Path | None = None,
    config_path: str | Path | None = None,
    plugins_dir: str | Path | None = None,
) -> Flask:
    app = Flask(__name__)

    db_path = Path(
        db_path or os.environ.get("AUDIBLEWEB_DB_PATH", DEFAULT_DB_PATH)
    ).resolve()
    conn = get_connection(db_path)
    migrate(conn)
    requeue_orphaned_jobs(conn, db_path.parent)
    conn.close()
    app.config["DB_PATH"] = db_path

    resolved_config_path = Path(config_path or DEFAULT_CONFIG_PATH)
    config = config or load_config(config_path=resolved_config_path)
    app.config["APP_CONFIG"] = config
    app.config["CONFIG_PATH"] = resolved_config_path
    app.config["PRONUNCIATION_PATH"] = Path(
        pronunciation_path or DEFAULT_PRONUNCIATION_PATH
    )
    plugin_registry = PluginRegistry()
    plugin_registry.load(Path(plugins_dir or DEFAULT_PLUGINS_DIR))
    app.extensions["plugin_registry"] = plugin_registry

    app.extensions["tts_engine"] = tts_engine or build_tts_engine(config)
    app.register_blueprint(api_bp)
    app.register_blueprint(sse_bp)
    app.register_blueprint(web_bp)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/audio/<path:filename>")
    def audio(filename: str):
        audio_dir = db_path.parent / "audio"
        if not (audio_dir / filename).is_file():
            abort(404)
        return send_from_directory(audio_dir, filename)

    @app.get("/feed.xml")
    def feed_xml():
        feed_path = db_path.parent / "feed.xml"
        if not feed_path.is_file():
            abort(404)
        return send_from_directory(db_path.parent, "feed.xml")

    if start_worker:
        import json as _json

        pronunciation_file = app.config["PRONUNCIATION_PATH"]
        pronunciation: dict[str, str] = {}
        if pronunciation_file.exists():
            pronunciation = _json.loads(pronunciation_file.read_text())

        def _build_worker() -> Worker:
            return Worker(
                db_path,
                config=config,
                engine=app.extensions["tts_engine"],
                pronunciation=pronunciation,
            )

        worker = _build_worker()
        worker.start()
        app.extensions["worker"] = worker

        watchdog = Watchdog(db_path, worker, db_path.parent, _build_worker)
        watchdog.start()
        app.extensions["watchdog"] = watchdog
        atexit.register(watchdog.stop)

    return app


def _lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # no packet actually sent; just picks the outbound interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _mdns_hostname() -> str | None:
    """This machine's Bonjour/mDNS name (e.g. 'reader'), or None if
    unavailable -- non-macOS, scutil missing, or lookup failed. Cosmetic
    banner info only; never raises, never blocks startup."""
    if shutil.which("scutil") is None:
        return None
    try:
        result = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def check_ffmpeg() -> None:
    """Exit with a clear error if ffmpeg isn't on PATH (required for audio stitching)."""
    if shutil.which("ffmpeg") is None:
        print(
            "ERROR: ffmpeg not found on PATH. AudibleWeb requires ffmpeg for "
            "audio stitching. Install it (e.g. `brew install ffmpeg`) and retry.",
            file=sys.stderr,
        )
        sys.exit(1)


def main() -> None:
    check_ffmpeg()
    config = load_config()
    setup_logging(config.logging)
    # Flask's debug reloader re-execs this whole script in a child process,
    # but the parent process also runs everything up to app.run() first --
    # without this guard the worker thread starts in both, so every job gets
    # claimed and processed twice in parallel (doubling TTS load and
    # corrupting chunk writes) until the next reload silently orphans it.
    start_worker = os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    app = create_app(config=config, start_worker=start_worker)
    if start_worker:
        banner = [
            "AudibleWeb running:",
            f"  http://localhost:{config.server.port}",
            f"  http://{_lan_ip()}:{config.server.port}  (same WiFi)",
        ]
        mdns_name = _mdns_hostname()
        if mdns_name:
            banner.append(
                f"  http://{mdns_name}.local:{config.server.port}  "
                f"(same WiFi, this Mac's name)"
            )
        print("\n".join(banner), flush=True)
    # threaded=True: the Queue tab holds open an SSE connection
    # (/api/jobs/<id>/stream) for as long as a job is active. Without this,
    # Werkzeug's dev server handles one connection at a time, so that single
    # open tab blocks every other request -- including job creation -- until
    # the job finishes.
    app.run(host=config.server.host, port=config.server.port, debug=True, threaded=True)


if __name__ == "__main__":
    main()
