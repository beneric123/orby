from core.gate import Dedupe, allowed

OWNER = "U123"
DM = "D999"


def ev(**kw):
    base = {"type": "message", "user": OWNER, "channel": DM, "ts": "1.1", "text": "hi"}
    base.update(kw)
    return base


def test_gate_allows_owner_dm():
    assert allowed(ev(), OWNER, DM)


def test_gate_drops_other_user_in_dm_channel():
    assert not allowed(ev(user="U999"), OWNER, DM)


def test_gate_drops_owner_in_other_channel():
    assert not allowed(ev(channel="C1"), OWNER, DM)


def test_gate_drops_bot_message():
    assert not allowed(ev(bot_id="B1"), OWNER, DM)


def test_gate_drops_message_changed():
    assert not allowed(ev(subtype="message_changed"), OWNER, DM)
    assert not allowed(ev(subtype="message_deleted"), OWNER, DM)


def test_gate_allows_file_share():
    assert allowed(ev(subtype="file_share"), OWNER, DM)


def test_gate_missing_user_field():
    e = ev()
    del e["user"]
    assert not allowed(e, OWNER, DM)


def test_dedupe_same_ts_once():
    d = Dedupe()
    assert d.first_time("D999:1.1")
    assert not d.first_time("D999:1.1")
    assert d.first_time("D999:1.2")


def test_dedupe_bounded():
    d = Dedupe(maxlen=500)
    for i in range(1, 502):
        assert d.first_time(f"k{i}")
    assert d.first_time("k1")  # k1 was evicted by the 501st key (and is re-added)
    assert not d.first_time("k501")
    assert not d.first_time("k3")


def test_dedupe_recent_kept_oldest_forgotten():
    d = Dedupe(maxlen=500)
    for i in range(1, 502):
        d.first_time(f"k{i}")
    assert not d.first_time("k2")
    assert not d.first_time("k501")
    assert d.first_time("k1")


def test_gate_falsy_config_denies():
    assert not allowed({}, None, None)
    assert not allowed({"user": None, "channel": None}, None, None)
    assert not allowed(ev(), "", DM)
    assert not allowed(ev(), OWNER, "")


def test_gate_drops_owner_message_posted_through_an_app():
    assert not allowed(ev(app_id="A0CONNECTOR"), OWNER, DM)
    assert not allowed(ev(subtype="file_share", app_id="A1"), OWNER, DM)
    assert allowed(ev(app_id=None), OWNER, DM)
    assert allowed(ev(app_id=""), OWNER, DM)


def test_reason_names_why_an_event_is_dropped():
    from core.gate import reason
    assert reason(ev(), OWNER, DM) is None
    assert reason(ev(app_id="A1"), OWNER, DM) == "app-posted"
    assert reason(ev(user="U9"), OWNER, DM) == "not owner/DM"
    assert reason(ev(user="U9", app_id="A1"), OWNER, DM) == "not owner/DM"
    assert reason(ev(bot_id="B1"), OWNER, DM) == "not owner/DM"
    assert reason(ev(subtype="message_changed"), OWNER, DM) == "not owner/DM"
    assert reason(ev(), "", DM) == "not owner/DM"
