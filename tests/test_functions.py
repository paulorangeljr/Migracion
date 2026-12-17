"""Per-function conversion tests. Lua-only results are executed with LuaJIT."""
import json
import os

import pytest
import yaml

from cribl2fb.cli import convert
from luahelp import HAS_LUAJIT, run_chain_lua

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def build(tmp_path, functions, options=None):
    src = tmp_path / "pipe.yml"
    src.write_text(yaml.safe_dump({"id": "p", "conf": {"functions": functions}}))
    out = tmp_path / "out"
    opts = {"raw_field": "_raw", "lookup_dir": os.path.join(FIX, "cribl_home", "data", "lookups")}
    opts.update(options or {})
    report = convert(str(src), str(out), opts)
    cfg = yaml.safe_load((out / "fluent-bit.yaml").read_text())
    procs = cfg["pipeline"]["inputs"][0].get("processors", {}).get("logs", [])
    return out, procs, report


def run(tmp_path, functions, records, options=None):
    out, procs, report = build(tmp_path, functions, options)
    assert all(p["name"] == "lua" for p in procs), procs
    script = str(out / procs[0]["script"])
    res = run_chain_lua(script, [p["call"] for p in procs], records)
    for r in res:
        r.pop("@ts", None)
    return res, report


pytestmark = pytest.mark.skipif(not HAS_LUAJIT, reason="luajit ausente")


def test_eval_add_remove_keep(tmp_path):
    res, _ = run(tmp_path, [{"id": "eval", "conf": {
        "add": [{"name": "a", "value": "1+1"}, {"name": "nested.x", "value": "'y'"},
                {"name": "off", "value": "'no'", "disabled": True}],
        "remove": ["tmp_*", "junk"], "keep": ["tmp_keep"]}}],
        [{"_raw": "x", "tmp_1": 1, "tmp_keep": 2, "junk": 3}])
    assert res == [{"_raw": "x", "a": 2, "nested": {"x": "y"}, "tmp_keep": 2}]


def test_filter_and_drop(tmp_path):
    res, _ = run(tmp_path, [{"id": "drop", "filter": "level == 'debug' || /noise/.test(_raw)"}],
                 [{"_raw": "ok", "level": "info"}, {"_raw": "a", "level": "debug"}, {"_raw": "noise!"}])
    assert [r["_raw"] for r in res] == ["ok"]


def test_mask_with_groups(tmp_path):
    res, _ = run(tmp_path, [{"id": "mask", "conf": {"rules": [
        {"matchRegex": r"/(\d{4})\d{8}(\d{4})/g", "replaceExpr": "`${g1}****${g2}`"},
        {"matchRegex": "/secret=\\w+/", "replaceExpr": "'secret=***'"}], "fields": ["_raw", "msg*"]}}],
        [{"_raw": "card 4111111111111111 secret=abc", "msg1": "x 1234567812345678"}])
    assert res[0]["_raw"] == "card 4111****1111 secret=***"
    assert res[0]["msg1"] == "x 1234****5678"


def test_rename_expr(tmp_path):
    res, _ = run(tmp_path, [{"id": "rename", "conf": {
        "rename": [{"currentName": "a.b", "newName": "ab"}],
        "renameExpr": "name.startsWith('x_') ? name.substring(2) : name"}}],
        [{"_raw": "r", "a": {"b": 1}, "x_y": 2}])
    assert res == [{"_raw": "r", "a": {}, "ab": 1, "y": 2}]


def test_serialize_variants(tmp_path):
    res, _ = run(tmp_path, [
        {"id": "serialize", "conf": {"type": "json", "fields": ["a", "b"], "dstField": "j"}},
        {"id": "serialize", "conf": {"type": "kvp", "fields": ["a", "b"], "dstField": "kv"}},
        {"id": "serialize", "conf": {"type": "csv", "fields": ["a", "b", "c"], "dstField": "csv"}},
    ], [{"_raw": "x", "a": 1, "b": "two words", "c": "q\"x"}])
    r = res[0]
    assert json.loads(r["j"]) == {"a": 1, "b": "two words"}
    assert r["kv"] == 'a=1 b="two words"'
    assert r["csv"] == '1,two words,"q""x"'


def test_parser_kvp_csv_json(tmp_path):
    res, _ = run(tmp_path, [
        {"id": "serde", "filter": "type == 'kv'", "conf": {"mode": "extract", "type": "kvp", "srcField": "_raw"}},
        {"id": "serde", "filter": "type == 'csv'", "conf": {"mode": "extract", "type": "csv", "srcField": "_raw",
                                                            "fields": ["f1", "f2", "f3"]}},
        {"id": "serde", "filter": "type == 'json'", "conf": {"mode": "extract", "type": "json", "srcField": "_raw",
                                                             "dstField": "obj", "remove": ["drop"]}},
    ], [{"type": "kv", "_raw": 'user=bob msg="hello world" n=3'},
        {"type": "csv", "_raw": 'a,"b,c",d'},
        {"type": "json", "_raw": '{"x": 1, "drop": 2}'}])
    assert res[0]["user"] == "bob" and res[0]["msg"] == "hello world" and res[0]["n"] == "3"
    assert (res[1]["f1"], res[1]["f2"], res[1]["f3"]) == ("a", "b,c", "d")
    assert res[2]["obj"] == {"x": 1}


def test_lookup(tmp_path):
    res, report = run(tmp_path, [{"id": "lookup", "conf": {
        "file": "ports.csv", "inFields": [{"eventField": "port", "lookupField": "port"}],
        "outFields": [{"lookupField": "service", "eventField": "svc", "defaultValue": "unknown"}]}}],
        [{"_raw": "x", "port": "22"}, {"_raw": "y", "port": "9"}])
    assert [r["svc"] for r in res] == ["ssh", "unknown"]


def test_code_function(tmp_path):
    res, report = run(tmp_path, [{"id": "code", "conf": {"code": """
        const words = __e._raw.split(/\\s+/);
        __e.first = words[0];
        __e.upper = words.map(w => w.toUpperCase()).join('_');
        if (words.length > 2) { __e.long = true }
    """}}], [{"_raw": "a b c"}])
    assert res == [{"_raw": "a b c", "first": "a", "upper": "A_B_C", "long": True}]


def test_time_assignment_changes_timestamp(tmp_path):
    res, _ = run(tmp_path, [{"id": "eval", "conf": {"add": [{"name": "_time", "value": "1600000000"}]}}],
                 [{"_raw": "x"}])
    assert res == [{"_raw": "x"}]


def test_flatten_numerify(tmp_path):
    res, _ = run(tmp_path, [{"id": "flatten", "conf": {}}, {"id": "numerify", "conf": {}}],
                 [{"_raw": "x", "req": {"status": "200", "h": {"a": "b"}}}])
    assert res == [{"_raw": "x", "req_status": 200, "req_h_a": "b"}]


def test_unroll(tmp_path):
    res, _ = run(tmp_path, [{"id": "unroll", "conf": {"srcExpr": "items", "dstField": "item"}}],
                 [{"_raw": "x", "items": ["a", "b"]}])
    assert [r["item"] for r in res] == ["a", "b"]


def test_auto_timestamp(tmp_path):
    out, procs, _ = build(tmp_path, [{"id": "auto_timestamp", "conf": {"srcField": "_raw"}}])
    res = run_chain_lua(str(out / procs[0]["script"]), [p["call"] for p in procs],
                        [{"_raw": "2026-12-17T10:00:00Z hello"}, {"_raw": "1700000123 x"}])
    assert res[0]["@ts"] == 1797501600
    assert res[1]["@ts"] == 1700000000.0  # not a pure epoch -> unchanged


def test_final_function_with_filter(tmp_path):
    res, _ = run(tmp_path, [
        {"id": "eval", "filter": "a == 1", "final": True, "conf": {"add": [{"name": "x", "value": "'first'"}]}},
        {"id": "eval", "conf": {"add": [{"name": "y", "value": "'second'"}]}},
    ], [{"_raw": "1", "a": 1}, {"_raw": "2", "a": 2}])
    assert res[0].get("y") is None and res[0]["x"] == "first"
    assert res[1]["y"] == "second"


def test_untranslatable_becomes_todo(tmp_path):
    out, procs, report = build(tmp_path, [
        {"id": "code", "conf": {"code": "__e.h = C.Mask.sha256(__e._raw)"}},
        {"id": "geoip", "conf": {"file": "x.mmdb"}},
        {"id": "mask", "conf": {"rules": [{"matchRegex": "/(ab)+/", "replaceExpr": "'x'"}]}},
    ])
    todos = [i for i in report.items if i.level == "todo"]
    assert len(todos) == 3
    lua = (out / procs[0]["script"]).read_text()
    assert "TODO(cribl2fb)" in lua and "C.Mask.sha256" in lua


def test_native_steps_for_regex(tmp_path):
    out, procs, report = build(tmp_path, [
        {"id": "regex_extract", "filter": "host == 'a'", "conf": {"source": "_raw", "regex": "/u=(?<user>\\w+)/i"}},
        {"id": "regex_filter", "conf": {"regexList": [{"regex": "/x+/"}, {"regex": "/y/"}]}},
    ])
    assert procs[0] == {"name": "content_modifier", "action": "extract", "key": "_raw",
                        "pattern": "(?i)u=(?<user>\\w+)",
                        "condition": {"op": "and", "rules": [{"field": "$host", "op": "eq", "value": "a"}]}}
    assert procs[1]["condition"]["rules"][0] == {"field": "$_raw", "op": "regex", "value": "(?:x+)|(?:y)"}
    assert procs[2]["name"] == "grep"
