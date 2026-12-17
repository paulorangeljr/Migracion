"""Small JavaScript parser covering the subset used in Cribl filters,
Eval expressions and Code functions.

AST nodes are tuples whose first element is the node kind, e.g.
("binary", "+", left, right). See the parser methods for each shape.
"""
from __future__ import annotations

import re

__all__ = ["JSSyntaxError", "parse_expression", "parse_program", "tokenize"]


class JSSyntaxError(Exception):
    pass


PUNCTUATORS = sorted(
    """>>>= ||= &&= ??= ... === !== **= <<= >>= >>> ?? ?. => == != <= >= && || ++ -- += -= *= /= %=
    &= |= ^= << >> ** { } ( ) [ ] ; , < > + - * / % & | ^ ! ~ ? : = . @""".split(),
    key=len,
    reverse=True,
)

KEYWORDS = {
    "var", "let", "const", "if", "else", "return", "for", "while", "do", "break",
    "continue", "function", "new", "delete", "typeof", "instanceof", "in", "of",
    "true", "false", "null", "undefined", "try", "catch", "finally", "throw", "void",
    "switch", "case", "default",
}

_ident_re = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_num_re = re.compile(r"0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _regex_allowed(prev):
    if prev is None:
        return True
    kind, val = prev[0], prev[1]
    if kind in ("num", "str", "tpl", "regex", "ident"):
        return False
    if kind == "kw":
        return val not in ("true", "false", "null", "undefined")
    if kind == "punc":
        return val not in (")", "]", "}")
    return True


def _read_string(src, i, quote):
    out = []
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 1
            if i >= len(src):
                break
            e = src[i]
            simple = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
            if e in simple:
                out.append(simple[e])
            elif e == "u":
                if src[i + 1] == "{":
                    j = src.index("}", i)
                    out.append(chr(int(src[i + 2:j], 16)))
                    i = j
                else:
                    out.append(chr(int(src[i + 1:i + 5], 16)))
                    i += 4
            elif e == "x":
                out.append(chr(int(src[i + 1:i + 3], 16)))
                i += 2
            elif e == "\n":
                pass
            else:
                out.append(e)
            i += 1
            continue
        if c == quote:
            return "".join(out), i + 1
        out.append(c)
        i += 1
    raise JSSyntaxError("unterminated string literal")


def tokenize(src: str):
    toks = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n\ufeff\xa0":
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise JSSyntaxError("unterminated comment")
            i = j + 2
            continue
        prev = toks[-1] if toks else None
        if c in "'\"":
            s, i = _read_string(src, i, c)
            toks.append(("str", s))
            continue
        if c == "`":
            parts, i = _read_template(src, i)
            toks.append(("tpl", parts))
            continue
        if c == "/" and _regex_allowed(prev):
            j = i + 1
            in_class = False
            while j < n:
                ch = src[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    break
                elif ch == "\n":
                    raise JSSyntaxError("unterminated regex")
                j += 1
            body = src[i + 1:j]
            j += 1
            m = re.match(r"[a-z]*", src[j:])
            flags = m.group(0)
            toks.append(("regex", (body, flags)))
            i = j + len(flags)
            continue
        m = _num_re.match(src, i)
        if m and (c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit())):
            txt = m.group(0)
            val = int(txt, 16) if txt[:2].lower() == "0x" else float(txt)
            if isinstance(val, float) and val.is_integer() and "." not in txt and "e" not in txt.lower():
                val = int(val)
            toks.append(("num", val))
            i = m.end()
            continue
        m = _ident_re.match(src, i)
        if m:
            w = m.group(0)
            toks.append(("kw" if w in KEYWORDS else "ident", w))
            i = m.end()
            continue
        for p in PUNCTUATORS:
            if src.startswith(p, i):
                toks.append(("punc", p))
                i += len(p)
                break
        else:
            raise JSSyntaxError(f"unexpected character {c!r} at {i}")
    toks.append(("eof", None))
    return toks


def _read_template(src, i):
    """Returns list of parts: str or source substring (expression) wrapped as ('expr', src)."""
    parts = []
    buf = []
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            nxt = src[i + 1]
            buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            i += 2
            continue
        if c == "`":
            if buf:
                parts.append("".join(buf))
            return parts, i + 1
        if c == "$" and i + 1 < len(src) and src[i + 1] == "{":
            if buf:
                parts.append("".join(buf))
                buf = []
            depth = 1
            j = i + 2
            while j < len(src) and depth:
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                elif src[j] in "'\"":
                    _, j = _read_string(src, j, src[j])
                    continue
                elif src[j] == "`":
                    _, j = _read_template(src, j)
                    continue
                j += 1
            parts.append(("expr", src[i + 2:j - 1]))
            i = j
            continue
        buf.append(c)
        i += 1
    raise JSSyntaxError("unterminated template literal")


BINARY_PREC = {
    "??": 1,
    "||": 2,
    "&&": 3,
    "|": 4, "^": 5, "&": 6,
    "==": 7, "!=": 7, "===": 7, "!==": 7,
    "<": 8, ">": 8, "<=": 8, ">=": 8, "instanceof": 8, "in": 8,
    "<<": 9, ">>": 9, ">>>": 9,
    "+": 10, "-": 10,
    "*": 11, "/": 11, "%": 11,
    "**": 12,
}
ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "**=", "&=", "|=", "^=", "<<=", ">>=", "??=", "||=", "&&="}


class Parser:
    def __init__(self, src: str):
        self.src = src
        self.toks = tokenize(src)
        self.pos = 0
        self.no_in = False

    # -- helpers
    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def is_(self, kind, val=None, k=0):
        t = self.peek(k)
        return t[0] == kind and (val is None or t[1] == val)

    def punc(self, val, k=0):
        return self.is_("punc", val, k)

    def kw(self, val, k=0):
        return self.is_("kw", val, k)

    def expect(self, kind, val=None):
        t = self.next()
        if t[0] != kind or (val is not None and t[1] != val):
            raise JSSyntaxError(f"expected {val or kind}, got {t[1]!r}")
        return t

    def eat(self, val):
        if self.punc(val):
            self.pos += 1
            return True
        return False

    # -- statements
    def program(self):
        body = []
        while not self.is_("eof"):
            body.append(self.statement())
        return ("block", body)

    def statement(self):
        t = self.peek()
        if t == ("punc", "{"):
            return self.block()
        if t == ("punc", ";"):
            self.next()
            return ("empty",)
        if t[0] == "kw":
            w = t[1]
            if w in ("var", "let", "const"):
                s = self.var_decl()
                self.semi()
                return s
            if w == "if":
                self.next()
                self.expect("punc", "(")
                c = self.expression()
                self.expect("punc", ")")
                then = self.statement()
                els = None
                if self.kw("else"):
                    self.next()
                    els = self.statement()
                return ("if", c, then, els)
            if w == "return":
                self.next()
                e = None
                if not (self.punc(";") or self.punc("}") or self.is_("eof")):
                    e = self.expression()
                self.semi()
                return ("return", e)
            if w == "for":
                return self.for_stmt()
            if w == "while":
                self.next()
                self.expect("punc", "(")
                c = self.expression()
                self.expect("punc", ")")
                return ("while", c, self.statement())
            if w == "do":
                self.next()
                body = self.statement()
                if not self.kw("while"):
                    raise JSSyntaxError("expected while")
                self.next()
                self.expect("punc", "(")
                c = self.expression()
                self.expect("punc", ")")
                self.semi()
                return ("dowhile", body, c)
            if w in ("break", "continue"):
                self.next()
                self.semi()
                return (w,)
            if w == "function":
                self.next()
                name = self.expect("ident")[1]
                params, body = self.func_rest()
                return ("funcdecl", name, params, body)
            if w == "throw":
                self.next()
                e = self.expression()
                self.semi()
                return ("throw", e)
            if w == "try":
                self.next()
                blk = self.block()
                cname, cblk, fblk = None, None, None
                if self.kw("catch"):
                    self.next()
                    if self.eat("("):
                        cname = self.expect("ident")[1]
                        self.expect("punc", ")")
                    cblk = self.block()
                if self.kw("finally"):
                    self.next()
                    fblk = self.block()
                return ("try", blk, cname, cblk, fblk)
            if w == "switch":
                return self.switch_stmt()
        e = self.expression()
        self.semi()
        return ("expr", e)

    def switch_stmt(self):
        self.next()
        self.expect("punc", "(")
        disc = self.expression()
        self.expect("punc", ")")
        self.expect("punc", "{")
        cases = []
        while not self.eat("}"):
            if self.kw("case"):
                self.next()
                test = self.expression()
            else:
                self.expect("kw", "default")
                test = None
            self.expect("punc", ":")
            body = []
            while not (self.kw("case") or self.kw("default") or self.punc("}")):
                body.append(self.statement())
            cases.append((test, body))
        return ("switch", disc, cases)

    def semi(self):
        self.eat(";")

    def block(self):
        self.expect("punc", "{")
        body = []
        while not self.eat("}"):
            body.append(self.statement())
        return ("block", body)

    def var_decl(self):
        kind = self.next()[1]
        decls = []
        while True:
            if self.punc("[") or self.punc("{"):
                raise JSSyntaxError("destructuring is not supported")
            name = self.expect("ident")[1]
            init = None
            if self.eat("="):
                init = self.assign()
            decls.append((name, init))
            if not self.eat(","):
                break
        return ("var", kind, decls)

    def for_stmt(self):
        self.next()
        self.expect("punc", "(")
        if self.kw("var") or self.kw("let") or self.kw("const"):
            if self.is_("ident", None, 1) and (self.kw("of", 2) or self.kw("in", 2)):
                self.next()
                name = self.next()[1]
                kind = self.next()[1]
                it = self.expression()
                self.expect("punc", ")")
                return ("for_" + kind, name, it, self.statement())
            self.no_in = True
            init = self.var_decl()
            self.no_in = False
        elif self.punc(";"):
            init = None
        else:
            if self.is_("ident") and (self.kw("of", 1) or self.kw("in", 1)):
                name = self.next()[1]
                kind = self.next()[1]
                it = self.expression()
                self.expect("punc", ")")
                return ("for_" + kind, name, it, self.statement())
            self.no_in = True
            init = ("expr", self.expression())
            self.no_in = False
        self.expect("punc", ";")
        test = None if self.punc(";") else self.expression()
        self.expect("punc", ";")
        update = None if self.punc(")") else self.expression()
        self.expect("punc", ")")
        return ("for", init, test, update, self.statement())

    def func_rest(self):
        self.expect("punc", "(")
        params = []
        while not self.eat(")"):
            params.append(self.expect("ident")[1])
            self.eat(",")
        return params, self.block()

    # -- expressions
    def expression(self):
        e = self.assign()
        if self.punc(","):
            seq = [e]
            while self.eat(","):
                seq.append(self.assign())
            return ("seq", seq)
        return e

    def assign(self):
        # arrow functions
        if self.is_("ident") and self.punc("=>", 1):
            name = self.next()[1]
            self.next()
            return self.arrow_body([name])
        if self.punc("("):
            j = self.pos + 1
            params = []
            ok = True
            while True:
                t = self.toks[j]
                if t == ("punc", ")"):
                    break
                if t[0] != "ident":
                    ok = False
                    break
                params.append(t[1])
                j += 1
                if self.toks[j] == ("punc", ","):
                    j += 1
            if ok and self.toks[j + 1] == ("punc", "=>"):
                self.pos = j + 2
                return self.arrow_body(params)
        left = self.conditional()
        t = self.peek()
        if t[0] == "punc" and t[1] in ASSIGN_OPS:
            if left[0] not in ("ident", "member"):
                raise JSSyntaxError("invalid assignment target")
            self.next()
            return ("assign", t[1], left, self.assign())
        return left

    def arrow_body(self, params):
        if self.punc("{"):
            return ("func", params, self.block())
        return ("func", params, ("block", [("return", self.assign())]))

    def conditional(self):
        c = self.binary(0)
        if self.eat("?"):
            saved = self.no_in
            self.no_in = False
            a = self.assign()
            self.no_in = saved
            self.expect("punc", ":")
            b = self.assign()
            return ("cond", c, a, b)
        return c

    def binary(self, min_prec):
        left = self.unary()
        while True:
            t = self.peek()
            op = t[1] if t[0] in ("punc", "kw") else None
            if op not in BINARY_PREC or (op == "in" and self.no_in):
                break
            prec = BINARY_PREC[op]
            if prec <= min_prec and not (op == "**" and prec == min_prec):
                break
            self.next()
            right = self.binary(prec if op != "**" else prec - 1)
            kind = "logical" if op in ("&&", "||", "??") else "binary"
            left = (kind, op, left, right)
        return left

    def unary(self):
        t = self.peek()
        if t[0] == "punc" and t[1] in ("!", "-", "+", "~"):
            self.next()
            return ("unary", t[1], self.unary())
        if t[0] == "punc" and t[1] in ("++", "--"):
            self.next()
            return ("update", t[1], True, self.unary())
        if t[0] == "kw" and t[1] in ("typeof", "delete", "void"):
            self.next()
            return ("unary", t[1], self.unary())
        e = self.postfix()
        return e

    def postfix(self):
        e = self.call_member()
        t = self.peek()
        if t[0] == "punc" and t[1] in ("++", "--"):
            self.next()
            return ("update", t[1], False, e)
        return e

    def call_member(self):
        if self.kw("new"):
            self.next()
            callee = self.primary()
            while self.punc("."):
                self.next()
                callee = ("member", callee, ("str", self.next()[1]), False, False)
            args = self.args() if self.punc("(") else []
            e = ("new", callee, args)
        else:
            e = self.primary()
        while True:
            if self.punc("."):
                self.next()
                name = self.next()
                if name[0] not in ("ident", "kw"):
                    raise JSSyntaxError("bad property name")
                e = ("member", e, ("str", name[1]), False, False)
            elif self.punc("?."):
                self.next()
                if self.punc("["):
                    self.next()
                    p = self.expression()
                    self.expect("punc", "]")
                    e = ("member", e, p, True, True)
                elif self.punc("("):
                    e = ("call", e, self.args())
                else:
                    e = ("member", e, ("str", self.next()[1]), False, True)
            elif self.punc("["):
                self.next()
                p = self.expression()
                self.expect("punc", "]")
                e = ("member", e, p, True, False)
            elif self.punc("("):
                e = ("call", e, self.args())
            elif self.is_("tpl"):
                raise JSSyntaxError("tagged templates are not supported")
            else:
                return e

    def args(self):
        self.expect("punc", "(")
        out = []
        while not self.eat(")"):
            if self.eat("..."):
                out.append(("spread", self.assign()))
            else:
                out.append(self.assign())
            self.eat(",")
        return out

    def primary(self):
        t = self.next()
        k, v = t
        if k == "num":
            return ("num", v)
        if k == "str":
            return ("str", v)
        if k == "regex":
            return ("regex", v[0], v[1])
        if k == "tpl":
            parts = []
            for p in v:
                if isinstance(p, tuple):
                    parts.append(parse_expression(p[1]))
                else:
                    parts.append(p)
            return ("tpl", parts)
        if k == "ident":
            return ("ident", v)
        if k == "kw":
            if v == "true":
                return ("bool", True)
            if v == "false":
                return ("bool", False)
            if v == "null":
                return ("null",)
            if v == "undefined":
                return ("undef",)
            if v == "function":
                if self.is_("ident"):
                    self.next()
                params, body = self.func_rest()
                return ("func", params, body)
        if t == ("punc", "("):
            saved = self.no_in
            self.no_in = False
            e = self.expression()
            self.no_in = saved
            self.expect("punc", ")")
            return e
        if t == ("punc", "["):
            items = []
            while not self.eat("]"):
                if self.eat("..."):
                    items.append(("spread", self.assign()))
                else:
                    items.append(self.assign())
                self.eat(",")
            return ("array", items)
        if t == ("punc", "{"):
            props = []
            while not self.eat("}"):
                if self.eat("..."):
                    props.append(("...", self.assign()))
                    self.eat(",")
                    continue
                kt = self.next()
                if kt[0] in ("ident", "kw", "str"):
                    key = kt[1]
                elif kt[0] == "num":
                    key = str(kt[1])
                elif kt == ("punc", "["):
                    key = self.assign()
                    self.expect("punc", "]")
                else:
                    raise JSSyntaxError("bad object key")
                if self.eat(":"):
                    val = self.assign()
                else:
                    val = ("ident", key)
                props.append((key, val))
                self.eat(",")
            return ("object", props)
        raise JSSyntaxError(f"unexpected token {v!r}")


def parse_expression(src: str):
    p = Parser(src)
    e = p.expression()
    p.eat(";")
    if not p.is_("eof"):
        raise JSSyntaxError(f"unexpected token {p.peek()[1]!r} after expression")
    return e


def parse_program(src: str):
    return Parser(src).program()
