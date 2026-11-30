"""Persist delivery decisions before an irreversible webhook request."""
from __future__ import annotations

import subprocess
from pathlib import Path


class PersistenceError(RuntimeError):
    pass


class GitCheckpoint:
    """Commit and push one state file; any failure stops outbound delivery.

    Workflows serialize runs. A committed 'sending' record survives a killed
    runner and is held for review on the next run, rather than sent twice.
    """
    def __init__(self, repository: Path, state_path: Path, branch: str = "main"):
        self.repository = repository.resolve()
        try:
            self.relative = str(state_path.resolve().relative_to(self.repository))
        except ValueError as exc:
            raise PersistenceError("State must be inside the checked-out repository.") from exc
        self.branch = branch
        original = self._git("rev-parse", f"HEAD:{self.relative}", check=False)
        self.base_state_blob = original.stdout.strip() if original.returncode == 0 else None

    def _git(self, *args, check=True):
        result = subprocess.run(["git", *args], cwd=self.repository, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if check and result.returncode:
            # Git diagnostics may include credential-bearing remote URLs.
            raise PersistenceError(f"Git state checkpoint failed at '{args[0]}'; no further messages will be sent.")
        return result

    def __call__(self):
        current = self._git("branch", "--show-current").stdout.strip()
        if current != self.branch:
            raise PersistenceError("Delivery checkpoints require the configured default branch.")
        staged = self._git("diff", "--cached", "--name-only").stdout.splitlines()
        if any(path != self.relative for path in staged):
            raise PersistenceError("Unrelated staged changes prevent a state-only checkpoint.")
        self._git("add", "--", self.relative)
        changed = self._git("diff", "--cached", "--quiet", check=False).returncode
        if changed == 1:
            self._git("commit", "-m", "Checkpoint IPO monitor state [skip ci]", "--", self.relative)
        elif changed:
            raise PersistenceError("Could not inspect staged monitor state.")
        # Commit BEFORE rebase: the legacy workflow did this in the wrong order.
        self._git("fetch", "origin", self.branch)
        remote = self._git("rev-parse", f"FETCH_HEAD:{self.relative}", check=False)
        remote_blob = remote.stdout.strip() if remote.returncode == 0 else None
        if remote_blob != self.base_state_blob:
            raise PersistenceError("Remote monitor history changed during this run; delivery stopped to prevent a stale overwrite.")
        self._git("rebase", "FETCH_HEAD")
        self._git("push", "origin", f"HEAD:{self.branch}")
        self.base_state_blob = self._git("rev-parse", f"HEAD:{self.relative}").stdout.strip()
