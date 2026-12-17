"""Cribl functions / pipelines / routes -> abstract Fluent Bit steps."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import condgen
from .condgen import ALWAYS, NEVER, CondGen, NotNative, combine_and
from .fold import fold, truthy
from .grok import grok_to_regex
from .jsparse import JSSyntaxError, parse_expression
from .luagen import LuaGen, lua_str
from .regex import Untranslatable, named_groups, parse_cribl_regex, to_onigmo


# ----------------------------------------------------------------- steps
@dataclass
class LuaStep:
    body: list            # Lua lines operating on `e`; `return DROP` drops
    gate: str | None      # Lua boolean expression or None
    label: str
    splits: bool = False  # body returns {__split = records}


@dataclass
class NativeStep:
    proc: dict            # processor supporting `condition`
    cond: object          # ALWAYS or condition dict
    label: str


@dataclass
class FilterStep:
    proc: dict            # filter used as processor (no condition support)
    label: str


# ----------------------------------------------------------------- report
@dataclass
class ReportItem:
    level: str            # todo | warn | info
    where: str
    message: str
    snippet: str = ""


@dataclass
class Report:
    items: list = field(default_factory=list)

    def add(self, level, where, message, snippet=""):
        item = ReportItem(level, where, message, snippet)
        if not any(i.level == level and i.where == where and i.message == message for i in self.items):
            self.items.append(item)

    def count(self, level):
        return sum(1 for i in self.items if i.level == level)


# ----------------------------------------------------------------- context
class Ctx:
    def __init__(self, options, report, consts, hoisted, parsers, lookups_used):
        self.options = options
        self.raw_field = options.get("raw_field", "log")
        self.field_map = {"_raw": self.raw_field}
        self.report = report
        self.consts = consts
        self.hoisted = hoisted
        self.parsers = parsers          # name -> parser dict (shared across chains)
        self.lookups_used = lookups_used
        self.flag_n = 0
        self.where = ""

    def lua(self, locals_=None):
        return LuaGen(field_map=self.field_map, hoisted=self.hoisted, consts=self.consts, locals_=locals_)

    def cond(self):
        return CondGen(self.field_map)

    def new_flag(self, prefix="__cf"):
        self.flag_n += 1
        return f"{prefix}{self.flag_n}"

    def fkey(self, name):
        """Cribl field name -> record key."""
        name = name.strip()
        if len(name) >= 2 and name[0] == name[-1] and name[0] in "'\"":
            name = name[1:-1]
        return self.field_map.get(name, name)


AND = lambda a, b: b if a is None else (a if b is None else ("logical", "&&", a, b))  # noqa: E731


class Gate:
    """A function filter (+ route gate) as JS AST, folded with known constants."""

    def __init__(self, ast, ctx: Ctx):
        self.ast = fold(ast, ctx.consts) if ast is not None else None
        self.ctx = ctx
        t = truthy(self.ast) if self.ast is not None else True
        self.is_always = t is True
        self.is_never = t is False

    def lua(self):
        return self.ctx.lua().condition(self.ast)

    def native(self):
        return self.ctx.cond().translate(self.ast)


def parse_filter(expr):
    if expr is None:
        return None
    s = str(expr).strip()
    if s in ("", "true"):
        return None
    return parse_expression(s)


def eq_flag(flag):
    return {"op": "and", "rules": [{"field": "$" + flag, "op": "eq", "value": "1"}]}


def lua_gated(ctx: Ctx, gate: Gate, body, label, splits=False):
    if gate.is_never:
        return []
    if gate.is_always:
        return [LuaStep(body, None, label, splits)]
    try:
        return [LuaStep(body, gate.lua(), label, splits)]
    except (Untranslatable, JSSyntaxError) as ex:
        try:
            cond = gate.native()
        except NotNative:
            raise Untranslatable(f"filtro sem tradução: {ex}")
        flag = ctx.new_flag()
        return [NativeStep(cm_set(flag), cond, label + " [filtro]"),
                LuaStep(body, f'e["{flag}"] == "1"', label, splits)]


def native_gated(ctx: Ctx, gate: Gate, procs, label, extra=None):
    """procs: list of processor dicts that accept `condition`."""
    if gate.is_never:
        return []
    pre = []
    cond = ALWAYS
    if not gate.is_always:
        try:
            cond = gate.native()
        except NotNative:
            try:
                lua_cond = gate.lua()
            except (Untranslatable, JSSyntaxError) as ex:
                raise Untranslatable(f"filtro sem tradução: {ex}")
            flag = ctx.new_flag()
            pre.append(LuaStep([f'e["{flag}"] = "1"'], lua_cond, label + " [filtro]"))
            cond = eq_flag(flag)
    if extra is not None:
        merged = combine_and(cond, extra)
        if merged is None:
            flag = ctx.new_flag()
            pre.append(NativeStep(cm_set(flag), cond, label + " [filtro]"))
            merged = combine_and(eq_flag(flag), extra)
        cond = merged
    return pre + [NativeStep(p, cond, label) for p in procs]


def cm_set(flag, value="1"):
    return {"name": "content_modifier", "action": "upsert", "key": flag, "value": value}


# ----------------------------------------------------------------- helpers
def as_list(v):
    if v is None:
        return []
    if isinstance(v, list):
        return v
    return [v]


def regexes_of(conf, key="regex", list_key="regexList"):
    out = []
    if conf.get(key):
        out.append(parse_cribl_regex(conf[key]))
    for r in as_list(conf.get(list_key)):
        if isinstance(r, dict) and r.get(key):
            out.append(parse_cribl_regex(r[key]))
        elif isinstance(r, str):
            out.append(parse_cribl_regex(r))
    return out


def lua_list(items):
    return "{" + ", ".join(lua_str(i) for i in items) + "}"


def is_simple_key(name):
    return re.fullmatch(r"[A-Za-z0-9_@\-]+", name) is not None


def set_field_lua(ctx, name, value_code):
    key = ctx.fkey(name)
    if "." in key and not key.startswith("__"):
        return f"R.set_path(e, {lua_str(key)}, {value_code})"
    return f"e[{lua_str(key)}] = {value_code}"


def get_field_lua(ctx, name):
    key = ctx.fkey(name)
    if "." in key:
        return f"R.get_path(e, {lua_str(key)})"
    return f"e[{lua_str(key)}]"


# ----------------------------------------------------------------- converters
def conv_eval(conf, gate, ctx, label):
    gen = ctx.lua()
    body = []
    for item in as_list(conf.get("add")):
        if item.get("disabled"):
            continue
        name = item.get("name")
        value = item.get("value")
        if name is None:
            continue
        if value is None or str(value).strip() == "":
            code = "nil"
        else:
            code = gen.expression(str(value))
        body.append(set_field_lua(ctx, str(name), code))
    remove = [ctx.fkey(x) for x in as_list(conf.get("remove"))]
    keep = [ctx.fkey(x) for x in as_list(conf.get("keep"))]
    if remove:
        body.append(f"R.remove_fields(e, {lua_list(remove)}, {lua_list(keep)})")
    for n in gen.notes:
        ctx.report.add("warn", label, n)
    if not body:
        return []
    return lua_gated(ctx, gate, body, label)


def conv_drop(conf, gate, ctx, label):
    if gate.is_always:
        ctx.report.add("warn", label, "Drop sem filtro: descarta TODOS os eventos desta rota")
    return lua_gated(ctx, gate, ["return DROP"], label)


def conv_regex_extract(conf, gate, ctx, label):
    src = conf.get("source", "_raw") or "_raw"
    key = ctx.fkey(src)
    rx = regexes_of(conf)
    if not rx:
        return []
    procs = []
    for pat, flags in rx:
        names = named_groups(pat)
        if any(n.startswith(("_NAME_", "_VALUE_")) for n in names):
            raise Untranslatable("regex_extract com grupos dinâmicos _NAME_/_VALUE_ (pares chave/valor) "
                                 "precisa de Lua manual")
        if not names:
            ctx.report.add("warn", label, f"regex sem grupos nomeados não extrai nada: /{pat}/")
            continue
        if "g" in flags or int(conf.get("iterations", 1) or 1) > 1 and "g" in flags:
            ctx.report.add("warn", label, "flag /g (múltiplas ocorrências) não é suportada pelo extract do "
                                          "Fluent Bit: só a primeira ocorrência é extraída")
        if "." in key:
            raise Untranslatable(f"regex_extract em campo aninhado '{src}'")
        procs.append({"name": "content_modifier", "action": "extract", "key": key,
                      "pattern": to_onigmo(pat, flags)})
    if conf.get("fieldNameExpression"):
        ctx.report.add("todo", label, "fieldNameExpression (renomear grupos via JS) não foi aplicado",
                       str(conf.get("fieldNameExpression")))
    if not conf.get("overwrite", False):
        ctx.report.add("info", label, "Cribl 'overwrite: false' cria arrays quando o campo já existe; o "
                                      "Fluent Bit sobrescreve o valor")
    return native_gated(ctx, gate, procs, label)


def conv_regex_filter(conf, gate, ctx, label):
    fieldname = conf.get("field", "_raw") or "_raw"
    rx = regexes_of(conf)
    if not rx:
        return []
    key = ctx.fkey(fieldname)
    if fieldname == "_time":
        raise Untranslatable("regex_filter sobre _time")
    acc = "$" + key if "." not in key else "$" + "".join(
        (p if i == 0 else f"['{p}']") for i, p in enumerate(key.split(".")))
    combined = "|".join(f"(?:{to_onigmo(p, f)})" for p, f in rx) if len(rx) > 1 else to_onigmo(*rx[0])
    flag = ctx.new_flag()
    extra = {"op": "and", "rules": [{"field": acc, "op": "regex", "value": combined}]}
    steps = native_gated(ctx, gate, [cm_set(flag)], label, extra=extra)
    steps.append(FilterStep({"name": "grep", "exclude": f"{flag} ^1$"}, label))
    return steps


def conv_mask(conf, gate, ctx, label):
    fields = [str(f) for f in as_list(conf.get("fields"))] or ["_raw"]
    body = []
    for rule in as_list(conf.get("rules")):
        if rule.get("disabled"):
            continue
        pat, flags = parse_cribl_regex(rule.get("matchRegex"))
        if not pat:
            continue
        gen = ctx.lua(locals_={f"g{i}": f"g{i}" for i in range(10)})
        re_obj = gen.regex_obj(pat, flags)
        expr = rule.get("replaceExpr", "''")
        rep = gen.expression(str(expr))
        fn = f"function(g0, g1, g2, g3, g4, g5, g6, g7, g8, g9) return {rep} end"
        for f in fields:
            key = ctx.fkey(f)
            if "*" in key:
                body.append(f"for k, v in pairs(e) do if type(v) == \"string\" and R.glob(k, {lua_str(key)}) then "
                            f"e[k] = R.re_replace(v, {re_obj}, {fn}) end end")
            else:
                ref = get_field_lua(ctx, f)
                body.append(f"if type({ref}) == \"string\" then "
                            f"{set_field_lua(ctx, f, f'R.re_replace({ref}, {re_obj}, {fn})')} end")
    for fl in as_list(conf.get("flags")):
        if isinstance(fl, dict) and fl.get("name"):
            ctx.report.add("warn", label, "flags do Mask (campo adicionado quando há mascaramento) foram "
                                          "adicionados sempre que o filtro casa", str(fl))
            body.append(set_field_lua(ctx, fl["name"], ctx.lua().expression(str(fl.get("value", "true")))))
    if not body:
        return []
    return lua_gated(ctx, gate, body, label)


def conv_rename(conf, gate, ctx, label):
    pairs = [(str(p.get("currentName")), str(p.get("newName"))) for p in as_list(conf.get("rename"))
             if p.get("currentName") and p.get("newName")]
    expr = conf.get("renameExpr")
    base = as_list(conf.get("baseFields"))
    if base:
        raise Untranslatable("rename com baseFields (renomear dentro de objetos) não suportado")
    if not expr and pairs and all(is_simple_key(ctx.fkey(a)) and is_simple_key(ctx.fkey(b)) for a, b in pairs):
        procs = [{"name": "content_modifier", "action": "rename", "key": ctx.fkey(a), "value": ctx.fkey(b)}
                 for a, b in pairs]
        try:
            return native_gated(ctx, gate, procs, label)
        except Untranslatable:
            pass
    body = []
    for a, b in pairs:
        body.append(f"do local v = {get_field_lua(ctx, a)}; if v ~= nil then "
                    f"{set_field_lua(ctx, a, 'nil')}; {set_field_lua(ctx, b, 'v')} end end")
    if expr:
        gen = ctx.lua(locals_={"name": "name", "value": "value"})
        code = gen.expression(str(expr))
        body.append("do local ren = {} for name, value in pairs(e) do if type(name) == \"string\" and "
                    "name:sub(1, 2) ~= \"__\" then local nn = " + code + " if nn ~= nil and nn ~= name then "
                    "ren[#ren + 1] = {name, R.str(nn)} end end end for _, p in ipairs(ren) do "
                    "e[p[2]] = e[p[1]]; e[p[1]] = nil end end")
    if not body:
        return []
    return lua_gated(ctx, gate, body, label)


def _fields_obj_lua(ctx, fields, src_code):
    keys = [ctx.fkey(f) for f in fields]
    if not keys or keys == ["*"]:
        return f"R.pick_fields({src_code}, {{\"*\", \"!__*\", \"!_time\"}})"
    if any("*" in k or k.startswith("!") for k in keys):
        return f"R.pick_fields({src_code}, {lua_list(keys + ['!__*'])})"
    return "{" + ", ".join(f"[{lua_str(k)}] = {src_code}[{lua_str(k)}]" for k in keys) + "}"


def conv_serialize(conf, gate, ctx, label):
    typ = conf.get("type", "json")
    fields = [str(f) for f in as_list(conf.get("fields"))]
    dst = conf.get("dstField") or "_raw"
    src = conf.get("srcField")
    src_code = get_field_lua(ctx, src) if src else "e"
    body = [f"local src = {src_code}", "if type(src) ~= \"table\" then return end"]
    if typ == "json":
        body.append(f"local obj = {_fields_obj_lua(ctx, fields, 'src')}")
        body.append(set_field_lua(ctx, dst, "R.json_encode(obj)"))
    elif typ == "kvp":
        keys = [ctx.fkey(f) for f in fields]
        if not keys or any("*" in k for k in keys):
            body.append(f"local obj = {_fields_obj_lua(ctx, fields, 'src')}")
            body.append("local ks = R.keys(obj)")
        else:
            body.append(f"local obj, ks = src, {lua_list(keys)}")
        body.append("local parts = {} for _, k in ipairs(ks) do if obj[k] ~= nil then "
                    "parts[#parts + 1] = k .. \"=\" .. R.kvp_value(obj[k]) end end")
        body.append(set_field_lua(ctx, dst, "table.concat(parts, \" \")"))
    elif typ in ("csv", "delim"):
        if not fields or any("*" in f for f in fields):
            raise Untranslatable("serialize CSV/delim exige lista explícita de campos")
        delim = conf.get("delimChar", ",") if typ == "delim" else ","
        keys = [ctx.fkey(f) for f in fields]
        body.append(f"local parts = {{}} for i, k in ipairs({lua_list(keys)}) do "
                    f"parts[i] = R.csv_quote(src[k], {lua_str(delim)}) end")
        body.append(set_field_lua(ctx, dst, f"table.concat(parts, {lua_str(delim)})"))
    else:
        raise Untranslatable(f"serialize tipo '{typ}' não suportado")
    return lua_gated(ctx, gate, body, label)


CLF_REGEX = (r'^(?<clientip>\S+) (?<ident>\S+) (?<user>\S+) \[(?<timestamp>[^\]]+)\] '
             r'"(?<method>\S+)\s?(?<uri>\S*)\s?(?<protocol>[^"]*)" (?<status>\d{3}|-) (?<bytes>\d+|-)'
             r'(?: "(?<referer>[^"]*)" "(?<useragent>[^"]*)")?')


def _keep_remove_lua(ctx, conf, var):
    keep = [ctx.fkey(x) for x in as_list(conf.get("keep"))]
    remove = [ctx.fkey(x) for x in as_list(conf.get("remove"))]
    out = []
    if keep and keep != ["*"]:
        out.append(f"{var} = R.pick_fields({var}, {lua_list(keep)})")
    if remove:
        out.append(f"R.remove_fields({var}, {lua_list(remove)}, {lua_list(keep) if keep else 'nil'})")
    return out


def conv_serde(conf, gate, ctx, label):
    mode = conf.get("mode", "extract")
    typ = conf.get("type", "json")
    src = conf.get("srcField") or "_raw"
    dst = conf.get("dstField")
    if mode != "extract":
        if mode == "reserialize" and typ in ("json", "kvp"):
            body = [f"local s = {get_field_lua(ctx, src)}"]
            if typ == "json":
                body += ["local obj = R.try_json(s)", "if type(obj) ~= \"table\" then return end"]
            else:
                body += ["if s == nil then return end", "local obj = R.parse_kvp(s)"]
            body += _keep_remove_lua(ctx, conf, "obj")
            if typ == "json":
                body.append(set_field_lua(ctx, dst or src, "R.json_encode(obj)"))
            else:
                body.append("local parts = {} for _, k in ipairs(R.keys(obj)) do parts[#parts + 1] = k .. \"=\" .. "
                            "R.kvp_value(obj[k]) end")
                body.append(set_field_lua(ctx, dst or src, "table.concat(parts, \" \")"))
            return lua_gated(ctx, gate, body, label)
        raise Untranslatable(f"Parser modo '{mode}' tipo '{typ}' não suportado")

    has_filters = bool(as_list(conf.get("keep")) or as_list(conf.get("remove")))
    key = ctx.fkey(src)

    # regex-like types -> native extract
    if typ in ("regex", "grok", "clf"):
        if typ == "regex":
            pat, flags = parse_cribl_regex(conf.get("regex") or (as_list(conf.get("regexList")) or [{}])[0].get("regex"))
            pattern = to_onigmo(pat, flags)
        elif typ == "grok":
            pattern = grok_to_regex(str(conf.get("pattern") or ""))
        else:
            pattern = CLF_REGEX
        if dst or has_filters or "." in key:
            raise Untranslatable(f"Parser {typ} com dstField/keep/remove ou campo aninhado")
        return native_gated(ctx, gate, [{"name": "content_modifier", "action": "extract", "key": key,
                                         "pattern": pattern}], label)

    if typ == "json" and gate.is_always and not dst and not has_filters and "." not in key:
        ctx.parsers.setdefault("cribl_json", {"name": "cribl_json", "format": "json"})
        return [FilterStep({"name": "parser", "key_name": key, "parser": "cribl_json",
                            "reserve_data": True, "preserve_key": True}, label)]

    body = [f"local s = {get_field_lua(ctx, src)}", "if s == nil then return end"]
    if typ == "json":
        body += ["local obj = R.try_json(s)", "if type(obj) ~= \"table\" then return end"]
    elif typ == "kvp":
        body += ["local obj = R.parse_kvp(s)"]
    elif typ in ("csv", "delim"):
        fields = [str(f) for f in as_list(conf.get("fields"))]
        if not fields:
            raise Untranslatable("Parser CSV/delim sem lista de campos")
        delim = conf.get("delimChar", ",") if typ == "delim" else ","
        quote = conf.get("quoteChar", '"') or '"'
        null_val = conf.get("nullValue")
        body += [f"local vals = R.split_delim(s, {lua_str(delim)}, {lua_str(quote)})",
                 f"local obj = {{}} for i, k in ipairs({lua_list(fields)}) do local v = vals[i]"
                 + (f" if v == {lua_str(str(null_val))} then v = nil end" if null_val is not None else "")
                 + " obj[k] = v end"]
    else:
        raise Untranslatable(f"Parser tipo '{typ}' não suportado")
    body += _keep_remove_lua(ctx, conf, "obj")
    if dst:
        body.append(set_field_lua(ctx, dst, "obj"))
    else:
        body.append("for k, v in pairs(obj) do e[k] = v end")
    return lua_gated(ctx, gate, body, label)


def conv_lookup(conf, gate, ctx, label):
    file = conf.get("file")
    if not file:
        raise Untranslatable("lookup sem arquivo")
    mode = conf.get("matchMode", "exact")
    if mode not in ("exact", "cidr"):
        raise Untranslatable(f"lookup matchMode '{mode}' não suportado")
    base = os.path.basename(str(file))
    path = os.path.join(ctx.options.get("lookup_dir") or "/fluent-bit/etc/cribl/lookups", base)
    ctx.lookups_used.add(str(file))
    ins = []
    for f in as_list(conf.get("inFields")):
        ev = f.get("eventField")
        lk = f.get("lookupField") or ev
        ins.append("{" + lua_str(ctx.fkey(ev)) + ", " + lua_str(lk) + "}")
    if not ins:
        raise Untranslatable("lookup sem inFields")
    body = [f"local row = R.lookup({lua_str(path)}, {{{', '.join(ins)}}}, e, "
            f"{'true' if conf.get('ignoreCase') else 'false'}, {lua_str(mode)})"]
    outs = as_list(conf.get("outFields"))
    if outs:
        lines = []
        defaults = []
        for o in outs:
            lk = o.get("lookupField")
            ev = o.get("eventField") or lk
            lines.append(set_field_lua(ctx, ev, f"row[{lua_str(lk)}]"))
            if o.get("defaultValue") is not None:
                defaults.append(set_field_lua(ctx, ev, lua_str(str(o.get("defaultValue")))))
        body.append("if row then " + "; ".join(lines) + (" else " + "; ".join(defaults) if defaults else "")
                    + " end")
    else:
        body.append("if row then for k, v in pairs(row) do e[k] = v end end")
    ctx.report.add("info", label, f"lookup '{base}' é lido em runtime de {path}; copie o CSV para lá")
    return lua_gated(ctx, gate, body, label)


def conv_code(conf, gate, ctx, label):
    code = conf.get("code") or ""
    gen = ctx.lua()
    lua = gen.program(str(code), indent="    ")
    body = ["local ok_, err_ = pcall(function()", *lua.split("\n"), "end)",
            "if not ok_ then R.err(" + lua_str(label) + ", err_) end"]
    for n in gen.notes:
        ctx.report.add("warn", label, n)
    ctx.report.add("info", label, "Código JS traduzido para Lua automaticamente: revise o resultado")
    return lua_gated(ctx, gate, body, label)


def conv_sampling(conf, gate, ctx, label):
    gen = ctx.lua()
    lines = []
    first = True
    for r in as_list(conf.get("rules")):
        rate = int(r.get("rate", 1) or 1)
        f = fold(parse_filter(r.get("filter")), ctx.consts) if r.get("filter") not in (None, "", "true") else None
        c = gen.condition(f) if f is not None else "true"
        lines.append(f"{'if' if first else 'elseif'} {c} then if math.random({rate}) ~= 1 then return DROP end")
        first = False
    if not lines:
        return []
    lines.append("end")
    return lua_gated(ctx, gate, lines, label)


def conv_flatten(conf, gate, ctx, label):
    fields = [ctx.fkey(f) for f in as_list(conf.get("fields"))]
    prefix = conf.get("prefix") or ""
    depth = int(conf.get("depth", 5) or 5)
    delim = conf.get("delimiter", "_") or "_"
    sel = f"R.matches_any(k, {lua_list(fields)})" if fields else "true"
    body = [f"local add, del = {{}}, {{}}",
            f"for k, v in pairs(e) do if type(v) == \"table\" and not R.is_array(v) and {sel} then "
            f"R.flatten(v, {lua_str(prefix)} .. k, {lua_str(delim)}, {depth}, add); del[#del + 1] = k end end",
            "for _, k in ipairs(del) do e[k] = nil end",
            "for k, v in pairs(add) do e[k] = v end"]
    return lua_gated(ctx, gate, body, label)


def conv_numerify(conf, gate, ctx, label):
    ignore = [ctx.fkey(f) for f in as_list(conf.get("ignoreFields"))] + ["_time", ctx.raw_field]
    body = [f"for k, v in pairs(e) do if type(k) == \"string\" and not R.matches_any(k, {lua_list(ignore)}) "
            f"then e[k] = R.numerify(v) end end"]
    return lua_gated(ctx, gate, body, label)


def conv_unroll(conf, gate, ctx, label):
    src = conf.get("srcExpr") or conf.get("path")
    dst = conf.get("dstField") or conf.get("name") or "_raw"
    if not src:
        raise Untranslatable("unroll sem srcExpr")
    gen = ctx.lua()
    arr = gen.expression(str(src)) if conf.get("srcExpr") else get_field_lua(ctx, str(src))
    body = [f"local arr = {arr}",
            "if type(arr) ~= \"table\" or #arr == 0 then return end",
            "local out = {}",
            f"for i, item in ipairs(arr) do local c = R.clone(e); {set_field_lua(ctx, dst, 'item').replace('e[', 'c[').replace('R.set_path(e,', 'R.set_path(c,')}; out[i] = c end",
            "return { __split = out }"]
    return lua_gated(ctx, gate, body, label, splits=True)


def conv_auto_timestamp(conf, gate, ctx, label):
    src = conf.get("srcField") or "_raw"
    dst = conf.get("dstField") or "_time"
    ctx.report.add("warn", label, "Auto Timestamp aproximado: reconhece ISO-8601, syslog (MMM dd HH:MM:SS) e epoch; "
                                  "timezones nomeados e formatos customizados não")
    body = [f"local t = R.auto_ts({get_field_lua(ctx, src)})",
            f"if t then {set_field_lua(ctx, dst, 't')} end"]
    return lua_gated(ctx, gate, body, label)


def conv_comment(conf, gate, ctx, label):
    return []


CONVERTERS = {
    "eval": conv_eval,
    "drop": conv_drop,
    "regex_extract": conv_regex_extract,
    "regex_filter": conv_regex_filter,
    "mask": conv_mask,
    "rename": conv_rename,
    "serialize": conv_serialize,
    "serde": conv_serde,
    "parser": conv_serde,
    "lookup": conv_lookup,
    "code": conv_code,
    "sampling": conv_sampling,
    "flatten": conv_flatten,
    "numerify": conv_numerify,
    "unroll": conv_unroll,
    "json_unroll": conv_unroll,
    "auto_timestamp": conv_auto_timestamp,
    "comment": conv_comment,
}

KNOWN_UNSUPPORTED = {
    "aggregation": "agregações (use o processor 'sql' ou log_to_metrics do Fluent Bit)",
    "suppress": "supressão/deduplicação (precisa de estado; considere 'throttle' ou Lua com tabela de cache)",
    "dynamic_sampling": "amostragem dinâmica (considere o processor 'sampling' do Fluent Bit para traces ou Lua)",
    "geoip": "GeoIP (o Fluent Bit tem o filtro 'geoip2' com base MaxMind)",
    "dns_lookup": "DNS lookup (sem equivalente nativo)",
    "redis": "Redis (sem equivalente nativo)",
    "publish_metrics": "publicação de métricas (use log_to_metrics)",
    "rollup_metrics": "rollup de métricas",
    "prometheus_publisher": "prometheus publisher (use log_to_metrics + prometheus_exporter)",
    "event_breaker": "event breaker (use multiline parser no input)",
    "xml_unroll": "XML unroll",
    "cef": "serialização CEF",
    "tee": "tee para comando externo",
    "trim_timestamp": "trim timestamp",
    "handlebars": "templates handlebars",
    "drop_dimensions": "drop dimensions (métricas)",
    "otlp_logs": "OTLP logs",
    "otlp_traces": "OTLP traces",
    "otlp_metrics": "OTLP metrics",
    "snmp_trap_serialize": "SNMP trap",
    "grok": None,  # handled below
}


def conv_grok(conf, gate, ctx, label):
    src = conf.get("source", "_raw") or "_raw"
    pats = [conf.get("pattern")] + [p.get("pattern") for p in as_list(conf.get("patternList"))]
    procs = []
    for p in pats:
        if p:
            procs.append({"name": "content_modifier", "action": "extract", "key": ctx.fkey(src),
                          "pattern": grok_to_regex(str(p))})
    return native_gated(ctx, gate, procs, label)


CONVERTERS["grok"] = conv_grok


# ----------------------------------------------------------------- pipelines
class PipelineConverter:
    def __init__(self, pipelines, ctx: Ctx):
        self.pipelines = pipelines  # id -> conf dict
        self.ctx = ctx

    def convert(self, pipeline_id, outer_gate=None, stack=()):
        ctx = self.ctx
        if pipeline_id in ("passthru", "main", None) and pipeline_id not in self.pipelines:
            if pipeline_id == "main":
                ctx.report.add("warn", "pipeline main", "pipeline 'main' não encontrado no export")
            return []
        if pipeline_id in stack:
            ctx.report.add("todo", f"pipeline {pipeline_id}", "chain recursivo detectado")
            return []
        conf = self.pipelines.get(pipeline_id)
        if conf is None:
            ctx.report.add("todo", f"pipeline {pipeline_id}", "pipeline referenciado mas não encontrado no export")
            return []
        groups = conf.get("groups") or {}
        steps = []
        stop_flag = None
        for idx, fn in enumerate(as_list(conf.get("functions"))):
            fid = fn.get("id", "?")
            label = f"{pipeline_id} #{idx + 1} {fid}"
            if fn.get("description"):
                label += f" ({str(fn['description'])[:60]})"
            ctx.where = label
            if fn.get("disabled"):
                continue
            gid = fn.get("groupId")
            if gid and isinstance(groups.get(gid), dict) and groups[gid].get("disabled"):
                continue
            fconf = fn.get("conf") or {}
            try:
                fast = parse_filter(fn.get("filter"))
            except JSSyntaxError as ex:
                steps.append(self.todo(label, f"filtro JS inválido/não suportado: {ex}", fn.get("filter")))
                continue
            gate_ast = outer_gate
            if stop_flag:
                gate_ast = AND(gate_ast, ("binary", "!=", ("ident", stop_flag), ("str", "1")))
            gate_ast = AND(gate_ast, fast)
            gate = Gate(gate_ast, ctx)
            if gate.is_never:
                continue
            if fid == "chain":
                target = fconf.get("processor")
                steps += self.convert(target, gate_ast, stack + (pipeline_id,))
                continue
            if fn.get("final"):
                if gate.is_always and (outer_gate is None):
                    rest = len(as_list(conf.get("functions"))) - idx - 1
                    if rest:
                        ctx.report.add("info", label, f"função 'final' sem filtro: {rest} função(ões) seguintes "
                                                      "foram ignoradas, como no Cribl")
                else:
                    stop_flag = ctx.new_flag("__cfstop")
                    try:
                        steps += lua_gated(ctx, gate, [f'e["{stop_flag}"] = "1"'], label + " [final]")
                    except Untranslatable as ex:
                        steps.append(self.todo(label, f"'final' com filtro não traduzível: {ex}", fn.get("filter")))
            conv = CONVERTERS.get(fid)
            if conv is None:
                why = KNOWN_UNSUPPORTED.get(fid)
                msg = f"função '{fid}' não tem tradução automática" + (f": {why}" if why else "")
                steps.append(self.todo(label, msg, fconf))
            else:
                try:
                    steps += conv(fconf, gate, ctx, label)
                except (Untranslatable, JSSyntaxError) as ex:
                    snippet = fconf.get("code") if fid == "code" else fconf
                    steps.append(self.todo(label, str(ex), snippet))
                except Exception as ex:  # defensive: never crash on odd configs
                    steps.append(self.todo(label, f"erro inesperado na conversão: {type(ex).__name__}: {ex}", fconf))
            if fn.get("final") and gate.is_always and outer_gate is None:
                break
        return steps

    def todo(self, label, message, snippet=None):
        import yaml
        if isinstance(snippet, (dict, list)):
            snippet = yaml.safe_dump(snippet, sort_keys=False, allow_unicode=True).strip()
        snippet = "" if snippet is None else str(snippet)
        self.ctx.report.add("todo", label, message, snippet)
        body = [f"-- TODO(cribl2fb): {message}"]
        body += ["-- Original:"] + ["--   " + ln for ln in snippet.splitlines()[:80]]
        return LuaStep(body, None, label + " [TODO]")
