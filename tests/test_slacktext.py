import pytest

from core.slacktext import decode


@pytest.mark.parametrize("raw,expected", [
    ("a &lt; b &amp;&amp; c &gt; d", "a < b && c > d"),
    ("<https://x/?a=1&amp;b=2>", "https://x/?a=1&b=2"),
    ("<https://x|label>", "https://x"),
    ("&amp;lt;", "&lt;"),
    ("see <http://h/p|h/p> and <mailto:a@b.c|a@b.c>", "see http://h/p and mailto:a@b.c"),
    ("hi <@U123> in <#C1|general> <!here>", "hi <@U123> in <#C1|general> <!here>"),
    ("<ftp://x|y>", "<ftp://x|y>"),
    ("plain -x --help", "plain -x --help"),
    ("", ""),
])
def test_decode(raw, expected):
    assert decode(raw) == expected
