"""cribl2fb: converte configurações do Cribl Stream para Fluent Bit (YAML + processors + Lua)."""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .chains import build_chains, map_output
from .convert import Ctx, Report
from .emit import build_report, build_yaml, write_all
from .loader import load


def synthesize_inputs(model, options, report):
    """Pipeline-only exports: create one UDP input per pipeline so the result runs."""
    if model.inputs or not model.pipelines:
        return
    port = int(options.get("base_port", 5140))
    if model.routes:
        model.inputs["in_udp"] = {"type": "raw_udp", "port": port, "host": "0.0.0.0"}
        report.add("info", "input in_udp", f"export sem sources: criado input UDP {port} usando as rotas")
        return
    for i, pid in enumerate(sorted(model.pipelines)):
        iid = f"in_{pid}"
        model.inputs[iid] = {"type": "raw_udp", "port": port + i, "host": "0.0.0.0",
                             "sendToRoutes": False, "connections": [{"pipeline": pid, "output": "default"}]}
        report.add("info", f"input {iid}", f"export só com pipelines: '{pid}' ligado a um input UDP na porta {port + i}")


def convert(src, out_dir, options) -> Report:
    model = load(src, options.get("group"))
    report = Report()
    synthesize_inputs(model, options, report)
    parsers = {}
    lookups_used = set()
    chains = build_chains(model, options, report, parsers, lookups_used)
    ctx = Ctx(options, report, {}, [], parsers, lookups_used)
    outputs_map = {}
    for oid, oconf in model.outputs.items():
        if oid == "default" or not isinstance(oconf, dict) or oconf.get("disabled"):
            continue
        outputs_map[oid] = map_output(oid, oconf, ctx)
    yaml_text, luas = build_yaml(chains, outputs_map, model, parsers, report, options)
    missing = {os.path.basename(x) for x in lookups_used} - set(model.lookups)
    report_md = build_report(report, chains, model, out_dir, missing)
    write_all(out_dir, yaml_text, luas, report, report_md, model, lookups_used, options)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cribl2fb", description=__doc__)
    ap.add_argument("source", help="diretório do export do Cribl ($CRIBL_HOME, groups/<g>, pack), arquivo conf.yml/"
                                   "JSON de pipeline, ou pack .crbl")
    ap.add_argument("-o", "--out", default="fluentbit-out", help="diretório de saída (padrão: fluentbit-out)")
    ap.add_argument("--group", help="worker group (exports distribuídos)")
    ap.add_argument("--raw-field", default="log", help="campo do Fluent Bit que corresponde ao _raw do Cribl "
                                                       "(padrão: log)")
    ap.add_argument("--lookup-dir", default="/fluent-bit/etc/cribl/lookups",
                    help="onde os CSVs de lookup estarão em runtime")
    ap.add_argument("--base-port", type=int, default=5140, help="porta UDP inicial para exports só com pipelines")
    ap.add_argument("--strict", action="store_true", help="sai com código 2 se houver TODOs")
    ap.add_argument("--version", action="version", version=f"cribl2fb {__version__}")
    a = ap.parse_args(argv)
    options = {"raw_field": a.raw_field, "lookup_dir": a.lookup_dir, "group": a.group, "base_port": a.base_port}
    report = convert(a.source, a.out, options)
    print(f"✔ Gerado em {a.out}/: fluent-bit.yaml, scripts/*.lua, MIGRATION_REPORT.md")
    print(f"  TODO: {report.count('todo')}  avisos: {report.count('warn')}  info: {report.count('info')}")
    for i in report.items:
        if i.level == "todo":
            print(f"  - TODO {i.where}: {i.message}")
    if a.strict and report.count("todo"):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
