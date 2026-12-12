"""The conftest HOME redirect and autouse fixture keep every test off the real ~/.orby
(its config.env holds live tokens) and the checkout. Tests here run in file order:
the second env test checks the first leaked nothing."""
import os
from pathlib import Path

import bot
import config
import core.classify
import core.watchlist
import watch
from conftest import REAL_HOME, TEST_HOME
from core.herdr import Herdr
from hooks import notify


def _safe(p: Path, tmp_base: Path) -> bool:
    p = Path(p).resolve()
    return (not p.is_relative_to(REAL_HOME.resolve())
            or p.is_relative_to(tmp_base.resolve()) or p.is_relative_to(TEST_HOME.resolve()))


def test_no_path_points_into_real_home(tmp_path_factory):
    base = tmp_path_factory.getbasetemp()
    paths = {
        "config.ORBY_DIR": config.ORBY_DIR, "bot.ORBY_DIR": bot.ORBY_DIR,
        "notify.ORBY_DIR": notify.ORBY_DIR, "WATCH_FILE": core.watchlist.WATCH_FILE,
        "STATUS_DIR": core.classify.STATUS_DIR, "Path.home()": Path.home(),
        "Herdr sessions_dir": Herdr()._sessions_dir,
        "watch.CLAUDE_PROJECTS_DIR": watch.CLAUDE_PROJECTS_DIR,
    }
    assert {k: str(v) for k, v in paths.items() if not _safe(v, base)} == {}
    assert Path.home() == TEST_HOME  # conftest ran once; default_cwd falls back to this


def test_tokens_and_orby_settings_cleared():
    leaked = [k for k in os.environ if k.startswith(("SLACK_", "ORBY_"))]
    assert leaked == []


def test_a_config_file_sets_env_through_loader(tmp_path_factory):
    # Guard before writing: without the fixture these paths could be the live install.
    base = tmp_path_factory.getbasetemp().resolve()
    live = (REAL_HOME / ".orby").resolve()  # resolve() follows a ~/.orby symlink to the checkout
    paths = [config.ORBY_DIR, bot.ORBY_DIR, notify.ORBY_DIR, core.watchlist.WATCH_FILE,
             core.classify.STATUS_DIR]
    for p in paths:
        assert Path(p).resolve().is_relative_to(base), p
        assert not Path(p).resolve().is_relative_to(live), p
        assert not Path(p).resolve().is_relative_to(Path(__file__).resolve().parent.parent), p
    (config.ORBY_DIR / "config.env").write_text(
        "SLACK_BOT_TOKEN=xoxb-leak\nSLACK_APP_TOKEN=xapp-leak\nORBY_NOTIFY_USER=ULEAK\n")
    assert config.load_config()["notify_user"] == "ULEAK"
    os.environ["SOME_OTHER_VAR"] = "set-by-test"
    assert os.environ["SLACK_BOT_TOKEN"] == "xoxb-leak"


def test_b_env_set_by_previous_test_does_not_leak():
    assert "SLACK_BOT_TOKEN" not in os.environ
    assert "ORBY_NOTIFY_USER" not in os.environ
    assert "SOME_OTHER_VAR" not in os.environ
