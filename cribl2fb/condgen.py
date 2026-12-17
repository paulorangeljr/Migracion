"""JS filter expression -> Fluent Bit processor ``condition`` block.

Only a subset maps natively (comparisons, regex tests, includes/startsWith,
in-lists) combined with a single level of && or ||. Everything else raises
NotNative and the caller falls back to Lua.
"""
from __future__ import annotations

from .fold import truthy
from .regex import escape_onigmo, to_onigmo


class NotNative(Exception):
    pass


ALWAYS = "always"
NEVER = "never"


def _js_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


class CondGen:
    def __init__(self, field_map=None, local_names=()):
        self.field_map = field_map or {}
        self.local_names = set(local_names)

    def field(self, n):
        """AST -> record accessor ('$a', "$a['b']") or raise."""
        parts = []
        cur = n
        while cur[0] == "member":
            if cur[2][0] not in ("str", "num"):
                raise NotNative("acesso computado")
            parts.append(str(cur[2][1]))
            cur = cur[1]
        if cur == ("ident", "__e"):
            if not parts:
                raise NotNative("__e inteiro")
            top = parts.pop()
        elif cur[0] == "ident" and cur[1] not in self.local_names:
            top = cur[1]
        else:
            raise NotNative("não é campo")
        if top in ("_time",) or top.startswith("__") and top not in ("__cribl_route",) and not top.startswith("__cf"):
            raise NotNative(f"campo {top} não existe no registro do Fluent Bit")
        top = self.field_map.get(top, top)
        acc = "$" + top
        for p in reversed(parts):
            acc += f"['{p}']"
        return acc

    def translate(self, n):
        """Returns ALWAYS, NEVER, or {'op': 'and'|'or', 'rules': [...]}"""
        t = truthy(n)
        if t is True:
            return ALWAYS
        if t is False:
            return NEVER
        if n[0] == "logical" and n[1] in ("&&", "||"):
            op = "and" if n[1] == "&&" else "or"
            rules = []
            for side in (n[2], n[3]):
                sub = self.translate(side)
                if sub in (ALWAYS, NEVER):
                    raise NotNative("constante dentro de expressão lógica")
                if len(sub["rules"]) > 1 and sub["op"] != op:
                    raise NotNative("mistura de && e || sem suporte nativo")
                rules.extend(sub["rules"])
            return {"op": op, "rules": rules}
        return {"op": "and", "rules": [self.rule(n)]}

    def rule(self, n, negate=False):
        k = n[0]
        if k == "unary" and n[1] == "!":
            return self.rule(n[2], not negate)
        if k == "binary" and n[1] in ("==", "===", "!=", "!=="):
            a, b = n[2], n[3]
            if a[0] in ("str", "num", "bool"):
                a, b = b, a
            if b[0] not in ("str", "num", "bool"):
                raise NotNative("comparação sem literal")
            neg = n[1].startswith("!") != negate
            return {"field": self.field(a), "op": "neq" if neg else "eq", "value": _js_str(b[1])}
        if k == "binary" and n[1] in ("<", ">", "<=", ">="):
            a, b, op = n[2], n[3], n[1]
            if a[0] == "num":
                a, b = b, a
                op = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}[op]
            if b[0] != "num":
                raise NotNative("comparação numérica sem literal")
            if negate:
                op = {"<": ">=", ">": "<=", "<=": ">", ">=": "<"}[op]
            return {"field": self.field(a), "op": {"<": "lt", ">": "gt", "<=": "lte", ">=": "gte"}[op],
                    "value": b[1]}
        if k == "call" and n[1][0] == "member" and n[1][2][0] == "str":
            obj, meth, args = n[1][1], n[1][2][1], n[2]
            rop = "not_regex" if negate else "regex"
            if obj[0] == "regex" and meth == "test" and len(args) == 1:
                return {"field": self.field(args[0]), "op": rop, "value": to_onigmo(obj[1], obj[2])}
            if meth == "match" and len(args) == 1 and args[0][0] == "regex":
                return {"field": self.field(obj), "op": rop, "value": to_onigmo(args[0][1], args[0][2])}
            if meth in ("includes", "startsWith", "endsWith") and len(args) == 1 and args[0][0] == "str" \
                    and obj[0] != "array":
                lit = escape_onigmo(args[0][1])
                pat = {"includes": lit, "startsWith": "^" + lit, "endsWith": lit + "$"}[meth]
                return {"field": self.field(obj), "op": rop, "value": pat}
            if meth == "includes" and obj[0] == "array" and len(args) == 1 and \
                    all(i[0] in ("str", "num") for i in obj[1]):
                return {"field": self.field(args[0]), "op": "not_in" if negate else "in",
                        "value": [_js_str(i[1]) for i in obj[1]]}
            if meth == "indexOf":
                raise NotNative("indexOf")
        if k == "binary" and n[1] in ("!=", "!==", ">", ">=") and False:
            pass
        raise NotNative(f"expressão '{k}' sem equivalente nativo")


def combine_and(a, b):
    """AND two conditions. Returns None if it can't be expressed in one block."""
    if a == ALWAYS:
        return b
    if b == ALWAYS:
        return a
    if NEVER in (a, b):
        return NEVER
    if (a["op"] == "and" or len(a["rules"]) == 1) and (b["op"] == "and" or len(b["rules"]) == 1):
        return {"op": "and", "rules": a["rules"] + b["rules"]}
    return None
