"""End-to-end: runs the generated configuration inside a real Fluent Bit (Docker)."""
import os

import pytest

from cribl2fb.cli import convert
from fb_harness import docker_available, run_with_samples

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
pytestmark = pytest.mark.skipif(not docker_available(), reason="docker/fluent-bit indisponível")


def by(records, key, value):
    return [r for r in records if r.get(key) == value]


def test_single_instance_export(tmp_path):
    out = tmp_path / "out"
    convert(os.path.join(FIX, "cribl_home"), str(out), {})
    res, logs = run_with_samples(str(out), {
        "cribl.in_syslog_udp": [
            "<38>Dec 17 10:00:00 server1 sshd[123]: Failed password for root from 1.2.3.4 port 2222 ssh2",
            "<86>Dec 17 10:00:01 server1 CRON[55]: pam_unix(cron:session): session opened for user root",
            "<15>Dec 17 10:00:02 server1 app[1]: debug stuff",
            "<165>1 2026-12-17T10:00:03.000Z host2 myapp 42 ID47 - hello world"],
        "cribl.in_udp_fw": [
            "src=10.1.1.1 dst=8.8.8.8 dpt=22 action=deny password=secret card=4111111111111111",
            "healthcheck ok",
            "src=10.0.0.99 dst=1.1.1.1 dpt=443 action=allow"],
        "cribl.in_tcp_app": ['{"level":"debug","msg":"hi","user":"bob","request":{"status":503,"path":"/x"}}'],
    })
    assert "cribl2fb] erro" not in logs, logs
    splunk = res["cribl_splunk"]
    assert len(splunk) == 2  # CRON session and debug severity dropped
    ssh = by(splunk, "appname", "sshd")[0]
    assert ssh["user"] == "root" and ssh["src_ip"] == "1.2.3.4" and ssh["auth_result"] == "failure"
    assert ssh["alert"] == "critical" and ssh["severityName"] == "info" and "procid" not in ssh
    other = by(splunk, "appname", "myapp")[0]
    assert other["sourcetype"] == "syslog:myapp" and other["message"] == "hello world"
    assert not any(k.startswith("__") for r in splunk for k in r)

    es = res["cribl_es"]
    fw = by(es, "vendor", "acme-fw")
    assert len(fw) == 1  # healthcheck filtered, scanner dropped
    fw = fw[0]
    assert fw["source_ip"] == "10.1.1.1" and fw["dest_ip"] == "8.8.8.8" and fw["service"] == "ssh"
    assert fw["severity"] == "high" and fw["blocked"] is True and fw["internal"] is True
    assert "password=REDACTED" in fw["log"] and "4111********1111" in fw["log"]
    assert fw["env"] == "prod" and fw["datacenter"] == "dc1"
    assert fw["kv"] == "source_ip=10.1.1.1 dest_ip=8.8.8.8 action=deny"
    app = by(es, "user", "bob")[0]
    assert app["request_status"] == 503 and app["error"] is True and "processed" not in app


def test_dynamic_routing_and_pack(tmp_path):
    out = tmp_path / "out"
    convert(os.path.join(FIX, "distributed"), str(out), {"group": "edge"})
    res, logs = run_with_samples(str(out), {"cribl.in_udp": ["ERROR code=42 boom", "all good"]})
    assert res["cribl_errors"] == [{"log": "ERROR code=42 boom", "code": "42", "stage": "pack", "code_num": 42}]
    assert res["cribl_archive"] == [{"log": "all good", "stage": "main"}]
