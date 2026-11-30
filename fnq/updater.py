"""Runtime update check: a background thread asks GitHub for the newest commit
of the branch every few seconds (`git ls-remote`, one small request). When a
newer commit can be fast-forwarded to, `ready` turns true. The bot then exits
at a safe moment with RESTART_EXIT_CODE, and run.bat pulls the update,
reinstalls changed requirements and starts the bot again.

Only active when started by run.bat with auto-update allowed (the launcher sets
FNQ_AUTO_UPDATE=1). A manual start only logs that an update is available.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Callable

RESTART_EXIT_CODE = 3  # run.bat: update and start again
ENV_FLAG = "FNQ_AUTO_UPDATE"
GIT_TIMEOUT_SEC = 30.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UpdateChecker:
    def __init__(self, root: Path, branch: str, interval: float,
                 log: Callable[[str, str], None]) -> None:
        self.root = root
        self.branch = branch
        self.interval = max(5.0, interval)
        self.log = log
        self.can_restart = os.environ.get(ENV_FLAG) == "1"
        self.ready = False  # a fast-forward update is waiting on GitHub
        self.new_head = ""
        self._seen_remote = ""  # remote head already checked
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="update-check", daemon=True)

    @classmethod
    def create(cls, root: Path, cfg: dict, log: Callable[[str, str], None]) -> UpdateChecker | None:
        if not cfg.get("auto_update", True) or not (root / ".git").exists():
            return None
        checker = cls(root, cfg.get("auto_update_branch", "main"),
                      float(cfg.get("auto_update_check_sec", 15.0)), log)
        if checker._git("rev-parse", "--abbrev-ref", "HEAD") != checker.branch:
            return None
        checker._thread.start()
        return checker

    def stop(self) -> None:
        self._stop.set()

    # -- internals ----------------------------------------------------------
    def _git(self, *args: str) -> str | None:
        """Output of a git command, or None when it failed."""
        try:
            r = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True,
                               timeout=GIT_TIMEOUT_SEC, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None

    def _ok(self, *args: str) -> bool:
        try:
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True,
                                  timeout=GIT_TIMEOUT_SEC, creationflags=NO_WINDOW).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _loop(self) -> None:
        while not self.ready and not self._stop.wait(self.interval):
            try:
                self._check()
            except Exception as e:  # never kill the bot over an update check
                self.log(f"Update check failed: {e!r}", "warn")

    def _check(self) -> None:
        out = self._git("ls-remote", "origin", f"refs/heads/{self.branch}")
        if not out:
            return  # offline or GitHub unreachable: try again later
        remote = out.split()[0]
        head = self._git("rev-parse", "HEAD")
        if not head or remote == head or remote == self._seen_remote:
            return
        self._seen_remote = remote
        # Fetch, then accept only a fast-forward (local commits not on GitHub
        # would make run.bat skip the update and restart for nothing).
        if not self._ok("fetch", "-q", "origin", self.branch):
            self._seen_remote = ""
            return
        if not self._ok("merge-base", "--is-ancestor", "HEAD", f"origin/{self.branch}"):
            return
        if not self._ok("diff", "--quiet", "HEAD", "--"):
            self.log("Update on GitHub, but local changes block it.", "warn")
            return
        subject = self._git("log", "-1", "--format=%s", remote) or remote[:7]
        if not self.can_restart:
            self.log(f"Update on GitHub ({subject}). Start run.bat to install it.", "info")
            return
        self.new_head = remote
        self.ready = True
        self.log(f"Update on GitHub: {subject}. Restarting at the next safe moment.", "action")
