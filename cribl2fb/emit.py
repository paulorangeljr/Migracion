"""Writes fluent-bit.yaml, Lua scripts, lookups and the migration report."""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
from importlib import resources

import yaml

from .chains import Chain, safe
from .condgen import ALWAYS
from .convert import FilterStep, LuaStep, NativeStep, Report
from .luagen import lua_str


def runtime_source() -> str:
    return resources.files("cribl2fb").joinpath("runtime.lua").read_text(encoding="utf-8")


class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_presenter)


def ydump(obj, indent=0):
    txt = yaml.dump(obj, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10000)
    pad = " " * indent
    return "".join(pad + ln + "\n" if ln.strip() else "\n" for ln in txt.splitlines())


# ----------------------------------------------------------------- Lua
def build_lua(chain: Chain, script_rel: str):
    """Groups consecutive Lua steps into callbacks. Returns (processors, lua_source)."""
    procs = []   # list of (label_list, processor dict)
    funcs = []
    callbacks = []
    group = []

    def flush():
        if not group:
            return
        cb = f"cb_{len(callbacks) + 1}"
        lines = [f"function {cb}(tag, ts, e)", "  ts = R.begin(e, ts)", "  local ok, r"]
        for idx, label in group:
            lines.append(f"  ok, r = pcall(S[{idx}], e)  -- {label}")
            lines.append(f"  if not ok then R.err({lua_str(label)}, r) elseif r == DROP then return -1, 0, 0 end")
        last_idx, last_label = group[-1]
        if any(isinstance(s, LuaStep) and s.splits for s in [funcs[last_idx - 1][1]]):
            lines += [
                "  if ok and type(r) == \"table\" and r.__split then",
                "    local out = {}",
                "    for i, c in ipairs(r.__split) do c[\"_time\"] = nil; out[i] = c end",
                "    return 2, ts, out",
                "  end",
            ]
        lines.append("  return R.finish(e, ts)")
        lines.append("end")
        callbacks.append("\n".join(lines))
        procs.append(([lbl for _, lbl in group], {"name": "lua", "script": script_rel, "call": cb}))
        group.clear()

    for step in chain.steps:
        if isinstance(step, LuaStep):
            funcs.append((step.label, step))
            group.append((len(funcs), step.label))
            if step.splits:
                flush()
            continue
        flush()
        if isinstance(step, NativeStep):
            p = dict(step.proc)
            if step.cond is not ALWAYS and step.cond != ALWAYS:
                p["condition"] = step.cond
            procs.append(([step.label], p))
        elif isinstance(step, FilterStep):
            procs.append(([step.label], dict(step.proc)))
    flush()

    src = [runtime_source(), "", "local DROP = {}", "local K = {}", "local S = {}", ""]
    for name, code in chain.hoisted:
        src.append(f"K.{name} = {code}")
    src.append("")
    for i, (label, step) in enumerate(funcs, 1):
        src.append(f"-- [{i}] {label}")
        src.append(f"S[{i}] = function(e)")
        body = ["  " + ln for b in step.body for ln in b.split("\n")]
        if step.gate:
            src.append(f"  if {step.gate} then")
            src += ["  " + ln for ln in body]
            src.append("  end")
        else:
            src += body
        src.append("end")
        src.append("")
    src += callbacks
    lua = "\n".join(src) + "\n"
    return procs, lua, bool(funcs)


# ----------------------------------------------------------------- YAML
def build_yaml(chains, outputs_map, model, parsers, report: Report, options):
    lines = [
        "# Gerado por cribl2fb (Cribl Stream -> Fluent Bit) em " + _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        f"# Itens pendentes: {report.count('todo')} TODO, {report.count('warn')} avisos. Veja MIGRATION_REPORT.md",
        "# Requer Fluent Bit >= 4.0 (processors com 'condition').",
        "",
    ]
    service = {"service": {"flush": 1, "log_level": options.get("log_level", "info"),
                           "http_server": "on", "http_listen": "0.0.0.0", "http_port": 2020}}
    lines.append(ydump(service).rstrip())
    lines.append("")
    if parsers:
        lines.append(ydump({"parsers": list(parsers.values())}).rstrip())
        lines.append("")
    lines.append("pipeline:")
    lines.append("  inputs:")
    luas = {}
    for ch in chains:
        script_rel = f"scripts/{ch.name}.lua"
        procs, lua, has_lua = build_lua(ch, script_rel)
        if has_lua:
            luas[script_rel] = lua
        lines.append(f"    # Cribl source: {ch.input_id}")
        inp = dict(ch.input)
        body = ydump([inp], 4).rstrip("\n")
        lines.append(body)
        if procs:
            lines.append("      processors:")
            lines.append("        logs:")
            for labels, p in procs:
                for lbl in labels:
                    lines.append(f"          # {lbl}")
                lines.append(ydump([p], 10).rstrip("\n"))
        lines.append("")
    # filters: dynamic routing via rewrite_tag
    filters = []
    for ch in chains:
        if ch.needs_rewrite:
            filters.append({"name": "rewrite_tag", "match": ch.tag,
                            "rule": f"$__cribl_route ^(.+)$ {ch.tag}.route.$1 false",
                            "emitter_name": f"route_{ch.name}"})
    if filters:
        filters.append({"name": "modify", "match": "cribl.*", "remove": "__cribl_route"})
        lines.append("  filters:")
        lines.append("    # roteamento dinâmico: cada evento recebe a tag da rota escolhida")
        lines.append(ydump(filters, 4).rstrip("\n"))
        lines.append("")
    # outputs
    tags_by_output = {}
    for ch in chains:
        for oid in ch.outputs:
            tags_by_output.setdefault(oid, []).append(ch.tag)
        for rid, oid in ch.route_outputs.items():
            tags_by_output.setdefault(oid, []).append(f"{ch.tag}.route.{rid}")
    lines.append("  outputs:")
    if not tags_by_output:
        tags_by_output["__stdout"] = ["*"]
    for oid, tags in tags_by_output.items():
        out = dict(outputs_map.get(oid) or {"name": "stdout", "alias": "cribl_" + safe(oid), "format": "json_lines"})
        if oid not in outputs_map and oid != "__stdout":
            if oid == "default" and not model.outputs:
                report.add("info", "output default", "export sem destinations: usando stdout")
            else:
                report.add("todo", f"output {oid}", "destination referenciada nas rotas mas não encontrada: "
                                                    "usando stdout")
        uniq = sorted(set(tags))
        if len(uniq) == 1:
            out["match"] = uniq[0]
        else:
            out["match_regex"] = "^(" + "|".join(t.replace(".", "\\.") for t in uniq) + ")$"
        lines.append(f"    # Cribl destination: {oid}")
        lines.append(ydump([out], 4).rstrip("\n"))
    return "\n".join(lines) + "\n", luas


# ----------------------------------------------------------------- report
LEVEL_TITLE = {"todo": "🔴 TODO (ação manual necessária)", "warn": "🟡 Avisos (aproximações)",
               "info": "🔵 Informações"}


def build_report(report: Report, chains, model, out_dir, lookups_missing):
    md = ["# Relatório de migração Cribl → Fluent Bit", ""]
    md.append(f"Origem: `{model.name}` · {len(model.pipelines)} pipelines · {len(model.routes)} rotas · "
              f"{len(model.inputs)} sources · {len(model.outputs)} destinations · {len(model.packs)} packs")
    md.append("")
    md.append("| Nível | Quantidade |")
    md.append("|---|---|")
    for lvl in ("todo", "warn", "info"):
        md.append(f"| {LEVEL_TITLE[lvl]} | {report.count(lvl)} |")
    md.append("")
    md.append("## Inputs gerados")
    md.append("")
    for ch in chains:
        outs = sorted(ch.outputs | set(ch.route_outputs.values()))
        md.append(f"- **{ch.input_id}** → `{ch.input['name']}` porta {ch.input.get('port', '-')}, tag `{ch.tag}`, "
                  f"{len(ch.steps)} etapas, outputs: {', '.join(outs) or '-'}"
                  + (" (roteamento dinâmico via rewrite_tag)" if ch.needs_rewrite else ""))
    md.append("")
    if lookups_missing:
        md.append("## Lookups não encontrados no export")
        md.append("")
        for f in sorted(lookups_missing):
            md.append(f"- `{f}`")
        md.append("")
    for lvl in ("todo", "warn", "info"):
        items = [i for i in report.items if i.level == lvl]
        if not items:
            continue
        md.append(f"## {LEVEL_TITLE[lvl]}")
        md.append("")
        for i in items:
            md.append(f"- **{i.where}**: {i.message}")
            if i.snippet:
                md.append("")
                md.append("  ```")
                md += ["  " + ln for ln in str(i.snippet).splitlines()[:40]]
                md.append("  ```")
        md.append("")
    md.append("## Como rodar")
    md.append("")
    md.append("```bash")
    md.append(f"docker run --rm -v $PWD/{os.path.basename(out_dir.rstrip('/'))}:/fluent-bit/etc/cribl "
              "-p 514:514/udp fluent/fluent-bit:latest -c /fluent-bit/etc/cribl/fluent-bit.yaml")
    md.append("```")
    md.append("")
    md.append("Os scripts Lua são referenciados de forma relativa ao diretório do `fluent-bit.yaml`.")
    return "\n".join(md) + "\n"


def write_all(out_dir, yaml_text, luas, report, report_md, model, lookups_used, options):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "fluent-bit.yaml"), "w", encoding="utf-8") as f:
        f.write(yaml_text)
    sdir = os.path.join(out_dir, "scripts")
    if os.path.isdir(sdir):
        for fn in os.listdir(sdir):
            if fn.endswith(".lua"):
                os.remove(os.path.join(sdir, fn))
    for rel, src in luas.items():
        p = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(src)
    copied = []
    for ref in lookups_used:
        base = os.path.basename(ref)
        if base in model.lookups:
            os.makedirs(os.path.join(out_dir, "lookups"), exist_ok=True)
            shutil.copy(model.lookups[base], os.path.join(out_dir, "lookups", base))
            copied.append(base)
    with open(os.path.join(out_dir, "MIGRATION_REPORT.md"), "w", encoding="utf-8") as f:
        f.write(report_md)
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump([i.__dict__ for i in report.items], f, ensure_ascii=False, indent=2)
    return copied
