"""Loads a Cribl Stream configuration export (directory, single file, or .crbl/.tgz pack)."""
from __future__ import annotations

import json
import os
import tarfile
import tempfile
from dataclasses import dataclass, field

import yaml


@dataclass
class Model:
    name: str = "cribl"
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    routes: list = field(default_factory=list)
    pipelines: dict = field(default_factory=dict)
    packs: dict = field(default_factory=dict)
    vars: dict = field(default_factory=dict)
    lookups: dict = field(default_factory=dict)   # basename -> path
    sources: list = field(default_factory=list)   # files read

    def resolve_output(self, oid):
        if oid in (None, "", "default"):
            d = self.outputs.get("default")
            if isinstance(d, dict) and d.get("defaultId"):
                return d["defaultId"]
            return "default"
        return oid


def _load_yaml(path):
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    if path.endswith(".json"):
        return json.loads(txt)
    return yaml.safe_load(txt) or {}


def _layer_rank(path):
    parts = path.replace("\\", "/").split("/")
    if "local" in parts:
        return 1
    return 0


def _pipeline_from_doc(doc, fallback_id):
    """Accepts conf.yml content or UI JSON export ({id, conf: {...}})."""
    if isinstance(doc, dict) and "conf" in doc and isinstance(doc["conf"], dict) and "functions" in doc["conf"]:
        return doc.get("id") or fallback_id, doc["conf"]
    if isinstance(doc, dict) and "functions" in doc:
        return doc.get("id") or fallback_id, doc
    return None, None


def find_groups(root):
    groups = set()
    for dirpath, dirnames, _ in os.walk(root):
        parts = dirpath.replace("\\", "/").split("/")
        if "groups" in parts:
            i = parts.index("groups")
            if i + 1 < len(parts):
                groups.add(parts[i + 1])
    return sorted(groups)


def load(path, group=None) -> Model:
    if os.path.isfile(path) and (path.endswith((".crbl", ".tgz", ".tar.gz"))):
        tmp = tempfile.mkdtemp(prefix="cribl2fb_")
        with tarfile.open(path) as t:
            t.extractall(tmp, filter="data")
        m = load(tmp, group)
        m.name = os.path.basename(path).split(".")[0]
        return m
    if os.path.isfile(path):
        return _load_file(path)
    groups = find_groups(path)
    if groups and group is None and len(groups) > 1:
        raise SystemExit(f"Export com vários worker groups {groups}: use --group NOME")
    if groups and group is None:
        group = groups[0]
    return _load_dir(path, group)


def _load_file(path):
    m = Model(name=os.path.splitext(os.path.basename(path))[0])
    doc = _load_yaml(path)
    base = os.path.basename(path)
    m.sources.append(path)
    if base.startswith("inputs"):
        m.inputs.update(doc.get("inputs", doc))
    elif base.startswith("outputs"):
        m.outputs.update(doc.get("outputs", doc))
    elif base in ("route.yml", "routes.yml"):
        m.routes = doc.get("routes", [])
    else:
        fallback = os.path.basename(os.path.dirname(path)) if base == "conf.yml" else os.path.splitext(base)[0]
        pid, conf = _pipeline_from_doc(doc, fallback)
        if pid is None and isinstance(doc, list):
            for item in doc:
                pid2, conf2 = _pipeline_from_doc(item, fallback)
                if pid2:
                    m.pipelines[pid2] = conf2
        elif pid:
            m.pipelines[pid] = conf
        else:
            raise SystemExit(f"Não reconheci o arquivo {path} como pipeline/inputs/outputs/routes do Cribl")
    return m


def _is_pack_dir(d):
    return os.path.isfile(os.path.join(d, "package.json")) and (
        os.path.isdir(os.path.join(d, "default")) or os.path.isdir(os.path.join(d, "local")))


def _load_dir(root, group=None, is_pack=False):
    m = Model(name=os.path.basename(os.path.abspath(root)))
    files = []
    pack_dirs = []
    for dirpath, dirnames, filenames in os.walk(root):
        norm = dirpath.replace("\\", "/")
        parts = norm.split("/")
        if group and "groups" in parts:
            i = parts.index("groups")
            if i + 1 < len(parts) and parts[i + 1] != group:
                dirnames[:] = []
                continue
        if dirpath != root and _is_pack_dir(dirpath):
            pack_dirs.append(dirpath)
            dirnames[:] = []
            continue
        if not is_pack and "packs" in parts[-1:]:
            # $CRIBL_HOME/.../packs/<name>
            pass
        for fn in filenames:
            files.append(os.path.join(dirpath, fn))
    files.sort(key=lambda p: (_layer_rank(p), p))
    for p in files:
        base = os.path.basename(p)
        parent = os.path.basename(os.path.dirname(p))
        grand = os.path.basename(os.path.dirname(os.path.dirname(p)))
        try:
            if base == "conf.yml" and grand == "pipelines":
                pid, conf = _pipeline_from_doc(_load_yaml(p), parent)
                if pid:
                    m.pipelines[parent] = conf
                    m.sources.append(p)
            elif base in ("route.yml", "routes.yml") and parent in ("pipelines", "cribl", "routes") or \
                    (base == "route.yml"):
                doc = _load_yaml(p)
                if isinstance(doc, dict) and "routes" in doc:
                    m.routes = doc["routes"]
                    m.sources.append(p)
            elif base == "inputs.yml":
                doc = _load_yaml(p)
                for k, v in (doc.get("inputs") or {}).items():
                    m.inputs[k] = {**m.inputs.get(k, {}), **(v or {})}
                m.sources.append(p)
            elif base == "outputs.yml":
                doc = _load_yaml(p)
                for k, v in (doc.get("outputs") or {}).items():
                    m.outputs[k] = {**m.outputs.get(k, {}), **(v or {})}
                m.sources.append(p)
            elif base == "vars.yml":
                doc = _load_yaml(p)
                for k, v in (doc or {}).items():
                    val = v.get("value") if isinstance(v, dict) else v
                    typ = v.get("type") if isinstance(v, dict) else None
                    if typ == "number":
                        try:
                            val = float(val) if "." in str(val) else int(val)
                        except ValueError:
                            pass
                    elif typ == "boolean":
                        val = str(val).lower() == "true"
                    elif typ == "expression":
                        continue
                    m.vars[f"C.vars.{k}"] = val
                m.sources.append(p)
            elif base.endswith((".csv", ".csv.gz")) and "lookups" in p.replace("\\", "/").split("/"):
                m.lookups[base] = p
        except yaml.YAMLError as ex:
            raise SystemExit(f"YAML inválido em {p}: {ex}")
    for d in pack_dirs:
        pk = _load_dir(d, None, is_pack=True)
        try:
            with open(os.path.join(d, "package.json"), encoding="utf-8") as f:
                name = json.load(f).get("name") or os.path.basename(d)
        except (ValueError, OSError):
            name = os.path.basename(d)
        pk.name = name
        m.packs[name] = pk
        m.packs.setdefault(os.path.basename(d), pk)
        for k, v in pk.lookups.items():
            m.lookups.setdefault(k, v)
    return m
