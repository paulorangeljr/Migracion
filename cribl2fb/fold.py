"""Constant folding / substitution on the JS AST.

Used to resolve values known at conversion time, e.g. ``__inputId`` for a
given Fluent Bit input, or Cribl global variables (``C.vars.x``), so that
routes like ``__inputId.startsWith('syslog:')`` disappear entirely.
"""
from __future__ import annotations

import re

LITERALS = ("num", "str", "bool", "null", "undef")


def is_lit(n):
    return n[0] in LITERALS


def lit_value(n):
    k = n[0]
    if k in ("num", "str", "bool"):
        return n[1]
    return None


def make_lit(v):
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", v)
    if v is None:
        return ("null",)
    return ("str", str(v))


def truthy(n):
    k = n[0]
    if k in ("null", "undef"):
        return False
    if k == "bool":
        return n[1]
    if k == "num":
        return n[1] != 0
    if k == "str":
        return n[1] != ""
    if k in ("array", "object", "regex", "func"):
        return True
    return None


def _js_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def member_path(n):
    """('member', ('ident','C'), ('str','vars')...) -> 'C.vars.x' or None."""
    if n[0] == "ident":
        return n[1]
    if n[0] == "member" and n[2][0] == "str":
        base = member_path(n[1])
        if base is not None:
            return base + "." + n[2][1]
    return None


def fold(n, consts: dict, shadowed=frozenset()):
    """Returns a new AST with constants substituted and folded."""
    if not isinstance(n, tuple):
        return n
    k = n[0]
    if k == "ident":
        if n[1] in consts and n[1] not in shadowed:
            return make_lit(consts[n[1]])
        return n
    if k == "member":
        path = member_path(n)
        if path and path in consts and path.split(".")[0] not in shadowed:
            return make_lit(consts[path])
        obj = fold(n[1], consts, shadowed)
        prop = fold(n[2], consts, shadowed)
        if obj[0] == "str" and prop == ("str", "length"):
            return ("num", len(obj[1]))
        return ("member", obj, prop, n[3], n[4])
    if k == "unary":
        a = fold(n[2], consts, shadowed)
        if n[1] == "!":
            t = truthy(a)
            if t is not None:
                return ("bool", not t)
        return ("unary", n[1], a)
    if k == "logical":
        a = fold(n[2], consts, shadowed)
        b = fold(n[3], consts, shadowed)
        ta = truthy(a)
        if n[1] == "&&":
            if ta is False:
                return a
            if ta is True:
                return b
            if truthy(b) is True and _is_boolish(a):
                return a
        elif n[1] == "||":
            if ta is True:
                return a
            if ta is False:
                return b
            if truthy(b) is False and _is_boolish(a):
                return a
        elif n[1] == "??":
            if a[0] in ("null", "undef"):
                return b
            if is_lit(a):
                return a
        return ("logical", n[1], a, b)
    if k == "binary":
        a = fold(n[2], consts, shadowed)
        b = fold(n[3], consts, shadowed)
        if is_lit(a) and is_lit(b):
            r = _fold_binary(n[1], a, b)
            if r is not None:
                return r
        return ("binary", n[1], a, b)
    if k == "cond":
        c = fold(n[1], consts, shadowed)
        t = truthy(c)
        if t is True:
            return fold(n[2], consts, shadowed)
        if t is False:
            return fold(n[3], consts, shadowed)
        return ("cond", c, fold(n[2], consts, shadowed), fold(n[3], consts, shadowed))
    if k == "call":
        callee = fold(n[1], consts, shadowed)
        args = [fold(a, consts, shadowed) for a in n[2]]
        if callee[0] == "member" and callee[2][0] == "str":
            obj, meth = callee[1], callee[2][1]
            if obj[0] == "str" and all(a[0] == "str" for a in args):
                s = obj[1]
                if meth == "startsWith" and len(args) == 1:
                    return ("bool", s.startswith(args[0][1]))
                if meth == "endsWith" and len(args) == 1:
                    return ("bool", s.endswith(args[0][1]))
                if meth == "includes" and len(args) == 1:
                    return ("bool", args[0][1] in s)
                if meth == "toLowerCase" and not args:
                    return ("str", s.lower())
                if meth == "toUpperCase" and not args:
                    return ("str", s.upper())
                if meth == "indexOf" and len(args) == 1:
                    return ("num", s.find(args[0][1]))
            if obj[0] == "regex" and meth == "test" and len(args) == 1 and args[0][0] == "str":
                try:
                    flags = re.I if "i" in obj[2] else 0
                    return ("bool", re.search(_js_to_py_regex(obj[1]), args[0][1], flags) is not None)
                except re.error:
                    pass
            if obj[0] == "array" and meth == "includes" and len(args) == 1 and is_lit(args[0]) \
                    and all(is_lit(i) for i in obj[1]):
                return ("bool", any(lit_value(i) == lit_value(args[0]) and i[0] == args[0][0] for i in obj[1]))
        return ("call", callee, args)
    if k == "tpl":
        parts = [p if isinstance(p, str) else fold(p, consts, shadowed) for p in n[1]]
        if all(isinstance(p, str) or is_lit(p) for p in parts):
            return ("str", "".join(p if isinstance(p, str) else _js_str(lit_value(p)) for p in parts))
        return ("tpl", parts)
    if k == "array":
        return ("array", [fold(i, consts, shadowed) for i in n[1]])
    if k == "object":
        return ("object", [(kk if isinstance(kk, str) else fold(kk, consts, shadowed), fold(v, consts, shadowed))
                           for kk, v in n[1]])
    if k == "seq":
        return ("seq", [fold(i, consts, shadowed) for i in n[1]])
    if k == "assign":
        return ("assign", n[1], n[2], fold(n[3], consts, shadowed))
    if k == "spread":
        return ("spread", fold(n[1], consts, shadowed))
    if k == "new":
        return ("new", n[1], [fold(a, consts, shadowed) for a in n[2]])
    # statements / functions: fold children conservatively
    if k == "func":
        return ("func", n[1], fold(n[2], consts, shadowed | frozenset(n[1])))
    if k == "block":
        return ("block", [fold(s, consts, shadowed) for s in n[1]])
    if k == "expr":
        return ("expr", fold(n[1], consts, shadowed))
    if k == "var":
        return ("var", n[1], [(name, fold(i, consts, shadowed) if i else None) for name, i in n[2]])
    if k == "if":
        return ("if", fold(n[1], consts, shadowed), fold(n[2], consts, shadowed),
                fold(n[3], consts, shadowed) if n[3] else None)
    if k == "return":
        return ("return", fold(n[1], consts, shadowed) if n[1] else None)
    return n


def _is_boolish(n):
    k = n[0]
    if k == "bool":
        return True
    if k == "binary" and n[1] in ("==", "!=", "===", "!==", "<", ">", "<=", ">=", "in", "instanceof"):
        return True
    if k == "unary" and n[1] == "!":
        return True
    if k == "logical" and n[1] in ("&&", "||"):
        return _is_boolish(n[2]) and _is_boolish(n[3])
    if k == "call" and n[1][0] == "member" and n[1][2][0] == "str" and \
            n[1][2][1] in ("startsWith", "endsWith", "includes", "test", "some", "every", "isArray", "hasOwnProperty"):
        return True
    return False


def _js_to_py_regex(p):
    return re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", p)


def _fold_binary(op, a, b):
    va, vb = lit_value(a), lit_value(b)
    na, nb = a[0] in ("null", "undef"), b[0] in ("null", "undef")
    if op in ("===", "!=="):
        same = (a[0] == b[0]) and (va == vb)
        return ("bool", same if op == "===" else not same)
    if op in ("==", "!="):
        if na or nb:
            eq = na and nb
        elif a[0] == b[0]:
            eq = va == vb
        else:
            try:
                eq = float(va) == float(vb)
            except (TypeError, ValueError):
                eq = False
        return ("bool", eq if op == "==" else not eq)
    if op == "+" and (a[0] == "str" or b[0] == "str"):
        return ("str", _js_str(va) + _js_str(vb))
    if a[0] == "num" and b[0] == "num":
        try:
            if op == "+":
                return ("num", va + vb)
            if op == "-":
                return ("num", va - vb)
            if op == "*":
                return ("num", va * vb)
            if op == "<":
                return ("bool", va < vb)
            if op == ">":
                return ("bool", va > vb)
            if op == "<=":
                return ("bool", va <= vb)
            if op == ">=":
                return ("bool", va >= vb)
        except TypeError:
            return None
    if a[0] == "str" and b[0] == "str" and op in ("<", ">", "<=", ">="):
        return ("bool", {"<": va < vb, ">": va > vb, "<=": va <= vb, ">=": va >= vb}[op])
    return None


def references(n, name):
    """True if identifier ``name`` appears anywhere in the AST."""
    if isinstance(n, tuple):
        if n[:2] == ("ident", name):
            return True
        return any(references(c, name) for c in n[1:])
    if isinstance(n, list):
        return any(references(c, name) for c in n)
    return False
