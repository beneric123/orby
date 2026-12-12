from config import load_config


def test_load_config_exposes_notify_user(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test")
    monkeypatch.setenv("ORBY_NOTIFY_USER", "U123")
    assert load_config()["notify_user"] == "U123"


def test_config_requires_notify_user(monkeypatch, tmp_path):
    monkeypatch.setattr("config.ORBY_DIR", tmp_path)
    import pytest
    from config import require_bot_config

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test")
    monkeypatch.delenv("ORBY_NOTIFY_USER", raising=False)
    with pytest.raises(RuntimeError, match="ORBY_NOTIFY_USER"):
        require_bot_config()
    monkeypatch.setenv("ORBY_NOTIFY_USER", "U123")
    assert require_bot_config()["notify_user"] == "U123"


def test_require_bot_config_names_missing_token(monkeypatch, tmp_path):
    monkeypatch.setattr("config.ORBY_DIR", tmp_path)
    import pytest
    from config import require_bot_config

    monkeypatch.setenv("ORBY_NOTIFY_USER", "U123")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="SLACK_BOT_TOKEN"):
        require_bot_config()


def test_session_cap_and_space_config(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "x")
    monkeypatch.setenv("SLACK_APP_TOKEN", "x")
    for k in ("ORBY_MAX_WORKING", "ORBY_MAX_OPEN", "ORBY_HERDR_SPACE"):
        monkeypatch.delenv(k, raising=False)
    cfg = load_config()
    assert (cfg["max_working"], cfg["max_open"], cfg["herdr_space"]) == (4, 15, None)
    monkeypatch.setenv("ORBY_MAX_WORKING", "2")
    monkeypatch.setenv("ORBY_MAX_OPEN", "9")
    monkeypatch.setenv("ORBY_HERDR_SPACE", "sp1")
    cfg = load_config()
    assert (cfg["max_working"], cfg["max_open"], cfg["herdr_space"]) == (2, 9, "sp1")


def test_owner_name_and_workspace_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "x")
    monkeypatch.setenv("SLACK_APP_TOKEN", "x")
    cfg = load_config()
    assert cfg["owner_name"] == "the owner" and cfg["herdr_workspace"] == ""
    monkeypatch.setenv("ORBY_OWNER_NAME", "Sam")
    monkeypatch.setenv("ORBY_HERDR_WORKSPACE", "my workspace")
    cfg = load_config()
    assert cfg["owner_name"] == "Sam" and cfg["herdr_workspace"] == "my workspace"


def test_config_env_example_loads_through_real_loader(monkeypatch, tmp_path):
    import shutil
    from pathlib import Path
    shutil.copy(Path(__file__).parent.parent / "config.env.example", tmp_path / "config.env")
    monkeypatch.setattr("config.ORBY_DIR", tmp_path)
    for k in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "ORBY_MAX_WORKING", "ORBY_MAX_OPEN",
              "ORBY_HERDR_SPACE", "ORBY_NOTIFY_USER", "ORBY_DEFAULT_CWD",
              "ORBY_OWNER_NAME", "ORBY_HERDR_WORKSPACE"):
        monkeypatch.delenv(k, raising=False)
    cfg = load_config()  # env it sets is restored by the conftest fixture
    assert cfg["max_working"] == 4 and cfg["max_open"] == 15
    assert not cfg["herdr_space"]
    assert cfg["owner_name"] == "the owner" and cfg["herdr_workspace"] == ""
