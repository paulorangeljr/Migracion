"""Differential tests: the same JS runs in Node (reference) and, translated, in LuaJIT."""
import pytest

from luahelp import HAS_LUAJIT, HAS_NODE, lua_eval_expr, lua_run_code, node_eval_expr, node_run_code

pytestmark = pytest.mark.skipif(not (HAS_LUAJIT and HAS_NODE), reason="precisa de luajit e node")

EVENT = {
    "_raw": "Dec 17 10:00:00 host1 sshd[42]: Failed password for root from 10.1.2.3 port 2222",
    "host": "Host1", "status": "503", "bytes": 1234, "level": "ERROR", "empty": "", "zero": 0,
    "tags": ["a", "b", "c"], "nested": {"user": {"name": "ann", "id": 7}}, "csv": "a,b,,d",
    "json": '{"k": "v", "n": [1, 2, 3]}',
}

EXPRESSIONS = [
    "host == 'Host1' && level === 'ERROR'",
    "status == 503",
    "status === 503",
    "parseInt(status) >= 500",
    "bytes / 1000",
    "bytes % 7",
    "status + 1",
    "bytes + 1",
    "'x' + bytes",
    "host.toLowerCase()",
    "_raw.includes('Failed')",
    "_raw.startsWith('Dec') && !_raw.endsWith('xx')",
    "_raw.indexOf('sshd')",
    "_raw.substring(4, 6)",
    "_raw.slice(-4)",
    "_raw.split(' ')[4]",
    "_raw.split(' ').length",
    "/failed/i.test(_raw)",
    "/^Dec \\d+/.test(_raw)",
    "_raw.match(/from (\\S+) port (\\d+)/)[1]",
    "_raw.match(/nomatch/)",
    "_raw.replace(/\\d+/g, '#')",
    "_raw.replace(/(\\d+)\\.(\\d+)/, '$2.$1')",
    "_raw.replace('root', 'r**t')",
    "host.replace(/o/g, (m) => m.toUpperCase())",
    "empty || 'default'",
    "zero || 'zero-falsy'",
    "__e.missing ?? 'nullish'",
    "zero ?? 'not-used'",
    "empty ? 'a' : 'b'",
    "tags.includes('b')",
    "tags.join('|')",
    "tags.length",
    "tags[0]",
    "nested.user.name",
    "nested['user'].id * 2",
    "csv.split(',')",
    "JSON.parse(json).n[2]",
    "JSON.stringify({a: 1, b: 'x'})",
    "typeof bytes",
    "typeof missing",
    "Math.round(2.5) + Math.floor(-1.5)",
    "`${host}-${status}`",
    "level.toUpperCase() === 'ERROR' ? 1 : 0",
    "!host",
    "__e.missing == null",
    "__e.missing === undefined",
    "Object.keys(nested.user).length",
    "[1, 2, 3].map(x => x * 2)",
    "tags.filter(t => t != 'b').length",
    "host.padStart(8, '*')",
    "(1.23456).toFixed(2)",
    "Number('42') + 1",
    "String(bytes).length",
    "_raw.trim().length > 10",
    "'a-b-c'.split('-', 2)",
]


@pytest.mark.parametrize("expr", EXPRESSIONS)
def test_expression_matches_node(expr):
    assert lua_eval_expr(expr, EVENT) == node_eval_expr(expr, EVENT)


CODES = [
    "__e.a = 1; __e.b = __e.a + 1;",
    """
    let total = 0;
    for (let i = 0; i < 5; i++) { if (i == 2) continue; total += i; }
    __e.total = total;
    """,
    """
    const parts = __e._raw.split(' ');
    __e.month = parts[0];
    __e.n = parts.length;
    var flag = false;
    if (parts.length > 3) { flag = true; }
    __e.flag = flag;
    """,
    """
    for (const t of __e.tags) { __e['tag_' + t] = true; }
    for (const k in __e.nested.user) { __e['u_' + k] = __e.nested.user[k]; }
    """,
    """
    switch (__e.level) {
      case 'INFO': __e.sev = 6; break;
      case 'ERROR': __e.sev = 3; break;
      default: __e.sev = 7;
    }
    """,
    """
    function classify(s) { return s >= 500 ? 'server' : (s >= 400 ? 'client' : 'ok'); }
    __e.cls = classify(parseInt(__e.status));
    """,
    """
    try { __e.parsed = JSON.parse('not json'); } catch (err) { __e.parse_error = true; }
    """,
    """
    let i = 0; while (true) { i++; if (i > 3) break; } __e.i = i;
    """,
    "delete __e.tags; delete __e['json']; __e.host = __e.host.toUpperCase();",
    """
    const m = __e._raw.match(/for (\\w+) from ([\\d.]+)/);
    if (m) { __e.user = m[1]; __e.ip = m[2]; }
    """,
    "__e.count = (__e.count || 0) + 1; __e.level ||= 'x'; __e.newf ??= 'set';",
    "__e.obj = {a: 1, list: [1, 'two']}; __e.arr = [...__e.tags, 'd'];",
]


@pytest.mark.parametrize("code", CODES)
def test_code_matches_node(code):
    assert lua_run_code(code, dict(EVENT)) == node_run_code(code, dict(EVENT))
