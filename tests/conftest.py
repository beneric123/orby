import os
import pwd
import tempfile
from pathlib import Path

# Before ANY repo import: modules compute Path.home()-based paths at import time
# (config.ORBY_DIR -> bot.ORBY_DIR, Herdr's sessions_dir default,
# watch.CLAUDE_PROJECTS_DIR) and the real ~/.orby holds live tokens. Every test
# process gets a disposable HOME.
REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
TEST_HOME = Path(tempfile.mkdtemp(prefix="orby-test-home-"))
os.environ["HOME"] = str(TEST_HOME)

import contextlib  # noqa: E402
import shutil  # noqa: E402
import sys  # noqa: E402
from unittest import mock  # noqa: E402

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import config  # noqa: E402
import core.classify  # noqa: E402
import core.watchlist  # noqa: E402
from hooks import notify  # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TEST_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_orby(tmp_path_factory):
    """No test may read or write the real ~/.orby (config.env holds live tokens) or the
    checkout's hooks.log/uploads, and no env change may leak between tests. Set up
    before (and torn down after) the test's own monkeypatch, so its undo runs inside."""
    orby_dir = tmp_path_factory.mktemp("orby_dir")
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.dict(os.environ))  # restores ALL of os.environ
        for k in [k for k in os.environ if k.startswith(("SLACK_", "ORBY_"))]:
            del os.environ[k]
        for module in (config, bot, notify):
            stack.enter_context(mock.patch.object(module, "ORBY_DIR", orby_dir))
        stack.enter_context(mock.patch.object(core.watchlist, "WATCH_FILE", orby_dir / "watch.json"))
        stack.enter_context(mock.patch.object(core.classify, "STATUS_DIR", orby_dir / "status"))
        yield orby_dir
