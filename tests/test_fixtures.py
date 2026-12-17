"""Converts the sample Cribl exports and checks the generated artifacts."""
import os
import subprocess

import pytest
import yaml

from cribl2fb.cli import convert
from luahelp import HAS_LUAJIT

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture(scope="module")
def single(tmp_path_factory):
    out = tmp_path_factory.mktemp("single")
    report = convert(os.path.join(FIX, "cribl_home"), str(out), {"raw_field": "log"})
    return out, report, yaml.safe_load((out / "fluent-bit.yaml").read_text())


def test_inputs(single):
    out, report, cfg = single
    inputs = cfg["pipeline"]["inputs"]
    got = sorted((i["name"], i["port"], i["tag"]) for i in inputs)
    assert got == [("tcp", 9514, "cribl.in_syslog_tcp"), ("tcp", 9530, "cribl.in_tcp_app"),
                   ("udp", 9514, "cribl.in_syslog_udp"), ("udp", 9520, "cribl.in_udp_fw")]


def test_static_routes_need_no_rewrite(single):
    out, report, cfg = single
    assert "filters" not in cfg["pipeline"]
    outs = {o["alias"]: o.get("match_regex") or o.get("match") for o in cfg["pipeline"]["outputs"]}
    assert outs == {"cribl_splunk": r"^(cribl\.in_syslog_tcp|cribl\.in_syslog_udp)$",
                    "cribl_es": r"^(cribl\.in_tcp_app|cribl\.in_udp_fw)$"}


def test_report(single):
    out, report, cfg = single
    todos = {(i.where, i.message.split(":")[0]) for i in report.items if i.level == "todo"}
    assert ("app_json #5 aggregation", "função 'aggregation' não tem tradução automática") in todos
    assert any(w.startswith("app_json #4 code") for w, _ in todos)
    md = (out / "MIGRATION_REPORT.md").read_text()
    assert "TODO" in md and "C.Mask.md5" in md
    assert (out / "lookups" / "ports.csv").exists()


def test_disabled_things_are_skipped(single):
    out, report, cfg = single
    lua = (out / "scripts" / "in_udp_fw.lua").read_text()
    assert "should not appear" not in lua
    assert all(i["port"] != 9999 for i in cfg["pipeline"]["inputs"])


@pytest.mark.skipif(not HAS_LUAJIT, reason="luajit ausente")
def test_lua_scripts_compile(single):
    out, _, _ = single
    for fn in os.listdir(out / "scripts"):
        p = subprocess.run(["luajit", "-bl", str(out / "scripts" / fn)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr


def test_distributed_requires_group(tmp_path):
    with pytest.raises(SystemExit):
        convert(os.path.join(FIX, "distributed"), str(tmp_path), {})


def test_pack_and_dynamic_routing(tmp_path):
    convert(os.path.join(FIX, "distributed"), str(tmp_path), {"group": "edge"})
    cfg = yaml.safe_load((tmp_path / "fluent-bit.yaml").read_text())
    f = cfg["pipeline"]["filters"][0]
    assert f["name"] == "rewrite_tag" and f["rule"].startswith("$__cribl_route")
    matches = sorted(o["match"] for o in cfg["pipeline"]["outputs"])
    assert matches == ["cribl.in_udp.route.r_all", "cribl.in_udp.route.r_err"]
    lua = (tmp_path / "scripts" / "in_udp.lua").read_text()
    assert "'pack'" in lua or '"pack"' in lua
