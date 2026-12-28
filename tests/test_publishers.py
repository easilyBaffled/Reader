import asyncio
import subprocess
from datetime import UTC, datetime

import pytest

from audibleweb.core.feed import FeedConfig, validate_feed
from audibleweb.publishers.base import Episode, episode_slug, site_name
from audibleweb.publishers.github_pages import (
    GitHubAuthError,
    GitHubPagesPublisher,
    GitHubPagesPublisherError,
    _is_auth_failure,
)
from audibleweb.publishers.local import LocalPublisher


def run(coro):
    return asyncio.run(coro)


FEED_CONFIG = FeedConfig(
    title="My Reading Feed", link="https://example.com", description="d"
)


def _episode(**overrides):
    defaults = dict(
        title="Article Title",
        published=datetime(2026, 6, 13, 10, 0, 0, tzinfo=UTC),
        duration_sec=120,
        source_url="https://source.example/article",
        public_url="https://example.com/audio/2026-06-13-article-title.mp3",
        file_size_bytes=1024,
    )
    defaults.update(overrides)
    return Episode(**defaults)


# --- episode_slug --------------------------------------------------------------


def test_episode_slug_sanitizes_title():
    slug = episode_slug("Hello, World! 2026", datetime(2026, 6, 13, tzinfo=UTC))
    assert slug == "2026-06-13-hello-world-2026"


def test_episode_slug_falls_back_to_date_when_title_has_no_alnum():
    slug = episode_slug("!!!", datetime(2026, 6, 13, tzinfo=UTC))
    assert slug == "2026-06-13"


# --- site_name ------------------------------------------------------------------


def test_site_name_strips_www_prefix():
    assert site_name("https://www.example.com/article") == "example.com"


def test_site_name_keeps_domain_without_www():
    assert site_name("https://example.com/article") == "example.com"


def test_site_name_preserves_port():
    assert site_name("https://example.com:8080/article") == "example.com:8080"


def test_site_name_falls_back_to_raw_url_when_unparseable():
    assert site_name("not a url") == "not a url"


def test_site_name_empty_for_none_or_blank():
    assert site_name(None) == ""
    assert site_name("") == ""


# --- LocalPublisher --------------------------------------------------------------


def test_local_publisher_publish_copies_audio_file(tmp_path):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"audio-bytes")
    publisher = LocalPublisher(tmp_path / "data", "http://localhost:5000", FEED_CONFIG)

    url = run(publisher.publish(_episode(), audio_src))

    assert url == "http://localhost:5000/audio/2026-06-13-article-title.mp3"
    dest = tmp_path / "data" / "audio" / "2026-06-13-article-title.mp3"
    assert dest.read_bytes() == b"audio-bytes"


def test_local_publisher_strips_trailing_slash_from_base_url(tmp_path):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"audio-bytes")
    publisher = LocalPublisher(tmp_path / "data", "http://localhost:5000/", FEED_CONFIG)

    url = run(publisher.publish(_episode(), audio_src))

    assert url == "http://localhost:5000/audio/2026-06-13-article-title.mp3"


def test_local_publisher_update_feed_writes_valid_feed(tmp_path):
    publisher = LocalPublisher(tmp_path / "data", "http://localhost:5000", FEED_CONFIG)

    url = run(publisher.update_feed([_episode()]))

    assert url == "http://localhost:5000/feed.xml"
    feed_path = tmp_path / "data" / "feed.xml"
    validate_feed(feed_path.read_text())  # no raise


# --- GitHubPagesPublisher ----------------------------------------------------------


def _git(*args: str, cwd) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def bare_repo(tmp_path):
    """A local bare repo with a seeded gh-pages branch, standing in for the GitHub remote."""
    bare = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "-b", "gh-pages", str(bare)],
        check=True,
        capture_output=True,
    )
    _git("init", "-b", "gh-pages", cwd=seed)
    (seed / "README.md").write_text("seed")
    _git("add", "-A", cwd=seed)
    _git(
        "-c",
        "user.name=seed",
        "-c",
        "user.email=seed@test",
        "commit",
        "-m",
        "init",
        cwd=seed,
    )
    _git("remote", "add", "origin", str(bare), cwd=seed)
    _git("push", "origin", "gh-pages", cwd=seed)
    return bare


def _publisher(work_dir, bare_repo, repo="testuser/testrepo", token=""):
    return GitHubPagesPublisher(
        repo=repo,
        token=token,
        work_dir=work_dir,
        feed_config=FEED_CONFIG,
        remote_url=str(bare_repo),
    )


def _show(bare_repo, path: str) -> bytes:
    result = subprocess.run(
        ["git", "--git-dir", str(bare_repo), "show", f"gh-pages:{path}"],
        capture_output=True,
        check=True,
    )
    return result.stdout


def test_publish_copies_audio_and_pushes_to_remote(tmp_path, bare_repo):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")
    publisher = _publisher(tmp_path / "clone", bare_repo)

    url = run(publisher.publish(_episode(), audio_src))

    assert (
        url == "https://testuser.github.io/testrepo/audio/2026-06-13-article-title.mp3"
    )
    assert _show(bare_repo, "audio/2026-06-13-article-title.mp3") == b"fake mp3 data"


def test_update_feed_writes_validates_and_pushes_to_remote(tmp_path, bare_repo):
    publisher = _publisher(tmp_path / "clone", bare_repo)

    url = run(publisher.update_feed([_episode()]))

    assert url == "https://testuser.github.io/testrepo/feed.xml"
    validate_feed(_show(bare_repo, "feed.xml").decode())  # no raise


def test_clone_reused_across_calls(tmp_path, bare_repo):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")
    publisher = _publisher(tmp_path / "clone", bare_repo)

    run(publisher.publish(_episode(), audio_src))
    run(publisher.update_feed([_episode()]))

    # both pushes landed on top of the same clone
    assert _show(bare_repo, "audio/2026-06-13-article-title.mp3") == b"fake mp3 data"
    validate_feed(_show(bare_repo, "feed.xml").decode())


def test_update_feed_no_op_when_nothing_changed(tmp_path, bare_repo):
    publisher = _publisher(tmp_path / "clone", bare_repo)

    run(publisher.update_feed([_episode()]))
    run(publisher.update_feed([_episode()]))  # second call: nothing to commit, no error


def test_clone_failure_raises_redacted_error(tmp_path):
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="secrettoken",
        work_dir=tmp_path / "clone",
        feed_config=FEED_CONFIG,
        remote_url="/nonexistent-path-secrettoken",
    )
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")

    with pytest.raises(GitHubPagesPublisherError) as exc_info:
        run(publisher.publish(_episode(), audio_src))

    message = str(exc_info.value)
    assert "secrettoken" not in message
    assert "***" in message


def test_pages_base_url_derived_from_repo(tmp_path, bare_repo):
    publisher = _publisher(tmp_path / "clone", bare_repo, repo="alice/her-feed")
    assert publisher.pages_base_url == "https://alice.github.io/her-feed"


def test_remote_url_keeps_token_out_of_argv(tmp_path):
    """Production code never passes remote_url -- this is the real path it takes.

    The token must NOT be embedded in the remote URL: the URL lands in argv and
    in the cloned .git/config, both readable by any local user via `ps`. Auth is
    instead delivered via GIT_ASKPASS at call time.
    """
    token = "my-test-token"
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token=token,
        work_dir=tmp_path / "clone",
        feed_config=FEED_CONFIG,
    )

    assert publisher._remote_url == "https://github.com/testuser/testrepo.git"
    assert token not in publisher._remote_url
    assert publisher._use_askpass is True


# --- atomic publish_and_update_feed -------------------------------------------


def test_publish_and_update_feed_atomic_single_push(tmp_path, bare_repo):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")
    episode = _episode()
    publisher = _publisher(tmp_path / "clone", bare_repo)

    public_url, feed_url = run(
        publisher.publish_and_update_feed(episode, audio_src, [episode])
    )

    assert (
        public_url
        == "https://testuser.github.io/testrepo/audio/2026-06-13-article-title.mp3"
    )
    assert feed_url == "https://testuser.github.io/testrepo/feed.xml"
    # Both files on remote from a single commit
    assert _show(bare_repo, "audio/2026-06-13-article-title.mp3") == b"fake mp3 data"
    validate_feed(_show(bare_repo, "feed.xml").decode())


def test_publish_and_update_feed_sets_public_url_when_caller_omits_it(
    tmp_path, bare_repo
):
    """Caller constructs Episode without pre-setting public_url (the documented
    Publisher Protocol signature, base.py:12-19, allows public_url to default to
    "") -- the publisher itself must compute it before generating feed.xml,
    rather than relying on every caller to predict the URL externally."""
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")
    episode = _episode(public_url="")  # default Episode() shape, public_url unset
    publisher = _publisher(tmp_path / "clone", bare_repo)

    public_url, feed_url = run(
        publisher.publish_and_update_feed(episode, audio_src, [episode])
    )

    assert (
        public_url
        == "https://testuser.github.io/testrepo/audio/2026-06-13-article-title.mp3"
    )
    assert episode.public_url == public_url  # publisher set it on the episode
    xml = _show(bare_repo, "feed.xml").decode()
    validate_feed(xml)  # no raise -- enclosure url is non-empty
    assert public_url in xml


def test_publish_and_update_feed_crash_before_commit_leaves_remote_unchanged(
    tmp_path, bare_repo, monkeypatch
):
    """If feed validation fails, no commit is pushed — gh-pages is untouched."""
    import audibleweb.publishers.github_pages as gh_mod

    monkeypatch.setattr(
        gh_mod, "validate_feed", lambda _: (_ for _ in ()).throw(ValueError("bad feed"))
    )

    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"fake mp3 data")
    episode = _episode()
    publisher = _publisher(tmp_path / "clone", bare_repo)

    with pytest.raises(ValueError, match="bad feed"):
        run(publisher.publish_and_update_feed(episode, audio_src, [episode]))

    # gh-pages remote must NOT have the MP3 (no partial push)
    with pytest.raises(subprocess.CalledProcessError):
        _show(bare_repo, "audio/2026-06-13-article-title.mp3")


def test_local_publisher_publish_and_update_feed_default(tmp_path):
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"audio-bytes")
    episode = _episode()
    publisher = LocalPublisher(tmp_path / "data", "http://localhost:5000", FEED_CONFIG)

    public_url, feed_url = run(
        publisher.publish_and_update_feed(episode, audio_src, [episode])
    )

    assert public_url == "http://localhost:5000/audio/2026-06-13-article-title.mp3"
    assert feed_url == "http://localhost:5000/feed.xml"
    assert (tmp_path / "data" / "audio" / "2026-06-13-article-title.mp3").exists()
    assert (tmp_path / "data" / "feed.xml").exists()


def test_local_publisher_publish_and_update_feed_sets_public_url_when_omitted(
    tmp_path,
):
    """Same gap as the GitHubPagesPublisher case: LocalPublisher.publish() must
    set episode.public_url itself so the subsequent update_feed() call (which
    reads episode.public_url into feed.xml's <enclosure url>) doesn't validate
    against an empty string when the caller didn't pre-populate it."""
    audio_src = tmp_path / "src.mp3"
    audio_src.write_bytes(b"audio-bytes")
    episode = _episode(public_url="")
    publisher = LocalPublisher(tmp_path / "data", "http://localhost:5000", FEED_CONFIG)

    public_url, feed_url = run(
        publisher.publish_and_update_feed(episode, audio_src, [episode])
    )

    assert public_url == "http://localhost:5000/audio/2026-06-13-article-title.mp3"
    assert episode.public_url == public_url
    feed_xml = (tmp_path / "data" / "feed.xml").read_text()
    validate_feed(feed_xml)  # no raise
    assert public_url in feed_xml


# --- episode rotation + size check --------------------------------------------


def test_rotation_removes_oldest_episode_from_remote(tmp_path, bare_repo):
    """max_episodes=2 deletes oldest MP3 from gh-pages and drops it from feed."""
    import xml.etree.ElementTree as ET

    work_dir = tmp_path / "clone"
    e_old = _episode(
        title="Old Article",
        published=datetime(2026, 1, 1, tzinfo=UTC),
        public_url="https://testuser.github.io/testrepo/audio/2026-01-01-old-article.mp3",
    )
    e_mid = _episode(
        title="Mid Article",
        published=datetime(2026, 3, 1, tzinfo=UTC),
        public_url="https://testuser.github.io/testrepo/audio/2026-03-01-mid-article.mp3",
    )
    e_new = _episode()

    old_src = tmp_path / "old.mp3"
    old_src.write_bytes(b"old-audio")
    mid_src = tmp_path / "mid.mp3"
    mid_src.write_bytes(b"mid-audio")
    new_src = tmp_path / "new.mp3"
    new_src.write_bytes(b"new-audio")

    # Seed remote with two episodes (no rotation limit yet)
    seed_pub = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="",
        work_dir=work_dir,
        feed_config=FEED_CONFIG,
        remote_url=str(bare_repo),
    )
    run(seed_pub.publish_and_update_feed(e_old, old_src, [e_old]))
    run(seed_pub.publish_and_update_feed(e_mid, mid_src, [e_old, e_mid]))
    assert _show(bare_repo, "audio/2026-01-01-old-article.mp3") == b"old-audio"

    # Publisher with max_episodes=2, reuses same work_dir clone
    rotating_pub = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="",
        work_dir=work_dir,
        feed_config=FEED_CONFIG,
        remote_url=str(bare_repo),
        max_episodes=2,
    )
    run(rotating_pub.publish_and_update_feed(e_new, new_src, [e_old, e_mid, e_new]))

    # e_old MP3 removed; e_mid and e_new present
    with pytest.raises(subprocess.CalledProcessError):
        _show(bare_repo, "audio/2026-01-01-old-article.mp3")
    assert _show(bare_repo, "audio/2026-03-01-mid-article.mp3") == b"mid-audio"
    assert _show(bare_repo, "audio/2026-06-13-article-title.mp3") == b"new-audio"

    # Feed has exactly 2 items
    items = ET.fromstring(_show(bare_repo, "feed.xml").decode()).findall("channel/item")
    assert len(items) == 2


def test_size_check_rejects_before_push(tmp_path, bare_repo):
    """Exceeding max_size_mb raises GitHubPagesPublisherError; remote stays untouched."""
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="",
        work_dir=tmp_path / "clone",
        feed_config=FEED_CONFIG,
        remote_url=str(bare_repo),
        max_size_mb=1,
    )
    episode = _episode()
    big_audio = tmp_path / "big.mp3"
    big_audio.write_bytes(b"x" * (1 * 1024 * 1024 + 1))  # 1 MB + 1 byte

    with pytest.raises(GitHubPagesPublisherError, match="exceeds"):
        run(publisher.publish_and_update_feed(episode, big_audio, [episode]))

    with pytest.raises(subprocess.CalledProcessError):
        _show(bare_repo, "audio/2026-06-13-article-title.mp3")


@pytest.mark.parametrize(
    "stderr",
    [
        "remote: Support for password authentication was removed.\nfatal: Authentication failed for 'https://github.com/x/y.git/'",
        "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
        "remote: Permission to x/y.git denied to someuser.",
        "remote: Invalid username or password.",
        "error: 403 while accessing https://github.com/x/y.git",
        "remote: Repository not found.",
    ],
)
def test_is_auth_failure_matches_github_auth_errors(stderr):
    assert _is_auth_failure(stderr) is True


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: unable to access 'https://github.com/x/y.git': Could not resolve host",
        "fatal: repository '/nonexistent-path' does not exist",
        "error: failed to push some refs",
    ],
)
def test_is_auth_failure_ignores_non_auth_errors(stderr):
    assert _is_auth_failure(stderr) is False


def test_auth_failure_raises_actionable_error(tmp_path, bare_repo, monkeypatch):
    """A git auth failure surfaces as GitHubAuthError whose message tells the
    user how to rotate the PAT -- this message becomes the job error in the UI."""
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="secrettoken",
        work_dir=tmp_path / "clone",
        remote_url=str(bare_repo),
        feed_config=FEED_CONFIG,
    )

    class FakeProc:
        returncode = 128

        async def communicate(self):
            return (b"", b"fatal: Authentication failed for 'https://github.com/x/y'")

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(
        "audibleweb.publishers.github_pages.asyncio.create_subprocess_exec",
        fake_exec,
    )

    with pytest.raises(GitHubAuthError) as exc:
        run(publisher._run_git("push"))
    msg = str(exc.value)
    assert "testuser/testrepo" in msg
    assert "github.com/settings/tokens" in msg
    assert "GITHUB_PAT" in msg


def test_verify_credentials_noop_without_askpass(tmp_path, bare_repo):
    """Explicit remote_url (tests, local mirrors) skips the credential probe."""
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="secrettoken",
        work_dir=tmp_path / "clone",
        remote_url=str(bare_repo),
        feed_config=FEED_CONFIG,
    )
    assert publisher._use_askpass is False
    run(publisher.verify_credentials())  # must not raise, no network


def test_run_git_times_out_and_kills_process(tmp_path, bare_repo, monkeypatch):
    """A stalled git call is killed and raises rather than hanging forever."""
    publisher = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="secrettoken",
        work_dir=tmp_path / "clone",
        remote_url=str(bare_repo),
        feed_config=FEED_CONFIG,
        git_timeout=0.05,
    )

    killed = {"called": False}

    class HangingProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(10)

        def kill(self):
            killed["called"] = True

        async def wait(self):
            return 0

    async def fake_exec(*args, **kwargs):
        return HangingProc()

    monkeypatch.setattr(
        "audibleweb.publishers.github_pages.asyncio.create_subprocess_exec",
        fake_exec,
    )

    with pytest.raises(GitHubPagesPublisherError, match="timed out"):
        run(publisher._run_git("push"))
    assert killed["called"] is True


# --- gh-pages keeps no history (push timed out on an 870 MB backlog) --------


def _remote_commit_count(bare_repo) -> int:
    out = subprocess.run(
        ["git", "--git-dir", str(bare_repo), "rev-list", "--count", "gh-pages"],
        capture_output=True,
        check=True,
        text=True,
    )
    return int(out.stdout.strip())


def _remote_tree_paths(bare_repo) -> set[str]:
    out = subprocess.run(
        [
            "git",
            "--git-dir",
            str(bare_repo),
            "ls-tree",
            "-r",
            "--name-only",
            "gh-pages",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    return set(out.stdout.split())


def _rev(cwd, ref: str) -> str:
    out = subprocess.run(
        ["git", "rev-parse", ref], cwd=cwd, capture_output=True, check=True, text=True
    )
    return out.stdout.strip()


def test_each_publish_leaves_one_commit_on_remote(tmp_path, bare_repo):
    e1 = _episode(title="First", published=datetime(2026, 1, 1, tzinfo=UTC))
    e2 = _episode(title="Second", published=datetime(2026, 2, 1, tzinfo=UTC))
    src = tmp_path / "src.mp3"
    src.write_bytes(b"audio")
    publisher = _publisher(tmp_path / "clone", bare_repo)

    run(publisher.publish_and_update_feed(e1, src, [e1]))
    run(publisher.publish_and_update_feed(e2, src, [e1, e2]))

    assert _remote_commit_count(bare_repo) == 1
    paths = _remote_tree_paths(bare_repo)
    assert {"audio/2026-01-01-first.mp3", "audio/2026-02-01-second.mp3"} <= paths


def test_failed_push_leaves_no_local_commit_and_next_push_carries_both(
    tmp_path, bare_repo
):
    work_dir = tmp_path / "clone"
    e1 = _episode(title="First", published=datetime(2026, 1, 1, tzinfo=UTC))
    e2 = _episode(title="Second", published=datetime(2026, 2, 1, tzinfo=UTC))
    src = tmp_path / "src.mp3"
    src.write_bytes(b"audio")
    publisher = _publisher(work_dir, bare_repo)
    run(publisher.update_feed([]))  # clone + baseline push

    hook = bare_repo / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(GitHubPagesPublisherError, match="git push failed"):
        run(publisher.publish_and_update_feed(e1, src, [e1]))

    # No failed commit stays behind: local branch == remote tip.
    remote_tip = subprocess.run(
        ["git", "--git-dir", str(bare_repo), "rev-parse", "gh-pages"],
        capture_output=True,
        check=True,
        text=True,
    ).stdout.strip()
    assert _rev(work_dir, "gh-pages") == remote_tip
    # The episode's file is still in the working tree for the next job.
    assert (work_dir / "audio" / "2026-01-01-first.mp3").exists()

    hook.unlink()
    run(publisher.publish_and_update_feed(e2, src, [e1, e2]))

    assert _remote_commit_count(bare_repo) == 1
    paths = _remote_tree_paths(bare_repo)
    assert {"audio/2026-01-01-first.mp3", "audio/2026-02-01-second.mp3"} <= paths


def test_rotated_out_mp3_not_in_pushed_history(tmp_path, bare_repo):
    work_dir = tmp_path / "clone"
    e_old = _episode(title="Old", published=datetime(2026, 1, 1, tzinfo=UTC))
    e_new = _episode(title="New", published=datetime(2026, 2, 1, tzinfo=UTC))
    src = tmp_path / "src.mp3"
    src.write_bytes(b"audio")
    run(_publisher(work_dir, bare_repo).publish_and_update_feed(e_old, src, [e_old]))

    rotating = GitHubPagesPublisher(
        repo="testuser/testrepo",
        token="",
        work_dir=work_dir,
        feed_config=FEED_CONFIG,
        remote_url=str(bare_repo),
        max_episodes=1,
    )
    run(rotating.publish_and_update_feed(e_new, src, [e_old, e_new]))

    assert _remote_commit_count(bare_repo) == 1
    paths = _remote_tree_paths(bare_repo)
    assert "audio/2026-01-01-old.mp3" not in paths
    assert "audio/2026-02-01-new.mp3" in paths
