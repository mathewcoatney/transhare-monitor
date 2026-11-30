import subprocess
import tempfile
import unittest
from pathlib import Path

from ipo_monitor.persistence import GitCheckpoint, PersistenceError


def git(path, *args):
    return subprocess.run(["git", *args], cwd=path, check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.remote, self.local = root / "remote.git", root / "local"
        git(root, "init", "--bare", str(self.remote))
        git(root, "clone", str(self.remote), str(self.local))
        git(self.local, "switch", "-c", "main")
        git(self.local, "config", "user.name", "Monitor test")
        git(self.local, "config", "user.email", "test@example.com")
        self.state = self.local / "monitor_state.json"
        self.state.write_text('{"step":0}\n')
        git(self.local, "add", "monitor_state.json")
        git(self.local, "commit", "-m", "Seed")
        git(self.local, "push", "-u", "origin", "main")

    def test_dirty_state_is_committed_before_rebase_and_reaches_remote(self):
        checkpoint = GitCheckpoint(self.local, self.state)
        self.state.write_text('{"step":1}\n')
        checkpoint()
        self.assertEqual('{"step":1}', git(self.remote, "show", "main:monitor_state.json"))
        self.state.write_text('{"step":2}\n')
        checkpoint()
        self.assertEqual('{"step":2}', git(self.remote, "show", "main:monitor_state.json"))
        self.assertEqual("", git(self.local, "status", "--porcelain"))

    def test_foreign_state_change_is_not_silently_merged_or_overwritten(self):
        checkpoint = GitCheckpoint(self.local, self.state)
        other = self.local.parent / "other"
        git(self.local.parent, "clone", "-b", "main", str(self.remote), str(other))
        git(other, "config", "user.name", "Other editor")
        git(other, "config", "user.email", "other@example.com")
        (other / "monitor_state.json").write_text('{"step":99}\n')
        git(other, "add", "monitor_state.json")
        git(other, "commit", "-m", "Reviewed correction")
        git(other, "push", "origin", "main")
        self.state.write_text('{"step":1}\n')
        with self.assertRaisesRegex(PersistenceError, "history changed"):
            checkpoint()
        self.assertEqual('{"step":99}', git(self.remote, "show", "main:monitor_state.json"))

    def test_other_staged_work_is_never_committed_by_monitor(self):
        checkpoint = GitCheckpoint(self.local, self.state)
        (self.local / "unrelated.txt").write_text("User's work")
        git(self.local, "add", "unrelated.txt")
        self.state.write_text('{"step":1}\n')
        with self.assertRaisesRegex(PersistenceError, "Unrelated"):
            checkpoint()


if __name__ == "__main__":
    unittest.main()
