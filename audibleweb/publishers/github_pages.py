"""GitHubPagesPublisher: git push MP3 + regenerate feed.xml to gh-pages (docs/design.md sec 2.3, 6).

Flow per docs/design.md sec 6 "GitHub Pages Publisher Flow": maintain a shallow
clone of the gh-pages branch in `work_dir`, copy the stitched MP3 / regenerated
feed.xml into it, commit it as ONE parentless commit (no history, so a push
carries only the current files), and push. Push uses `--force` (sec 9: "Git push
conflict -> Force push (gh-pages is generated content)"). Git errors surface as
`GitHubPagesPublisherError` (sec 9: "Git push auth failure -> Fail at publish
stage. Audio preserved.") -- the source MP3 in data/audio/ is untouched on
failure since `publish()` only copies into `work_dir`.

Known limitation: the gh-pages branch must already exist on the remote.
Bootstrapping a brand-new branch is a one-time manual setup step, not handled
here.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from audibleweb.core.feed import FeedConfig, generate_feed, validate_feed
from audibleweb.publishers.base import Episode, episode_slug


class GitHubPagesPublisherError(Exception):
    """Raised when a git operation fails (docs/design.md sec 9)."""


class GitHubAuthError(GitHubPagesPublisherError):
    """Raised when git fails because the GITHUB_PAT is bad/expired/unscoped.

    Its message is user-facing: it surfaces verbatim as the job error so the
    user is told exactly how to rotate the token.
    """


# stderr fragments (lowercased) that mean "the token, not the network, failed".
_AUTH_MARKERS = (
    "authentication failed",
    "could not read username",
    "could not read password",
    "invalid username or password",
    "terminal prompts disabled",
    "http 403",
    "error: 403",
    "permission to",
    "repository not found",
)


def _is_auth_failure(stderr: str) -> bool:
    low = stderr.lower()
    return any(marker in low for marker in _AUTH_MARKERS)


def _auth_help(repo: str) -> str:
    return (
        f"GitHub authentication failed for {repo}. Your GITHUB_PAT is likely "
        "missing, expired, or lacks write access to this repository.\n"
        "\n"
        "How to fix:\n"
        "  1. Create a new token at https://github.com/settings/tokens\n"
        f"     - Fine-grained: grant 'Contents: Read and write' on {repo}\n"
        "     - Classic: check the 'repo' scope\n"
        "  2. Set it in .env at the project root:\n"
        "       GITHUB_PAT=github_pat_xxxxxxxx\n"
        "  3. Restart AudibleWeb, then requeue this job."
    )


class GitHubPagesPublisher:
    name = "github_pages"

    def __init__(
        self,
        repo: str,
        token: str,
        work_dir: Path | str,
        branch: str = "gh-pages",
        feed_config: FeedConfig | None = None,
        remote_url: str | None = None,
        max_episodes: int = 0,
        max_size_mb: int = 0,
        on_progress: Callable[[str], None] | None = None,
        git_timeout: float = 120.0,
    ):
        self.repo = repo
        self.token = token
        self.work_dir = Path(work_dir)
        self.branch = branch
        self.feed_config = feed_config
        # Keep the token OUT of the remote URL (and therefore out of argv / the
        # cloned .git/config, both world-readable via `ps`). It is fed to git at
        # call time through GIT_ASKPASS + an env var instead. An explicit
        # remote_url (e.g. file:// in tests) opts out of askpass entirely.
        self._remote_url = remote_url or f"https://github.com/{repo}.git"
        self._use_askpass = remote_url is None and bool(token)
        self._askpass_path: Path | None = None
        self.max_episodes = max_episodes
        self.max_size_mb = max_size_mb
        self._on_progress = on_progress
        self.git_timeout = git_timeout
        owner, _, name = repo.partition("/")
        self.pages_base_url = f"https://{owner}.github.io/{name}"

    def _report(self, detail: str) -> None:
        if self._on_progress:
            self._on_progress(detail)

    async def publish(self, episode: Episode, audio_path: Path) -> str:
        await self._ensure_clone()
        slug = episode_slug(episode.title, episode.published)
        audio_dir = self.work_dir / "audio"
        audio_dir.mkdir(exist_ok=True)
        shutil.copy2(audio_path, audio_dir / f"{slug}.mp3")
        await self._commit_and_push(f"Add episode: {episode.title}")
        return f"{self.pages_base_url}/audio/{slug}.mp3"

    async def update_feed(self, episodes: list[Episode]) -> str:
        await self._ensure_clone()
        episodes = self._apply_rotation(episodes)
        self._check_audio_size()
        xml = generate_feed(episodes, self.feed_config)
        validate_feed(xml)
        (self.work_dir / "feed.xml").write_text(xml, encoding="utf-8")
        await self._commit_and_push("Update feed.xml")
        return f"{self.pages_base_url}/feed.xml"

    async def publish_and_update_feed(
        self,
        episode: Episode,
        audio_path: Path,
        all_episodes: list[Episode],
    ) -> tuple[str, str]:
        """Atomic: stage MP3 + feed.xml, single commit + single push (reader-ksd)."""
        await self._ensure_clone()
        self._report("Copying episode audio into repo")
        slug = episode_slug(episode.title, episode.published)
        audio_dir = self.work_dir / "audio"
        audio_dir.mkdir(exist_ok=True)
        shutil.copy2(audio_path, audio_dir / f"{slug}.mp3")
        episode.public_url = f"{self.pages_base_url}/audio/{slug}.mp3"
        kept_episodes = self._apply_rotation(all_episodes)
        self._check_audio_size()
        self._report("Regenerating feed.xml")
        xml = generate_feed(kept_episodes, self.feed_config)
        validate_feed(xml)
        (self.work_dir / "feed.xml").write_text(xml, encoding="utf-8")
        await self._commit_and_push(f"Add episode: {episode.title}")
        return (
            f"{self.pages_base_url}/audio/{slug}.mp3",
            f"{self.pages_base_url}/feed.xml",
        )

    def _apply_rotation(self, episodes: list[Episode]) -> list[Episode]:
        """Keep newest max_episodes; delete older MP3s from work_dir/audio/."""
        if self.max_episodes <= 0 or len(episodes) <= self.max_episodes:
            return list(episodes)
        sorted_eps = sorted(episodes, key=lambda e: e.published, reverse=True)
        to_keep = sorted_eps[: self.max_episodes]
        to_remove = sorted_eps[self.max_episodes :]
        audio_dir = self.work_dir / "audio"
        for ep in to_remove:
            slug = episode_slug(ep.title, ep.published)
            mp3 = audio_dir / f"{slug}.mp3"
            if mp3.exists():
                mp3.unlink()
        return to_keep

    def _check_audio_size(self) -> None:
        """Raise GitHubPagesPublisherError if audio dir total MP3 size exceeds max_size_mb."""
        if self.max_size_mb <= 0:
            return
        audio_dir = self.work_dir / "audio"
        if not audio_dir.exists():
            return
        total_bytes = sum(f.stat().st_size for f in audio_dir.glob("*.mp3"))
        limit_bytes = self.max_size_mb * 1024 * 1024
        if total_bytes > limit_bytes:
            raise GitHubPagesPublisherError(
                f"total audio size ({total_bytes // (1024 * 1024)} MB) exceeds "
                f"GitHub Pages limit ({self.max_size_mb} MB)"
            )

    async def _ensure_clone(self) -> None:
        if (self.work_dir / ".git").is_dir():
            return
        self._report(f"Cloning {self.repo} ({self.branch} branch)")
        self.work_dir.mkdir(parents=True, exist_ok=True)
        await self._run_git(
            "clone", "--depth", "1", "--branch", self.branch, self._remote_url, "."
        )

    async def _commit_and_push(self, message: str) -> None:
        """Publish the working tree as ONE parentless commit and force-push it.

        gh-pages is generated content, so it keeps no history: each push holds
        only the current files. Old commits would otherwise drag every
        rotated-out MP3 into the push (an 870 MB push timed out at 120s).
        If the push fails, the local branch is reset to the remote tip so the
        failed commit does not pile up into the next push.
        """
        await self._run_git("add", "-A")
        tree = (await self._run_git("write-tree")).strip()
        if tree == await self._remote_tree():
            return
        self._report("Committing changes")
        commit = (
            await self._run_git(
                "-c",
                "user.name=AudibleWeb",
                "-c",
                "user.email=audibleweb@localhost",
                "commit-tree",
                tree,
                "-m",
                message,
            )
        ).strip()
        await self._run_git("update-ref", f"refs/heads/{self.branch}", commit)
        self._report(f"Pushing to {self.repo}")
        try:
            await self._run_git("push", "--force", "origin", self.branch)
        except Exception:
            await self._reset_to_remote()
            raise
        await self._prune_history()

    async def _remote_tree(self) -> str | None:
        """Tree id of the last-known remote tip, or None if there is none."""
        try:
            out = await self._run_git(
                "rev-parse", "--verify", "--quiet", f"origin/{self.branch}^{{tree}}"
            )
        except GitHubPagesPublisherError:
            return None
        return out.strip() or None

    async def _reset_to_remote(self) -> None:
        """After a failed push: point the branch back at the remote tip.

        --soft keeps the working tree and index, so the files this job wrote
        are still there and the next job publishes them too. Errors here are
        swallowed so the original push error is what surfaces.
        """
        try:
            await self._run_git("fetch", "--quiet", "origin", self.branch)
        except Exception:
            pass  # offline: fall back to the last-known origin ref
        try:
            await self._run_git("reset", "--soft", "--quiet", f"origin/{self.branch}")
        except Exception:
            pass

    async def _prune_history(self) -> None:
        """Drop now-unreachable commits and MP3 blobs from .git. Non-fatal."""
        try:
            await self._run_git("reflog", "expire", "--expire=now", "--all")
            await self._run_git("gc", "--prune=now", "--quiet")
        except Exception:
            pass

    async def verify_credentials(self) -> None:
        """Fail fast if the PAT can't reach the repo — call before the pipeline
        runs so a bad token is reported before any audio is generated.

        Raises GitHubAuthError (with fix instructions) on auth failure, or
        GitHubPagesPublisherError on other git failures (e.g. network).
        """
        if not self._use_askpass:
            return
        # ls-remote needs no working clone, only a directory to run in.
        self.work_dir.parent.mkdir(parents=True, exist_ok=True)
        await self._run_git(
            "ls-remote", "--heads", self._remote_url, self.branch,
            cwd=self.work_dir.parent,
        )

    def _ensure_askpass(self) -> None:
        """Lazily write the GIT_ASKPASS helper. The script holds NO secret — it
        echoes the token from the GIT_ASKPASS_TOKEN env var set per git call."""
        if self._askpass_path is not None:
            return
        fd, path = tempfile.mkstemp(prefix="audibleweb-askpass-", suffix=".sh")
        os.write(
            fd,
            b'#!/bin/sh\n'
            b'case "$1" in\n'
            b'  Username*) printf "x-access-token" ;;\n'
            b'  *) printf "%s" "$GIT_ASKPASS_TOKEN" ;;\n'
            b'esac\n',
        )
        os.close(fd)
        os.chmod(path, 0o700)
        self._askpass_path = Path(path)

    async def _run_git(self, *args: str, cwd: Path | None = None) -> str:
        # Never let git block on interactive input: no controlling tty for a
        # credential/passphrase prompt, and no stdin to read from.
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        if self._use_askpass:
            # Token supplied via env (owner-only), never argv (world-readable).
            self._ensure_askpass()
            env["GIT_ASKPASS"] = str(self._askpass_path)
            env["GIT_ASKPASS_TOKEN"] = self.token
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd or self.work_dir,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.git_timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise GitHubPagesPublisherError(
                f"git {args[0]} timed out after {self.git_timeout:.0f}s"
            ) from None
        if proc.returncode != 0:
            detail = self._redact(stderr.decode().strip())
            if _is_auth_failure(detail):
                raise GitHubAuthError(_auth_help(self.repo)) from None
            raise GitHubPagesPublisherError(f"git {args[0]} failed: {detail}")
        return stdout.decode()

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token else text
