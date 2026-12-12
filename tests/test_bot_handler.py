import asyncio
from pathlib import Path

import bot

OWNER = "U123"
DM = "D999"
SLACK_URL = "https://files.slack.com/files-pri/T1-F1/a.png?t=secret"


def setup(monkeypatch):
    monkeypatch.setattr(bot, "cfg", {"notify_user": OWNER, "slack_bot_token": "xoxb-test"})
    monkeypatch.setattr(bot, "dm_channel", DM)
    monkeypatch.setattr(bot, "dedupe", bot.Dedupe())
    calls = {"download": [], "dispatch": []}

    async def fake_download(files, key):
        calls["download"].append(files)
        return ["/tmp/x"], []

    async def fake_dispatch(event, client, paths, notes):
        calls["dispatch"].append(paths)

    monkeypatch.setattr(bot, "_download_files", fake_download)
    monkeypatch.setattr(bot, "_dispatch", fake_dispatch)
    return calls


def ev(**kw):
    base = {"user": OWNER, "channel": DM, "ts": "1.1", "text": "hi",
            "files": [{"name": "a.png", "url_private_download": SLACK_URL}]}
    base.update(kw)
    return base


def test_non_owner_and_other_channel_touch_nothing(monkeypatch):
    calls = setup(monkeypatch)
    asyncio.run(bot.handle_message(ev(user="U999"), None))
    asyncio.run(bot.handle_message(ev(channel="C1", ts="1.2"), None))
    assert calls == {"download": [], "dispatch": []}


def test_duplicate_event_dispatches_once(monkeypatch):
    calls = setup(monkeypatch)
    asyncio.run(bot.handle_message(ev(), None))
    asyncio.run(bot.handle_message(ev(), None))
    assert len(calls["dispatch"]) == 1
    assert len(calls["download"]) == 1


def test_file_share_downloads_then_dispatches_paths(monkeypatch):
    calls = setup(monkeypatch)
    asyncio.run(bot.handle_message(ev(subtype="file_share"), None))
    assert len(calls["download"]) == 1
    assert calls["dispatch"] == [["/tmp/x"]]


class FakeContent:
    """Hands out at most 3 bytes per read, like a socket that returns short reads."""

    def __init__(self, data, reads):
        self.data, self.reads = data, reads

    async def read(self, n=-1):
        n = min(n, 3) if n >= 0 else len(self.data)
        chunk, self.data = self.data[:n], self.data[n:]
        self.reads.append(len(chunk))  # bytes actually taken from the body
        return chunk


class FakeResp:
    status = 200

    def __init__(self, data=b"data", reads=None):
        self.content = FakeContent(data, [] if reads is None else reads)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def fake_aiohttp(monkeypatch, urls, kwargs=None, status=200, data=b"data", reads=None):
    kwargs = [] if kwargs is None else kwargs
    import aiohttp

    class Sess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def get(self, url, headers=None, **kw):
            urls.append(url)
            kwargs.append(kw)
            resp = FakeResp(data, reads)
            resp.status = status
            return resp

    monkeypatch.setattr(aiohttp, "ClientSession", Sess)


def test_download_skips_untrusted_host(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})
    urls = []
    fake_aiohttp(monkeypatch, urls)
    files = [
        {"name": "e.png", "url_private_download": "https://evil.example/x"},
        {"name": "h.png", "url_private_download": "http://files.slack.com/x"},
        {"name": "ok.png", "url_private_download": SLACK_URL},
    ]
    paths, notes = asyncio.run(bot._download_files(files, "s1"))
    assert urls == [SLACK_URL]
    assert len(paths) == 1 and notes == []


def test_download_never_follows_redirects(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})
    kwargs = []
    fake_aiohttp(monkeypatch, [], kwargs)
    asyncio.run(bot._download_files(
        [{"name": "a.png", "url_private_download": SLACK_URL}], "s1"))
    assert kwargs == [{"allow_redirects": False}]


def test_download_redirect_or_error_status_skips_file(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})
    fake_aiohttp(monkeypatch, [], status=302)
    paths, _ = asyncio.run(bot._download_files(
        [{"name": "a.png", "url_private_download": SLACK_URL}], "s1"))
    assert paths == []


def test_drop_log_names_reason_without_text(monkeypatch, caplog):
    import logging
    calls = setup(monkeypatch)
    with caplog.at_level(logging.INFO, logger="orby"):
        asyncio.run(bot.handle_message(ev(user="U999", text="SECRET"), None))
        asyncio.run(bot.handle_message(ev(ts="2.2"), None))
        asyncio.run(bot.handle_message(ev(ts="2.2"), None))
    msgs = [r.getMessage() for r in caplog.records]
    assert "dropped (not owner/DM) user=U999 channel=D999" in msgs
    assert "dropped (duplicate) ts=2.2" in msgs
    assert not any("SECRET" in m for m in msgs)


def test_setup_logging_rotates_at_5mb_x3(tmp_path):
    import logging
    from logging.handlers import RotatingFileHandler
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        bot.setup_logging(tmp_path / "orby.log")
        h = [x for x in root.handlers if x not in before and isinstance(x, RotatingFileHandler)]
        assert len(h) == 1
        assert h[0].maxBytes == 5 * 1024 * 1024 and h[0].backupCount == 3
        assert h[0].baseFilename == str(tmp_path / "orby.log")
    finally:
        for x in list(root.handlers):
            if x not in before:
                root.removeHandler(x)
                x.close()


def test_download_name_traversal_stays_in_upload_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})
    fake_aiohttp(monkeypatch, [])
    paths, _ = asyncio.run(bot._download_files(
        [{"name": "a/../../b", "url_private_download": SLACK_URL}], "s1"))
    assert len(paths) == 1
    p = __import__("pathlib").Path(paths[0])
    assert p.parent == tmp_path / "uploads" / "s1"
    assert p.name.endswith("_b")


def test_download_error_skips_file_only(monkeypatch, tmp_path):
    import aiohttp
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})

    class Boom:
        def __init__(self):
            raise OSError("net down")

    monkeypatch.setattr(aiohttp, "ClientSession", Boom)
    paths, _ = asyncio.run(bot._download_files(
        [{"name": "a.png", "url_private_download": SLACK_URL}], "s1"))
    assert paths == []


# -- _dispatch ------------------------------------------------------------------

class FakeRouter:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def handle_thread_reply(self, *a):
        self.calls.append(("thread", *a))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def handle_top_level(self, *a):
        self.calls.append(("top", *a))
        return self.reply


class FakeClient:
    def __init__(self, react_error=None):
        self.react_error = react_error
        self.reactions, self.posts = [], []

    async def reactions_add(self, **kw):
        if self.react_error:
            raise self.react_error
        self.reactions.append(kw)

    async def chat_postMessage(self, **kw):
        self.posts.append(kw)


def dispatch(monkeypatch, router, client, notes=(), **evkw):
    monkeypatch.setattr(bot, "dm_channel", DM)
    monkeypatch.setattr(bot, "router", router, raising=False)
    asyncio.run(bot._dispatch(ev(**evkw), client, ["/p"], list(notes)))


def test_dispatch_thread_reply_reacts(monkeypatch):
    router, client = FakeRouter(bot.Reply(react="white_check_mark")), FakeClient()
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1", text="yo")
    assert router.calls == [("thread", DM, "1.1", "yo", ["/p"])]
    assert client.reactions == [{"channel": DM, "timestamp": "2.2", "name": "white_check_mark"}]
    assert client.posts == []


def test_dispatch_top_level_posts_text_in_own_thread(monkeypatch):
    router, client = FakeRouter(bot.Reply(text="hello")), FakeClient()
    dispatch(monkeypatch, router, client, ts="3.3", text="start")
    assert router.calls == [("top", DM, "3.3", "start", ["/p"])]
    assert client.posts == [{"channel": DM, "thread_ts": "3.3", "text": "hello"}]


def test_dispatch_thread_with_thread_ts_equal_ts_is_top_level(monkeypatch):
    router, client = FakeRouter(bot.Reply()), FakeClient()
    dispatch(monkeypatch, router, client, ts="3.3", thread_ts="3.3")
    assert router.calls[0][0] == "top"


def test_dispatch_reaction_failure_posts_delivered(monkeypatch):
    router = FakeRouter(bot.Reply(react="white_check_mark"))
    client = FakeClient(react_error=RuntimeError("missing_scope"))
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1")
    assert client.posts == [{"channel": DM, "thread_ts": "1.1", "text": "delivered"}]


def test_dispatch_exception_posts_type_only(monkeypatch):
    router, client = FakeRouter(ValueError("xoxb-secret")), FakeClient()
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1")
    assert client.posts == [{"channel": DM, "thread_ts": "1.1", "text": "Orby error: ValueError"}]


def test_dispatch_fallback_post_failure_is_not_an_error(monkeypatch):
    router = FakeRouter(bot.Reply(react="white_check_mark"))

    class C(FakeClient):
        async def chat_postMessage(self, **kw):
            raise RuntimeError("slack down")

    client = C(react_error=RuntimeError("missing_scope"))
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1")
    assert client.posts == []


def test_build_router_is_live_true_on_hc_failure(monkeypatch):
    seen = {}

    class Boom:
        def is_running(self, sid):
            raise RuntimeError("hc down")

    monkeypatch.setattr(bot, "Herdr", Boom)
    monkeypatch.setattr(bot, "Watchlist", lambda is_live=None: seen.setdefault("live", is_live))
    router = bot._build_router()
    router.watchlist_factory()
    assert seen["live"]("sid") is True


def test_dispatch_decodes_slack_escaping_before_routing(monkeypatch):
    router, client = FakeRouter(bot.Reply()), FakeClient()
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1",
             text="if a &lt; b &amp;&amp; <https://x/?q=1&amp;r=2|x> then <@U1>")
    assert router.calls[0][3] == "if a < b && https://x/?q=1&r=2 then <@U1>"
    dispatch(monkeypatch, router, client, ts="3.3", text="&lt;go&gt;")
    assert router.calls[1] == ("top", DM, "3.3", "<go>", ["/p"])


def test_owner_message_posted_through_an_app_touches_nothing(monkeypatch):
    calls = setup(monkeypatch)
    asyncio.run(bot.handle_message(ev(app_id="A0CONNECTOR"), None))
    assert calls == {"download": [], "dispatch": []}


def test_dispatch_appends_attachment_text_and_from_url(monkeypatch):
    router, client = FakeRouter(bot.Reply()), FakeClient()
    atts = [{"text": "fwd a &lt; b", "from_url": "https://x.slack.com/archives/C1/p1"},
            {"text": "only text"}, {"from_url": "https://u"}, {}]
    dispatch(monkeypatch, router, client, ts="2.2", thread_ts="1.1", text="see", attachments=atts)
    assert router.calls[0][3] == ("see\nfwd a < b\nhttps://x.slack.com/archives/C1/p1"
                                  "\nonly text\nhttps://u")
    dispatch(monkeypatch, router, client, ts="3.3", text="", attachments=[{"text": "fwd"}])
    assert router.calls[1][3] == "fwd"


# -- S3: upload size cap and file names ------------------------------------------

def _dl(monkeypatch, tmp_path, files, **kw):
    monkeypatch.setattr(bot, "ORBY_DIR", tmp_path)
    monkeypatch.setattr(bot, "cfg", {"slack_bot_token": "xoxb-test"})
    urls = []
    fake_aiohttp(monkeypatch, urls, **kw)
    return asyncio.run(bot._download_files(files, "s1")), urls


def test_download_skips_file_over_20mb_with_note(monkeypatch, tmp_path, caplog):
    import logging
    big = {"id": "F9", "name": "big.zip", "size": 20 * 1024 * 1024 + 1,
           "url_private_download": SLACK_URL}
    ok = {"id": "F1", "name": "ok.png", "size": 4, "url_private_download": SLACK_URL}
    with caplog.at_level(logging.INFO, logger="orby"):
        (paths, notes), urls = _dl(monkeypatch, tmp_path, [big, ok])
    assert notes == ["[Skipped file too large: big.zip]"]
    assert len(urls) == 1 and [Path(p).name for p in paths] == ["F1_ok.png"]
    assert any("F9" in r.getMessage() for r in caplog.records)


def test_download_exactly_20mb_is_fetched(monkeypatch, tmp_path):
    f = {"id": "F1", "name": "a.bin", "size": 20 * 1024 * 1024, "url_private_download": SLACK_URL}
    (paths, notes), urls = _dl(monkeypatch, tmp_path, [f])
    assert len(urls) == 1 and notes == [] and len(paths) == 1


def test_download_name_is_sanitised_file_id_then_basename(monkeypatch, tmp_path):
    f = {"id": "F1-2/../X_y", "name": "dir/a.png", "size": 4, "url_private_download": SLACK_URL}
    (paths, _), _ = _dl(monkeypatch, tmp_path, [f])
    assert paths == [str(tmp_path / "uploads" / "s1" / "F12Xy_a.png")]
    assert Path(paths[0]).read_bytes() == b"data"


def test_download_reads_at_most_size_plus_one(monkeypatch, tmp_path):
    reads = []
    f = {"id": "F1", "name": "a.png", "size": 10, "url_private_download": SLACK_URL}
    (paths, notes), _ = _dl(monkeypatch, tmp_path, [f], data=b"x" * 100, reads=reads)
    assert sum(reads) == 11
    assert paths == [] and notes == ["[Skipped file too large: a.png]"]
    assert not list((tmp_path / "uploads" / "s1").iterdir())


def test_handle_message_passes_skip_notes_to_dispatch(monkeypatch):
    setup(monkeypatch)
    seen = []

    async def dl(files, key):
        return [], ["[Skipped file too large: big.zip]"]

    async def disp(event, client, paths, notes):
        seen.append((paths, notes))
    monkeypatch.setattr(bot, "_download_files", dl)
    monkeypatch.setattr(bot, "_dispatch", disp)
    asyncio.run(bot.handle_message(ev(), None))
    assert seen == [([], ["[Skipped file too large: big.zip]"])]


def test_dispatch_appends_skip_notes_after_text(monkeypatch):
    router, client = FakeRouter(bot.Reply()), FakeClient()
    dispatch(monkeypatch, router, client, notes=["[Skipped file too large: big.zip]"],
             ts="2.2", thread_ts="1.1", text="look")
    assert router.calls[0][3] == "look\n[Skipped file too large: big.zip]"


def test_gitignore_has_uploads():
    lines = (Path(__file__).parent.parent / ".gitignore").read_text().splitlines()
    assert "uploads/" in lines


def test_app_posted_drop_log_names_reason_ids_only(monkeypatch, caplog):
    import logging
    setup(monkeypatch)
    with caplog.at_level(logging.INFO, logger="orby"):
        asyncio.run(bot.handle_message(ev(app_id="A0CONNECTOR", text="SECRET"), None))
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs == ["dropped (app-posted) user=U123 channel=D999"]


def test_workspace_url_from_auth_response():
    assert bot.workspace_url_from({"url": "https://example.slack.com/"}) == "https://example.slack.com/"
    assert bot.workspace_url_from({}) == ""
    assert bot.workspace_url_from({"url": None}) == ""
