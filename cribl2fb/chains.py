"""Cribl sources, routes and destinations -> Fluent Bit inputs, processor chains and outputs."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .condgen import ALWAYS, NotNative
from .convert import (AND, Ctx, FilterStep, Gate, LuaStep, NativeStep, PipelineConverter, as_list, cm_set,
                      lua_gated, native_gated, parse_filter)
from .fold import fold, truthy
from .jsparse import JSSyntaxError
from .luagen import lua_str
from .regex import Untranslatable


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", str(name)).strip("_") or "x"


@dataclass
class Chain:
    name: str
    input: dict
    tag: str
    input_id: str
    steps: list = field(default_factory=list)
    hoisted: list = field(default_factory=list)
    outputs: set = field(default_factory=set)        # output ids reached with the input tag
    route_outputs: dict = field(default_factory=dict)  # route tag suffix -> output id
    needs_rewrite: bool = False


SYSLOG_5424 = (r"^<(?<pri>\d{1,3})>1 (?<timestamp>\S+) (?<host>\S+) (?<appname>\S+) (?<procid>\S+) "
               r"(?<msgid>\S+) (?<structuredData>-|(?:\[(?:[^\]\\]|\\.)*\])+)(?: (?<message>.*))?$")
SYSLOG_3164 = (r"^<(?<pri>\d{1,3})>(?<timestamp>[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2}T\S+) "
               r"(?:(?<host>[^\s:\[]+) )?(?<appname>[^\s\[:]+)(?:\[(?<procid>[^\]]+)\])?: ?(?<message>.*)$")

SYSLOG_POST = [
    'local pri = tonumber(e["pri"])',
    'if pri then',
    '  local fac = {"kern","user","mail","daemon","auth","syslog","lpr","news","uucp","cron","authpriv","ftp",'
    '"ntp","security","console","solaris-cron","local0","local1","local2","local3","local4","local5","local6","local7"}',
    '  local sev = {"emerg","alert","crit","error","warn","notice","info","debug"}',
    '  e["facility"] = math.floor(pri / 8); e["severity"] = pri % 8',
    '  e["facilityName"] = fac[e["facility"] + 1]; e["severityName"] = sev[e["severity"] + 1]',
    'end',
    'e["pri"] = nil',
    'for _, k in ipairs({"procid", "msgid", "structuredData"}) do if e[k] == "-" then e[k] = nil end end',
    'if e["message"] == nil then e["message"] = e[RAW] end',
    'local t = R.auto_ts(e["timestamp"]); if t then e["_time"] = t end',
    'e["timestamp"] = nil',
]


def map_input(iid, conf, ctx: Ctx):
    """Returns list of (fluent-bit input dict, cribl __inputId, name suffix, pre_steps)."""
    typ = conf.get("type")
    host = conf.get("host", "0.0.0.0") or "0.0.0.0"
    rep = ctx.report
    where = f"input {iid}"
    out = []

    def common(d):
        if conf.get("maxActiveCxn") or conf.get("tls", {}).get("disabled") is False:
            rep.add("warn", where, "TLS / limites de conexão do Cribl não foram migrados; configure 'tls' no input")
        return d

    if typ == "syslog":
        steps = [
            NativeStep({"name": "content_modifier", "action": "extract", "key": ctx.raw_field, "pattern": SYSLOG_5424},
                       {"op": "and", "rules": [{"field": "$" + ctx.raw_field, "op": "regex", "value": r"^<\d{1,3}>1 "}]},
                       "syslog: RFC5424"),
            NativeStep({"name": "content_modifier", "action": "extract", "key": ctx.raw_field, "pattern": SYSLOG_3164},
                       {"op": "and", "rules": [{"field": "$" + ctx.raw_field, "op": "not_regex",
                                                "value": r"^<\d{1,3}>1 "}]},
                       "syslog: RFC3164"),
            LuaStep([ln.replace("RAW", lua_str(ctx.raw_field)) for ln in SYSLOG_POST], None, "syslog: campos Cribl"),
        ]
        for proto in ("udp", "tcp"):
            port = conf.get(f"{proto}Port")
            if port:
                d = {"name": proto, "listen": host, "port": int(port), "format": "none",
                     "source_address_key": "__srcIpPort"}
                if proto == "tcp":
                    if conf.get("enableOctetCounting"):
                        rep.add("todo", where, "syslog TCP com octet-counting: o input tcp do Fluent Bit só separa por "
                                               "linha; use o input 'syslog' (mode tcp) se os emissores usam framing")
                out.append((common(d), f"syslog:{iid}:{proto}", proto, list(steps)))
        if conf.get("keepFieldsList") or conf.get("octetCounting"):
            rep.add("info", where, "opções avançadas do parser syslog do Cribl não foram migradas")
        return out
    if typ in ("tcp", "raw_tcp"):
        d = {"name": "tcp", "listen": host, "port": int(conf.get("port", 10060)), "format": "none",
             "source_address_key": "__srcIpPort"}
        if conf.get("breakerRulesets"):
            rep.add("warn", where, "event breakers do Cribl não migrados: o input tcp separa eventos por linha "
                                   "(use multiline parser se necessário)")
        return [(common(d), f"tcp:{iid}", "", [])]
    if typ in ("raw_udp", "udp"):
        d = {"name": "udp", "listen": host, "port": int(conf.get("port", 10060)), "format": "none",
             "source_address_key": "__srcIpPort"}
        if conf.get("singleMsgUdpPackets") is False:
            rep.add("info", where, "Cribl separava vários eventos por pacote UDP; o Fluent Bit usa separador '\\n'")
        return [(common(d), f"raw_udp:{iid}", "", [])]
    if typ == "tcp_json":
        d = {"name": "tcp", "listen": host, "port": int(conf.get("port", 10070)), "format": "json"}
        return [(common(d), f"tcp_json:{iid}", "", [])]
    if typ in ("http", "http_raw"):
        d = {"name": "http", "listen": host, "port": int(conf.get("port", 10080))}
        rep.add("warn", where, "input HTTP: formato do payload e autenticação devem ser revisados")
        return [(d, f"{typ}:{iid}", "", [])]
    if typ == "splunk_hec":
        d = {"name": "splunk", "listen": host, "port": int(conf.get("port", 8088))}
        rep.add("warn", where, "tokens HEC não migrados: configure 'splunk_token' no input")
        return [(d, f"splunk_hec:{iid}", "", [])]
    if typ == "elastic":
        d = {"name": "elasticsearch", "listen": host, "port": int(conf.get("port", 9200))}
        return [(d, f"elastic:{iid}", "", [])]
    if typ == "kafka":
        d = {"name": "kafka", "brokers": ",".join(as_list(conf.get("brokers"))), "topics": ",".join(as_list(conf.get("topics"))),
             "group_id": conf.get("groupId", "fluent-bit")}
        rep.add("warn", where, "input Kafka: autenticação SASL/TLS não migrada")
        return [(d, f"kafka:{iid}", "", [])]
    if typ in ("file", "filemonitor"):
        paths = conf.get("path") or conf.get("paths") or "/var/log/*.log"
        d = {"name": "tail", "path": ",".join(as_list(paths)) if isinstance(paths, list) else paths}
        return [(d, f"file:{iid}", "", [])]
    if typ == "open_telemetry":
        d = {"name": "opentelemetry", "listen": host, "port": int(conf.get("port", 4317))}
        return [(d, f"open_telemetry:{iid}", "", [])]
    if typ in ("cribl", "cribl_http", "cribl_tcp", "datagen", "appscope", "cribl_lake_http"):
        rep.add("info", where, f"source interno do Cribl '{typ}' ignorado")
        return []
    rep.add("todo", where, f"source tipo '{typ}' sem mapeamento automático para input do Fluent Bit")
    return []


def _url_parts(url, default_port):
    u = urlparse(url if "://" in str(url) else "http://" + str(url))
    tls = u.scheme in ("https", "tls")
    return u.hostname or "127.0.0.1", u.port or default_port, tls, u.path or "/"


def map_output(oid, conf, ctx: Ctx):
    typ = conf.get("type")
    where = f"output {oid}"
    rep = ctx.report
    name = "cribl_" + safe(oid)
    if typ == "devnull":
        return {"name": "null", "alias": name}
    if typ in ("splunk_hec",):
        url = conf.get("url") or (as_list(conf.get("urls")) or [{}])[0].get("url") or "https://splunk:8088"
        h, p, tls, _ = _url_parts(url, 8088)
        rep.add("todo", where, "defina o token HEC (splunk_token) — use variável de ambiente ${SPLUNK_HEC_TOKEN}")
        return {"name": "splunk", "alias": name, "host": h, "port": p, "tls": "on" if tls else "off",
                "splunk_token": "${SPLUNK_HEC_TOKEN}", "event_key": "$" + ctx.raw_field}
    if typ in ("splunk", "splunk_lb"):
        hosts = as_list(conf.get("hosts")) or [{"host": conf.get("host", "splunk"), "port": conf.get("port", 9997)}]
        rep.add("todo", where, "Splunk S2S (porta 9997) não existe no Fluent Bit: mapeado para HEC; ajuste host/porta/token")
        return {"name": "splunk", "alias": name, "host": hosts[0].get("host", "splunk"), "port": 8088,
                "tls": "on", "splunk_token": "${SPLUNK_HEC_TOKEN}", "event_key": "$" + ctx.raw_field}
    if typ == "elastic":
        url = conf.get("url") or (as_list(conf.get("urls")) or [{}])[0].get("url") or "http://elastic:9200"
        h, p, tls, _ = _url_parts(url, 9200)
        d = {"name": "es", "alias": name, "host": h, "port": p, "tls": "on" if tls else "off",
             "index": str(conf.get("index", "fluent-bit")).strip("'`\""), "suppress_type_name": "on"}
        if conf.get("auth"):
            rep.add("todo", where, "credenciais do Elasticsearch: configure http_user/http_passwd via variáveis de ambiente")
        return d
    if typ in ("s3", "minio"):
        d = {"name": "s3", "alias": name, "bucket": str(conf.get("bucket", "bucket")).strip("'`\""),
             "region": conf.get("region", "us-east-1"), "total_file_size": "50M"}
        if conf.get("endpoint"):
            d["endpoint"] = conf["endpoint"]
        if conf.get("destPath"):
            d["s3_key_format"] = "/" + str(conf["destPath"]).strip("'`\"/") + "/%Y/%m/%d/%H/$UUID.gz"
            d["compression"] = "gzip"
        return d
    if typ == "kafka":
        return {"name": "kafka", "alias": name, "brokers": ",".join(as_list(conf.get("brokers"))) or "kafka:9092",
                "topics": conf.get("topic", "logs"), "format": "json"}
    if typ == "syslog":
        proto = conf.get("protocol", "udp")
        return {"name": "syslog", "alias": name, "host": conf.get("host", "127.0.0.1"), "port": int(conf.get("port", 514)),
                "mode": proto, "syslog_format": "rfc5424" if conf.get("messageFormat") == "rfc5424" else "rfc3164",
                "syslog_message_key": ctx.raw_field, "syslog_hostname_key": "host",
                "syslog_appname_key": "appname", "syslog_severity_key": "severity",
                "syslog_facility_key": "facility"}
    if typ in ("webhook", "http"):
        h, p, tls, path = _url_parts(conf.get("url", "http://127.0.0.1"), 80)
        fmt = {"json_array": "json", "ndjson": "json_lines", "custom": "json_lines"}.get(conf.get("format"), "json_lines")
        return {"name": "http", "alias": name, "host": h, "port": p, "uri": path, "tls": "on" if tls else "off",
                "format": fmt}
    if typ == "loki":
        h, p, tls, _ = _url_parts(conf.get("url", "http://loki:3100"), 3100)
        return {"name": "loki", "alias": name, "host": h, "port": p, "tls": "on" if tls else "off",
                "labels": "job=fluent-bit"}
    if typ == "tcpjson":
        return {"name": "tcp", "alias": name, "host": conf.get("host", "127.0.0.1"), "port": int(conf.get("port", 10070)),
                "format": "json_lines"}
    if typ == "datadog":
        rep.add("todo", where, "defina apikey do Datadog")
        return {"name": "datadog", "alias": name, "apikey": "${DD_API_KEY}", "tls": "on"}
    if typ == "open_telemetry":
        h, p, tls, _ = _url_parts(conf.get("endpoint", "http://otel:4318"), 4318)
        return {"name": "opentelemetry", "alias": name, "host": h, "port": p, "tls": "on" if tls else "off"}
    rep.add("todo", where, f"destination tipo '{typ}' sem mapeamento: gerado como stdout")
    return {"name": "stdout", "alias": name, "format": "json_lines"}


# ----------------------------------------------------------------- routes
class RouteBuilder:
    def __init__(self, model, ctx: Ctx):
        self.model = model
        self.ctx = ctx
        self.pc = PipelineConverter(model.pipelines, ctx)
        self.pack_n = 0

    def _fold_route(self, r):
        try:
            ast = parse_filter(r.get("filter", "true"))
        except JSSyntaxError as ex:
            self.ctx.report.add("todo", f"route {r.get('name') or r.get('id')}", f"filtro de rota inválido: {ex}",
                                r.get("filter"))
            return ("bool", False)
        return fold(ast, self.ctx.consts) if ast is not None else ("bool", True)

    def select(self, routes):
        """Returns list of (route, folded_ast) that can match this input, in order."""
        out = []
        for r in routes:
            if r.get("disabled"):
                continue
            ast = self._fold_route(r)
            t = truthy(ast)
            if t is False:
                continue
            out.append((r, ast))
            if t is True and r.get("final", True):
                break
        return out

    def expand_pipeline(self, pipeline, outer_gate, where):
        """pipeline id (may be pack:NAME) -> steps."""
        if pipeline and str(pipeline).startswith("pack:"):
            pack = self.model.packs.get(str(pipeline)[5:])
            if pack is None:
                self.ctx.report.add("todo", where, f"pack '{pipeline[5:]}' não encontrado no export")
                return []
            sub = RouteBuilder(pack, self.ctx)
            sub.pack_n = self.pack_n
            self.pack_n += 1
            flag = self.ctx.new_flag("__cfpk")
            steps, _, _ = sub.build_routes(pack.routes, outer_gate, flag, f"pack {pipeline[5:]}")
            return steps
        return self.pc.convert(pipeline, outer_gate)

    def build_routes(self, routes, outer_gate, flag, where):
        """Returns (steps, [(route, gate_ast)], has_catch_all)."""
        ctx = self.ctx
        selected = self.select(routes)
        if not selected:
            ctx.report.add("warn", where, "nenhuma rota casa com este input: eventos seriam descartados pelo Cribl")
            return [LuaStep(["return DROP"], None, f"{where}: sem rota")], [], False
        steps = []
        if len(selected) == 1 and truthy(selected[0][1]) is True:
            r = selected[0][0]
            steps += self.expand_pipeline(r.get("pipeline"), outer_gate, where)
            return steps, [(r, None)], True
        # dynamic routing: pick the first matching route (Cribl final semantics)
        nonfinal = [r for r, _ in selected[:-1] if r.get("final") is False]
        if nonfinal:
            ctx.report.add("todo", where, "rotas não-final (clone do evento para várias rotas) não têm equivalente "
                                          "direto: só a primeira rota que casa recebe o evento. Rotas: " +
                           ", ".join(str(r.get("name") or r.get("id")) for r in nonfinal) +
                           ". Use rewrite_tag com keep=true para duplicar")
        steps += self.route_select(selected, outer_gate, flag, where)
        has_catch_all = truthy(selected[-1][1]) is True
        if not has_catch_all:
            steps.append(LuaStep(["return DROP"], f'e["{flag}"] == nil', f"{where}: evento sem rota"))
        gates = []
        for r, _ in selected:
            rid = safe(r.get("id") or r.get("name"))
            gate = AND(outer_gate, ("binary", "==", ("ident", flag), ("str", rid)))
            steps += self.expand_pipeline(r.get("pipeline"), gate, f"route {r.get('name') or rid}")
            gates.append((r, rid))
        return steps, gates, has_catch_all

    def route_select(self, selected, outer_gate, flag, where):
        ctx = self.ctx
        label = f"{where}: seleção de rota"
        try:
            gen = ctx.lua()
            lines = []
            for i, (r, ast) in enumerate(selected):
                rid = safe(r.get("id") or r.get("name"))
                if truthy(ast) is True:
                    lines.append(("else" if i else "do"))
                else:
                    lines.append(f"{'if' if i == 0 else 'elseif'} {gen.condition(ast)} then")
                lines.append(f'  e["{flag}"] = "{rid}"')
            lines.append("end")
            return lua_gated(ctx, Gate(outer_gate, ctx), lines, label)
        except (Untranslatable, JSSyntaxError):
            pass
        steps = []
        for r, ast in reversed(selected):
            rid = safe(r.get("id") or r.get("name"))
            extra = None if truthy(ast) is True else ctx.cond().translate(ast)
            steps += native_gated(ctx, Gate(outer_gate, ctx), [cm_set(flag, rid)], label, extra=extra)
        return steps


def build_chains(model, options, report, parsers, lookups_used):
    chains = []
    consts_base = dict(model.vars)
    for iid, iconf in model.inputs.items():
        if not isinstance(iconf, dict) or iconf.get("disabled"):
            continue
        ctx0 = Ctx(options, report, consts_base, [], parsers, lookups_used)
        for fb_input, input_id, suffix, pre in map_input(iid, iconf, ctx0):
            hoisted = []
            consts = dict(consts_base)
            consts["__inputId"] = input_id
            ctx = Ctx(options, report, consts, hoisted, parsers, lookups_used)
            name = safe(iid + ("_" + suffix if suffix else ""))
            tag = "cribl." + name
            fb_input = dict(fb_input)
            fb_input["tag"] = tag
            ch = Chain(name=name, input=fb_input, tag=tag, input_id=input_id, hoisted=hoisted)
            ch.steps += pre
            # source-level fields
            meta = as_list(iconf.get("metadata"))
            if meta:
                gen = ctx.lua()
                body = []
                for m in meta:
                    try:
                        body.append(f'e[{lua_str(ctx.fkey(m["name"]))}] = {gen.expression(str(m.get("value", "")))}')
                    except (Untranslatable, JSSyntaxError) as ex:
                        report.add("todo", f"input {iid}", f"campo de metadata '{m.get('name')}': {ex}", str(m.get("value")))
                if body:
                    ch.steps.append(LuaStep(body, None, f"input {iid}: metadata"))
            rb = RouteBuilder(model, ctx)
            if iconf.get("pipeline"):
                ch.steps += rb.pc.convert(iconf["pipeline"])
            conns = as_list(iconf.get("connections"))
            if iconf.get("sendToRoutes", True) is False and conns:
                if len(conns) > 1:
                    report.add("todo", f"input {iid}", "QuickConnect com várias conexões: apenas a primeira foi migrada")
                c = conns[0]
                if c.get("pipeline"):
                    ch.steps += rb.expand_pipeline(c["pipeline"], None, f"input {iid}")
                ch.outputs.add(model.resolve_output(c.get("output")))
            else:
                steps, gates, _ = rb.build_routes(model.routes, None, "__cribl_route", f"input {iid}")
                ch.steps += steps
                outs = {model.resolve_output(r.get("output")) for r, _ in gates}
                if len(outs) <= 1:
                    ch.outputs |= outs
                else:
                    ch.needs_rewrite = True
                    for r, rid in gates:
                        ch.route_outputs[rid] = model.resolve_output(r.get("output"))
            keep = '"__cribl_route"' if ch.needs_rewrite else "nil"
            ch.steps.append(LuaStep([f"R.drop_internal(e, {keep})"], None, "remove campos internos (__*)"))
            chains.append(ch)
    return chains
