"""Regex helpers.

* Cribl stores regexes as JS literals ("/foo(?<x>\\d+)/gi").
* Fluent Bit native components (parsers, content_modifier extract, grep,
  conditions) use Onigmo, which accepts almost all JS syntax.
* Lua inside Fluent Bit has *no* regex engine, only Lua patterns. We translate
  the (large) subset of JS regexes that can be expressed as Lua patterns and
  report the rest.
"""
from __future__ import annotations

import re


class Untranslatable(Exception):
    """Raised when a construct cannot be translated automatically."""


def parse_cribl_regex(s: str):
    """'/abc/gi' -> ('abc', 'gi'); plain strings are returned as-is."""
    if s is None:
        return None, ""
    s = str(s).strip()
    m = re.fullmatch(r"/(.*)/([a-z]*)", s, re.S)
    if m:
        return m.group(1), m.group(2)
    return s, ""


def to_onigmo(pattern: str, flags: str = "") -> str:
    """JS regex -> regex usable by Fluent Bit (Onigmo, Ruby syntax)."""
    prefix = ""
    if "i" in flags:
        prefix += "i"
    if "s" in flags:
        prefix += "m"  # Ruby's (?m) == dotall
    # JS named backreference \k<name> is the same in Onigmo; (?<name>) too.
    pattern = pattern.replace("\\/", "/")
    return (f"(?{prefix})" if prefix else "") + pattern


def named_groups(pattern: str):
    return re.findall(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>", pattern)


def escape_onigmo(text: str) -> str:
    return re.sub(r"([\\^$.|?*+()\[\]{}/])", r"\\\1", text)


# --------------------------------------------------------------------------
# JS regex -> Lua patterns

_LUA_MAGIC = set("^$()%.[]*+-?")

_CLASS_ESC = {
    "d": "%d", "D": "%D", "w": "[%w_]", "W": "[^%w_]", "s": "%s", "S": "%S",
}
_CLASS_ESC_IN_SET = {"d": "%d", "w": "%w_", "s": "%s", "D": None, "W": None, "S": None}


def _lua_lit(ch: str, icase: bool) -> str:
    if icase and ch.isalpha() and ch.lower() != ch.upper():
        return f"[{ch.lower()}{ch.upper()}]"
    if ch in _LUA_MAGIC:
        return "%" + ch
    if ch == "\0":
        return "%z"
    return ch


class _LuaRegex:
    def __init__(self, pattern, flags):
        self.p = pattern
        self.i = 0
        self.icase = "i" in flags
        self.group_names = []  # capture order -> name or None

    def fail(self, why):
        raise Untranslatable(f"regex /{self.p}/ não pode virar Lua pattern: {why}")

    def translate(self):
        """Returns list of alternatives (Lua patterns)."""
        alts = self._split_alternatives(self.p)
        if len(alts) > 1:
            out = []
            names = None
            for a in alts:
                sub = _LuaRegex(a, "i" if self.icase else "")
                out.extend(sub.translate())
                if names is None:
                    names = sub.group_names
                elif names != sub.group_names:
                    self.fail("alternativas com grupos de captura diferentes")
            self.group_names = names or []
            return out
        return [self._seq(self.p)]

    @staticmethod
    def _split_alternatives(p):
        depth = 0
        in_cls = False
        parts = []
        cur = []
        i = 0
        while i < len(p):
            c = p[i]
            if c == "\\":
                cur.append(p[i:i + 2])
                i += 2
                continue
            if in_cls:
                if c == "]":
                    in_cls = False
            elif c == "[":
                in_cls = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif c == "|" and depth == 0:
                parts.append("".join(cur))
                cur = []
                i += 1
                continue
            cur.append(c)
            i += 1
        parts.append("".join(cur))
        return parts

    def _seq(self, p):
        out = []
        i = 0
        n = len(p)
        while i < n:
            c = p[i]
            atom = None
            single = True  # can a Lua quantifier apply?
            if c == "^":
                if i != 0:
                    self.fail("'^' fora do início")
                out.append("^")
                i += 1
                continue
            if c == "$":
                if i != n - 1:
                    self.fail("'$' fora do fim")
                out.append("$")
                i += 1
                continue
            if c == "\\":
                e = p[i + 1] if i + 1 < n else "\\"
                i += 2
                if e in _CLASS_ESC:
                    atom = _CLASS_ESC[e]
                elif e == "b":
                    nxt = p[i] if i < n else ""
                    if nxt and (nxt.isalnum() or nxt == "_" or nxt == "\\" and p[i + 1:i + 2] in "dw"):
                        out.append("%f[%w_]")
                    else:
                        out.append("%f[^%w_]")
                    continue
                elif e == "B":
                    self.fail("\\B")
                elif e in "nrtfv0":
                    atom = _lua_lit({"n": "\n", "r": "\r", "t": "\t", "f": "\f", "v": "\v", "0": "\0"}[e], False)
                elif e == "x":
                    atom = _lua_lit(chr(int(p[i:i + 2], 16)), self.icase)
                    i += 2
                elif e == "u":
                    atom = _lua_lit(chr(int(p[i:i + 4], 16)), self.icase)
                    i += 4
                elif e.isdigit():
                    self.fail("backreference")
                else:
                    atom = _lua_lit(e, self.icase)
            elif c == ".":
                atom = "."
                i += 1
            elif c == "[":
                atom, i = self._char_class(p, i)
            elif c == "(":
                j = self._match_paren(p, i)
                inner = p[i + 1:j]
                capture = True
                name = None
                if inner.startswith("?:"):
                    capture = False
                    inner = inner[2:]
                elif inner.startswith("?<") and not inner.startswith("?<=") and not inner.startswith("?<!"):
                    k = inner.index(">")
                    name = inner[2:k]
                    inner = inner[k + 1:]
                elif inner.startswith("?"):
                    self.fail("lookahead/lookbehind")
                i = j + 1
                if i < n and p[i] in "*+?{":
                    # quantified group: only ok if group is a single atom
                    if capture:
                        self.fail("grupo de captura com quantificador")
                    if len(self._split_alternatives(inner)) > 1:
                        self.fail("alternância dentro de grupo quantificado")
                    sub = _LuaRegex(inner, "i" if self.icase else "")
                    piece = sub._seq(inner)
                    if not self._is_single(piece):
                        self.fail("quantificador sobre grupo com mais de um caractere")
                    atom = piece
                else:
                    if len(self._split_alternatives(inner)) > 1:
                        self.fail("alternância '|' dentro de grupo")
                    if capture:
                        self.group_names.append(name)
                    sub = _LuaRegex(inner, "i" if self.icase else "")
                    piece = sub._seq(inner)
                    self.group_names.extend(sub.group_names)
                    out.append(("(" + piece + ")") if capture else piece)
                    continue
            elif c in "*+?{":
                self.fail(f"quantificador solto '{c}'")
            else:
                atom = _lua_lit(c, self.icase)
                i += 1

            # quantifier
            if i < n and p[i] in "*+?{":
                q = p[i]
                if q == "{":
                    m = re.match(r"\{(\d+)(,(\d*))?\}", p[i:])
                    if not m:
                        out.append(atom + "{")
                        i += 1
                        continue
                    lo = int(m.group(1))
                    hi = None if m.group(2) and not m.group(3) else int(m.group(3) or lo)
                    i += m.end()
                    lazy = i < n and p[i] == "?"
                    if lazy:
                        i += 1
                    if hi is None:
                        out.append(atom * lo + atom + ("-" if lazy else "*"))
                    else:
                        if hi - lo > 64:
                            self.fail("repetição grande demais")
                        out.append(atom * lo + (atom + "?") * (hi - lo))
                    continue
                i += 1
                lazy = i < n and p[i] == "?"
                if lazy:
                    i += 1
                if q == "*":
                    out.append(atom + ("-" if lazy else "*"))
                elif q == "+":
                    out.append(atom + atom + "-" if lazy else atom + "+")
                else:
                    out.append(atom + "?")
            else:
                out.append(atom)
        return "".join(out)

    @staticmethod
    def _is_single(piece):
        if len(piece) == 1 and piece not in "^$":
            return True
        if len(piece) == 2 and piece[0] == "%":
            return True
        if piece.startswith("[") and piece.endswith("]") and piece.count("[") == 1:
            return True
        return False

    @staticmethod
    def _match_paren(p, i):
        depth = 0
        in_cls = False
        j = i
        while j < len(p):
            c = p[j]
            if c == "\\":
                j += 2
                continue
            if in_cls:
                if c == "]":
                    in_cls = False
            elif c == "[":
                in_cls = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return j
            j += 1
        raise Untranslatable("parêntese sem fechamento")

    def _char_class(self, p, i):
        j = i + 1
        neg = False
        if j < len(p) and p[j] == "^":
            neg = True
            j += 1
        items = []
        first = True
        while j < len(p) and (p[j] != "]" or first and False):
            c = p[j]
            if c == "\\":
                e = p[j + 1]
                j += 2
                if e in _CLASS_ESC_IN_SET:
                    v = _CLASS_ESC_IN_SET[e]
                    if v is None:
                        self.fail(f"\\{e} dentro de [...]")
                    items.append(v)
                    first = False
                    continue
                ch = {"n": "\n", "r": "\r", "t": "\t", "f": "\f", "v": "\v"}.get(e, e)
            else:
                ch = c
                j += 1
            # range?
            if j + 1 < len(p) and p[j] == "-" and p[j + 1] != "]":
                hi = p[j + 1]
                if hi == "\\":
                    hi = p[j + 2]
                    j += 1
                j += 2
                rng = (ch if ch.isalnum() else "%" + ch) + "-" + (hi if hi.isalnum() else "%" + hi)
                items.append(rng)
                if self.icase and ch.isalpha() and hi.isalpha():
                    other = (ch.swapcase()) + "-" + hi.swapcase()
                    items.append(other)
            else:
                if ch.isalnum():
                    items.append(ch)
                    if self.icase and ch.isalpha():
                        items.append(ch.swapcase())
                elif ch in "]^-%[":
                    items.append("%" + ch)
                else:
                    items.append(ch)
            first = False
        if j >= len(p):
            self.fail("classe sem fechamento")
        return "[" + ("^" if neg else "") + "".join(items) + "]", j + 1


MAX_VARIANTS = 32


def _tokens(p):
    """Split a regex into top-level tokens: ('lit', text) or ('grp', inner, quant)."""
    toks = []
    i = 0
    buf = []
    while i < len(p):
        c = p[i]
        if c == "\\":
            buf.append(p[i:i + 2])
            i += 2
            continue
        if c == "[":
            j = i + 1
            while j < len(p) and p[j] != "]":
                j += 2 if p[j] == "\\" else 1
            buf.append(p[i:j + 1])
            i = j + 1
            continue
        if c == "(":
            j = _LuaRegex._match_paren(p, i)
            inner = p[i + 1:j]
            q = ""
            k = j + 1
            m = re.match(r"(\*\??|\+\??|\?\??|\{\d+(,\d*)?\}\??)", p[k:])
            if m:
                q = m.group(0)
                k += len(q)
            if buf:
                toks.append(("lit", "".join(buf)))
                buf = []
            toks.append(("grp", inner, q))
            i = k
            continue
        buf.append(c)
        i += 1
    if buf:
        toks.append(("lit", "".join(buf)))
    return toks


def expand_variants(p, need_captures):
    """Expand alternations and optional groups into a list of plain variants,
    so that more regexes fit into Lua patterns (which lack '|' and group '?')."""
    alts = _LuaRegex._split_alternatives(p)
    if len(alts) > 1:
        out = []
        for a in alts:
            out.extend(expand_variants(a, need_captures))
            if len(out) > MAX_VARIANTS:
                raise Untranslatable(f"regex /{p}/ gera variantes demais para Lua")
        return out
    variants = [""]
    for tok in _tokens(p):
        if tok[0] == "lit":
            options = [tok[1]]
        else:
            inner, q = tok[1], tok[2]
            capturing = not inner.startswith("?")
            body = inner[2:] if inner.startswith("?:") else inner
            expandable = (not capturing or not need_captures) and not inner.startswith(("?=", "?!", "?<=", "?<!"))
            if inner.startswith("?<") and not inner.startswith(("?<=", "?<!")):
                expandable = not need_captures
                body = inner[inner.index(">") + 1:]
            has_alt = len(_LuaRegex._split_alternatives(body)) > 1
            if expandable and q in ("?", "??"):
                options = expand_variants(body, need_captures) + [""]
            elif expandable and q == "" and has_alt:
                options = expand_variants(body, need_captures)
            elif expandable and q == "":
                options = ["(?:" + body + ")"] if _LuaRegex._split_alternatives(body) else [body]
            else:
                options = ["(" + inner + ")" + q]
        variants = [v + o for v in variants for o in options]
        if len(variants) > MAX_VARIANTS:
            raise Untranslatable(f"regex /{p}/ gera variantes demais para Lua")
    return variants


def to_lua_patterns(pattern: str, flags: str = "", need_captures: bool = True):
    """Returns (list_of_lua_patterns, capture_names). Raises Untranslatable."""
    try:
        t = _LuaRegex(pattern, flags)
        pats = t.translate()
        return pats, t.group_names
    except Untranslatable:
        variants = expand_variants(pattern, need_captures)
        if len(variants) == 1 and variants[0] == pattern:
            raise
    pats = []
    names = None
    for v in variants:
        t = _LuaRegex(v, flags)
        pats.extend(t.translate())
        if names is None:
            names = t.group_names
        elif need_captures and names != t.group_names:
            raise Untranslatable(f"regex /{pattern}/: variantes com capturas diferentes")
    return pats, (names or [])


def js_replacement_to_lua(rep: str) -> str:
    """'$1-$<name>-$&' -> '%1-...-%0' (named refs need a function; rejected)."""
    out = []
    i = 0
    while i < len(rep):
        c = rep[i]
        if c == "%":
            out.append("%%")
        elif c == "$" and i + 1 < len(rep):
            n = rep[i + 1]
            if n.isdigit():
                out.append("%" + n)
                i += 2
                continue
            if n == "&":
                out.append("%0")
                i += 2
                continue
            if n == "$":
                out.append("$")
                i += 2
                continue
            if n == "<":
                raise Untranslatable("referência nomeada $<nome> em replace")
            out.append("$")
        else:
            out.append(c)
        i += 1
    return "".join(out)
