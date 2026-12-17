import pytest

from cribl2fb.regex import (Untranslatable, js_replacement_to_lua, parse_cribl_regex, to_lua_patterns,
                            to_onigmo)
from luahelp import HAS_LUAJIT, run_lua


def test_parse_cribl_regex():
    assert parse_cribl_regex("/a(?<x>b)/gi") == ("a(?<x>b)", "gi")
    assert parse_cribl_regex("plain") == ("plain", "")


def test_onigmo_flags():
    assert to_onigmo("abc", "i") == "(?i)abc"
    assert to_onigmo("a\\/b", "") == "a/b"


@pytest.mark.parametrize("js,lua", [
    (r"\d+", "%d+"),
    (r"^foo\.bar$", "^foo%.bar$"),
    (r"[a-z0-9_-]+", "[a-z0-9_%-]+"),
    (r"\d{3}-\d{4}", "%d%d%d%-%d%d%d%d"),
    (r"a{1,3}", "aa?a?"),
    (r"(\w+)=(\S+)", "([%w_]+)=(%S+)"),
    (r"x.*?y", "x.-y"),
])
def test_lua_patterns(js, lua):
    pats, _ = to_lua_patterns(js)
    assert pats == [lua]


def test_alternation_becomes_variants():
    pats, _ = to_lua_patterns("error|fail(ed)?", need_captures=False)
    assert pats == ["error", "failed", "fail"]


def test_named_groups():
    pats, names = to_lua_patterns(r"user=(?<user>\w+) id=(?<id>\d+)")
    assert names == ["user", "id"]


def test_case_insensitive():
    pats, _ = to_lua_patterns("ab", "i")
    assert pats == ["[aA][bB]"]


@pytest.mark.parametrize("js", [r"(ab)+", r"(?=x)", r"(a|b)c", r"\1"])
def test_untranslatable(js):
    with pytest.raises(Untranslatable):
        to_lua_patterns(js, need_captures=True)


def test_replacement():
    assert js_replacement_to_lua("$1-$2 100%") == "%1-%2 100%%"


@pytest.mark.skipif(not HAS_LUAJIT, reason="luajit ausente")
def test_patterns_execute_in_lua():
    pats, _ = to_lua_patterns(r"\bfail(ed)?\b", "i", need_captures=False)
    src = "local ps = {%s}\nlocal hits = 0\nfor _, s in ipairs({'Login FAILED now', 'failure', 'it fail'}) do\n" \
          "  for _, p in ipairs(ps) do if s:find(p) then hits = hits + 1 break end end\nend\nprint(hits)" % \
          ", ".join('"%s"' % p.replace("\\", "\\\\") for p in pats)
    assert run_lua(src).strip() == "2"
