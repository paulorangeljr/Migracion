"""Runs a generated config in a real Fluent Bit (Docker), replacing network inputs
with `dummy` inputs that emit given sample lines, and outputs with files."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import time
import uuid

import yaml

IMAGE = os.environ.get("FLUENT_BIT_IMAGE", "fluent/fluent-bit:latest")


def docker_available():
    if shutil.which("docker") is None:
        return False
    try:
        subprocess.run(["docker", "image", "inspect", IMAGE], check=True, capture_output=True, timeout=30)
        return True
    except Exception:
        return False


def run_with_samples(out_dir, samples, seconds=5):
    """samples: {input_tag: [raw line or dict, ...]}. Returns {output_alias: [records]}."""
    cfg = yaml.safe_load(open(os.path.join(out_dir, "fluent-bit.yaml"), encoding="utf-8"))
    new_inputs = []
    for inp in cfg["pipeline"]["inputs"]:
        lines = samples.get(inp["tag"], [])
        for line in lines:
            d = {"name": "dummy", "tag": inp["tag"], "samples": 1,
                 "dummy": json.dumps(line if isinstance(line, dict) else {"log": line})}
            if "processors" in inp:
                d["processors"] = copy.deepcopy(inp["processors"])
            new_inputs.append(d)
    cfg["pipeline"]["inputs"] = new_inputs
    os.makedirs(os.path.join(out_dir, "results"), exist_ok=True)
    for f in os.listdir(os.path.join(out_dir, "results")):
        os.remove(os.path.join(out_dir, "results", f))
    outs = []
    for o in cfg["pipeline"]["outputs"]:
        d = {"name": "file", "path": "/work/results", "file": o["alias"] + ".jsonl", "format": "plain"}
        for k in ("match", "match_regex"):
            if k in o:
                d[k] = o[k]
        outs.append(d)
    cfg["pipeline"]["outputs"] = outs
    cfg["service"]["http_server"] = "off"
    test_cfg = os.path.join(out_dir, "fluent-bit.test.yaml")
    with open(test_cfg, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    name = "cribl2fb_" + uuid.uuid4().hex[:8]
    abs_out = os.path.abspath(out_dir)
    subprocess.run(["docker", "run", "-d", "--name", name, "-v", f"{abs_out}:/work",
                    "-v", f"{os.path.join(abs_out, 'lookups')}:/fluent-bit/etc/cribl/lookups",
                    IMAGE, "-c", "/work/fluent-bit.test.yaml"], check=True, capture_output=True)
    try:
        time.sleep(seconds)
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True).stdout + \
            subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    results = {}
    rdir = os.path.join(out_dir, "results")
    for fn in os.listdir(rdir):
        with open(os.path.join(rdir, fn), encoding="utf-8") as f:
            results[fn[:-6]] = [json.loads(ln) for ln in f if ln.strip()]
    return results, logs
