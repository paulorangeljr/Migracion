"""JavaScript AST -> Lua source, emulating JS semantics via runtime helpers (R.*)."""
from __future__ import annotations

from .jsparse import JSSyntaxError, parse_expression, parse_program
from .regex import Untranslatable, js_replacement_to_lua, parse_cribl_regex, to_lua_patterns

LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "goto", "if", "in",
    "local", "nil", "not", "or", "repeat", "return", "then", "true", "until", "while",
    "e", "R", "ts", "tag", "bit", "math", "string", "table", "os", "io", "type", "print", "pairs",
    "ipairs", "tostring", "tonumber", "error", "pcall", "select", "unpack", "next",
}

JS_GLOBALS = {
    "Math", "JSON", "C", "Date", "Object", "Array", "Number", "String", "Boolean", "parseInt",
    "parseFloat", "isNaN", "isFinite", "NaN", "Infinity", "console", "RegExp", "encodeURIComponent",
    "decodeURIComponent", "__e",
}

STRING_METHODS = {
    # js name: (lua helper, min args, max args)
    "toLowerCase": "R.lower", "toUpperCase": "R.upper", "toLocaleLowerCase": "R.lower",
    "toLocaleUpperCase": "R.upper", "trim": "R.trim", "trimStart": "R.trimStart",
    "trimEnd": "R.trimEnd", "trimLeft": "R.trimStart", "trimRight": "R.trimEnd",
    "includes": "R.includes", "indexOf": "R.indexOf", "lastIndexOf": "R.lastIndexOf",
    "startsWith": "R.startsWith", "endsWith": "R.endsWith", "slice": "R.slice",
    "substring": "R.substring", "substr": "R.substr", "charAt": "R.charAt",
    "charCodeAt": "R.charCodeAt", "padStart": "R.padStart", "padEnd": "R.padEnd",
    "repeat": "R.repeat_", "concat": "R.concat", "join": "R.join", "push": "R.push",
    "pop": "R.pop", "shift": "R.shift", "unshift": "R.unshift", "reverse": "R.reverse",
    "sort": "R.sort", "map": "R.map", "filter": "R.filter", "forEach": "R.forEach",
    "find": "R.find", "findIndex": "R.findIndex", "some": "R.some", "every": "R.every",
    "reduce": "R.reduce", "toFixed": "R.toFixed",
}
BOOL_METHODS = {"includes", "startsWith", "endsWith", "test", "some", "every", "hasOwnProperty", "isArray"}

C_FUNCS = {
    "C.Time.strftime": "R.strftime",
    "C.Encode.base64": "R.b64encode",
    "C.Decode.base64": "R.b64decode",
    "C.Net.cidrMatch": "R.cidr_match",
    "C.Net.isPrivate": "R.is_private_ip",
}

MATH_FUNCS = {
    "floor": "math.floor", "ceil": "math.ceil", "abs": "math.abs", "sqrt": "math.sqrt",
    "pow": "math.pow", "log": "math.log", "exp": "math.exp", "random": "math.random",
    "max": "math.max", "min": "math.min", "sin": "math.sin", "cos": "math.cos",
    "log10": "math.log10",
}


def lua_str(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 32 or o == 127:
            out.append("\\%03d" % o)
        elif o > 127:
            out.append("".join("\\%03d" % b for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def lua_num(v) -> str:
    if isinstance(v, float):
        if v != v:
            return "(0/0)"
        if v in (float("inf"), float("-inf")):
            return "math.huge" if v > 0 else "(-math.huge)"
        if v.is_integer():
            return str(int(v))
        return repr(v)
    return str(v)


class Scope:
    def __init__(self, parent=None):
        self.parent = parent
        self.names = {}

    def lookup(self, name):
        s = self
        while s:
            if name in s.names:
                return s.names[name]
            s = s.parent
        return None


class LuaGen:
    """Translates JS into Lua.

    field_map: maps Cribl field names to record keys (e.g. _raw -> log).
    hoisted: shared list of (name, lua_code) constants written at the top of the script.
    """

    def __init__(self, field_map=None, hoisted=None, consts=None, locals_=None):
        self.field_map = field_map or {}
        self.hoisted = hoisted if hoisted is not None else []
        self.scope = Scope()
        self.consts = consts or {}
        self.loop_labels = []
        self.label_n = 0
        self.tmp_n = 0
        self.notes = []
        for name, lua in (locals_ or {}).items():
            self.scope.names[name] = lua

    # ------------------------------------------------------------ fields
    def field_key(self, name: str) -> str:
        return self.field_map.get(name, name)

    def field_ref(self, name: str) -> str:
        return f"e[{lua_str(self.field_key(name))}]"

    # ------------------------------------------------------------ hoisting
    def hoist(self, code: str, prefix="K") -> str:
        for name, c in self.hoisted:
            if c == code:
                return "K." + name
        name = f"{prefix}_{len(self.hoisted) + 1}"
        self.hoisted.append((name, code))
        return "K." + name

    def regex_obj(self, pattern: str, flags: str, need_captures=True) -> str:
        pats, names = to_lua_patterns(pattern, flags, need_captures)
        code = "{ pats = {%s}, g = %s, names = {%s}, src = %s }" % (
            ", ".join(lua_str(p) for p in pats),
            "true" if "g" in flags else "false",
            ", ".join(lua_str(n) if n else "false" for n in names),
            lua_str(f"/{pattern}/{flags}"),
        )
        return self.hoist(code, "RE")

    # ------------------------------------------------------------ public
    def expression(self, src_or_ast):
        ast = parse_expression(src_or_ast) if isinstance(src_or_ast, str) else src_or_ast
        return self.expr(ast)[0]

    def condition(self, src_or_ast):
        ast = parse_expression(src_or_ast) if isinstance(src_or_ast, str) else src_or_ast
        return self.cond(ast)

    def program(self, src: str, indent="  "):
        ast = parse_program(src)
        lines = []
        self._hoist_vars(ast, self.scope)
        hoisted_vars = [v for v in self.scope.names.values() if v.startswith("v_")]
        if hoisted_vars:
            lines.append("local " + ", ".join(sorted(set(hoisted_vars))))
        for st in ast[1]:
            lines.extend(self.stmt(st))
        return "\n".join(indent + ln for ln in lines)

    # ------------------------------------------------------------ names
    def _local_name(self, name):
        return "v_" + name.replace("$", "_S_")

    def _declare(self, name):
        lua = self._local_name(name)
        self.scope.names[name] = lua
        return lua

    def _hoist_vars(self, node, scope):
        """JS 'var' is function-scoped: collect them to declare at the top."""
        if not isinstance(node, tuple):
            return
        k = node[0]
        if k == "var" and node[1] == "var":
            for name, _ in node[2]:
                scope.names[name] = self._local_name(name)
        if k == "funcdecl":
            scope.names[node[1]] = self._local_name(node[1])
            return
        if k == "func":
            return
        for c in node[1:]:
            if isinstance(c, tuple):
                self._hoist_vars(c, scope)
            elif isinstance(c, list):
                for x in c:
                    if isinstance(x, tuple):
                        self._hoist_vars(x, scope)

    # ------------------------------------------------------------ statements
    def stmt(self, s):
        k = s[0]
        if k == "empty":
            return []
        if k == "block":
            saved = self.scope
            self.scope = Scope(saved)
            out = ["do"] + ["  " + ln for st in s[1] for ln in self.stmt(st)] + ["end"]
            self.scope = saved
            return out
        if k == "expr":
            return self.expr_stmt(s[1])
        if k == "var":
            out = []
            for name, init in s[2]:
                val = self.expr(init)[0] if init is not None else "nil"
                if s[1] == "var" and self.scope.lookup(name):
                    out.append(f"{self.scope.lookup(name)} = {val}")
                else:
                    lua = self._declare(name)
                    out.append(f"local {lua} = {val}")
            return out
        if k == "if":
            out = [f"if {self.cond(s[1])} then"]
            out += self._indent(self._body(s[2]))
            els = s[3]
            while els is not None and els[0] == "if":
                out.append(f"elseif {self.cond(els[1])} then")
                out += self._indent(self._body(els[2]))
                els = els[3]
            if els is not None:
                out.append("else")
                out += self._indent(self._body(els))
            out.append("end")
            return out
        if k == "return":
            if s[1] is None:
                return ["do return end"]
            return [f"do return {self.expr(s[1])[0]} end"]
        if k == "throw":
            return [f"error(R.str({self.expr(s[1])[0]}), 0)"]
        if k in ("break",):
            return ["break"]
        if k == "continue":
            if not self.loop_labels:
                raise Untranslatable("continue fora de loop")
            return [f"goto {self.loop_labels[-1]}"]
        if k == "while":
            return self._loop(f"while {self.cond(s[1])} do", s[2], "end")
        if k == "dowhile":
            label = self._new_label()
            body = self._loop_body(s[1], label)
            return ["repeat"] + self._indent(body) + [f"until not ({self.cond(s[2])})"]
        if k == "for":
            saved = self.scope
            self.scope = Scope(saved)
            out = ["do"]
            if s[1] is not None:
                out += self._indent(self.stmt(s[1]))
            test = self.cond(s[2]) if s[2] is not None else "true"
            label = self._new_label()
            body = self._loop_body(s[4], label, trailer=self.expr_stmt(s[3]) if s[3] is not None else [])
            out += self._indent([f"while {test} do"] + self._indent(body) + ["end"])
            out.append("end")
            self.scope = saved
            return out
        if k == "for_of":
            it = self.expr(s[2])[0]
            saved = self.scope
            self.scope = Scope(saved)
            v = self._declare(s[1])
            label = self._new_label()
            body = self._loop_body(s[3], label)
            self.scope = saved
            return [f"for _, {v} in R.iter({it}) do"] + self._indent(body) + ["end"]
        if k == "for_in":
            it = self.expr(s[2])[0]
            saved = self.scope
            self.scope = Scope(saved)
            v = self._declare(s[1])
            label = self._new_label()
            body = self._loop_body(s[3], label)
            self.scope = saved
            return [f"for {v} in R.iter_keys({it}) do"] + self._indent(body) + ["end"]
        if k == "funcdecl":
            name = self.scope.lookup(s[1]) or self._declare(s[1])
            return self._function_lines(f"{name} = function", s[2], s[3])
        if k == "try":
            if self._contains_return(s[1]):
                raise Untranslatable("return dentro de try")
            out = ["do", "  local __ok, __err = pcall(function()"]
            out += self._indent(self._body(s[1]), 2)
            out.append("  end)")
            if s[3] is not None:
                out.append("  if not __ok then")
                saved = self.scope
                self.scope = Scope(saved)
                if s[2]:
                    v = self._declare(s[2])
                    out.append(f"    local {v} = {{ message = R.str(__err) }}")
                out += self._indent(self._body(s[3]), 2)
                self.scope = saved
                out.append("  end")
            if s[4] is not None:
                out += self._indent(self._body(s[4]))
            out.append("end")
            return out
        if k == "switch":
            disc = self.expr(s[1])[0]
            tmp = self._tmp()
            out = ["do", f"  local {tmp} = {disc}"]
            first = True
            default_body = None
            for idx, (test, body) in enumerate(s[2]):
                stmts = list(body)
                if stmts and stmts[-1][0] == "break":
                    stmts = stmts[:-1]
                elif stmts and stmts[-1][0] not in ("return", "throw") and idx != len(s[2]) - 1:
                    raise Untranslatable("switch com fall-through")
                if not body and idx != len(s[2]) - 1:
                    raise Untranslatable("switch com cases agrupados")
                if test is None:
                    default_body = stmts
                    continue
                kw = "if" if first else "elseif"
                first = False
                out.append(f"  {kw} R.seq({tmp}, {self.expr(test)[0]}) then")
                out += self._indent([ln for st in stmts for ln in self.stmt(st)], 2)
            if default_body is not None:
                if first:
                    out += self._indent([ln for st in default_body for ln in self.stmt(st)])
                else:
                    out.append("  else")
                    out += self._indent([ln for st in default_body for ln in self.stmt(st)], 2)
            if not first:
                out.append("  end")
            out.append("end")
            return out
        raise Untranslatable(f"instrução JS '{k}' não suportada")

    def _contains_return(self, n):
        if isinstance(n, tuple):
            if n[0] == "return":
                return True
            if n[0] in ("func", "funcdecl"):
                return False
            return any(self._contains_return(c) for c in n[1:])
        if isinstance(n, list):
            return any(self._contains_return(c) for c in n)
        return False

    def _tmp(self):
        self.tmp_n += 1
        return f"__t{self.tmp_n}"

    def _new_label(self):
        self.label_n += 1
        return f"continue_{self.label_n}"

    def _loop(self, head, body, tail):
        label = self._new_label()
        return [head] + self._indent(self._loop_body(body, label)) + [tail]

    def _loop_body(self, body, label, trailer=()):
        self.loop_labels.append(label)
        try:
            lines = self._body(body)
        finally:
            self.loop_labels.pop()
        uses = any(f"goto {label}" in ln for ln in lines)
        if uses:
            # Lua requires the label to be the last statement of the block
            lines = ["do"] + self._indent(lines) + ["end", f"::{label}::"]
        return lines + list(trailer)

    def _body(self, s):
        if s[0] == "block":
            saved = self.scope
            self.scope = Scope(saved)
            out = [ln for st in s[1] for ln in self.stmt(st)]
            self.scope = saved
            return out
        return self.stmt(s)

    @staticmethod
    def _indent(lines, n=1):
        return [("  " * n) + ln for ln in lines]

    def expr_stmt(self, e):
        k = e[0]
        if k == "assign":
            return self.assign_stmt(e)
        if k == "update":
            tgt = e[3]
            op = "+" if e[1] == "++" else "-"
            return self.assign_stmt(("assign", "=", tgt, ("binary", op, ("unary", "+", tgt), ("num", 1))))
        if k == "unary" and e[1] == "delete":
            tgt = e[2]
            if tgt[0] == "member":
                obj = self._obj_for_write(tgt[1])
                key = self._prop_key(tgt)
                if obj == "e":
                    return [f"e[{key}] = nil"]
                return [f"R.setidx({obj}, {key}, nil)"]
            raise Untranslatable("delete em algo que não é propriedade")
        if k == "seq":
            return [ln for x in e[1] for ln in self.expr_stmt(x)]
        if k == "call" and self._is_console(e[1]):
            return []
        if k == "logical" and e[1] in ("&&", "||"):
            # a && b(); as statement
            body = self.expr_stmt(e[3])
            c = self.cond(e[2])
            if e[1] == "||":
                c = f"not ({c})"
            return [f"if {c} then"] + self._indent(body) + ["end"]
        if k == "cond":
            return [f"if {self.cond(e[1])} then"] + self._indent(self.expr_stmt(e[2])) + ["else"] + \
                self._indent(self.expr_stmt(e[3])) + ["end"]
        code, _ = self.expr(e)
        tmp = self._tmp()
        return [f"local {tmp} = {code}"]

    def _is_console(self, callee):
        return callee[0] == "member" and callee[1] == ("ident", "console")

    def _obj_for_write(self, obj):
        if obj == ("ident", "__e"):
            return "e"
        return self.expr(obj)[0]

    def _prop_key(self, member):
        prop = member[2]
        if prop[0] == "str":
            if member[1] == ("ident", "__e"):
                return lua_str(self.field_key(prop[1]))
            return lua_str(prop[1])
        if prop[0] == "num":
            return lua_num(prop[1])
        code = self.expr(prop)[0]
        if member[1] == ("ident", "__e"):
            return code
        return code

    def assign_stmt(self, e):
        _, op, tgt, val = e
        if op != "=":
            binop = op[:-1]
            if binop in ("&&", "||", "??"):
                val = ("logical", binop, tgt, val)
            else:
                val = ("binary", binop, tgt, val)
        value = self.expr(val)[0]
        if tgt[0] == "ident":
            name = tgt[1]
            lua = self.scope.lookup(name)
            if lua:
                return [f"{lua} = {value}"]
            if name == "__e":
                raise Untranslatable("reatribuir __e inteiro")
            if name in JS_GLOBALS:
                raise Untranslatable(f"atribuição ao global {name}")
            return [f"{self.field_ref(name)} = {value}"]
        if tgt[0] == "member":
            obj = self._obj_for_write(tgt[1])
            key = self._prop_key(tgt)
            if obj == "e":
                return [f"e[{key}] = {value}"]
            return [f"R.setidx({obj}, {key}, {value})"]
        raise Untranslatable("alvo de atribuição não suportado")

    def _function_lines(self, head, params, body):
        saved_scope, saved_labels = self.scope, self.loop_labels
        self.scope = Scope(saved_scope)
        self.loop_labels = []
        ps = [self._declare(p) for p in params]
        self._hoist_vars(body, self.scope)
        hoisted = [v for k, v in self.scope.names.items() if k not in params]
        lines = [f"{head}({', '.join(ps)})"]
        if hoisted:
            lines.append("  local " + ", ".join(sorted(set(hoisted))))
        lines += self._indent(self._body(body))
        lines.append("end")
        self.scope, self.loop_labels = saved_scope, saved_labels
        return lines

    # ------------------------------------------------------------ expressions
    # returns (code, type) where type in bool|num|str|any
    def cond(self, n):
        k = n[0]
        if k == "logical" and n[1] == "&&":
            return f"({self.cond(n[2])} and {self.cond(n[3])})"
        if k == "logical" and n[1] == "||":
            return f"({self.cond(n[2])} or {self.cond(n[3])})"
        if k == "unary" and n[1] == "!":
            return f"(not {self.cond(n[2])})"
        code, t = self.expr(n)
        if t == "bool":
            return code
        return f"R.truthy({code})"

    def expr(self, n):
        k = n[0]
        m = getattr(self, "e_" + k, None)
        if m is None:
            raise Untranslatable(f"expressão JS '{k}' não suportada")
        return m(n)

    def e_num(self, n):
        return lua_num(n[1]), "num"

    def e_str(self, n):
        return lua_str(n[1]), "str"

    def e_bool(self, n):
        return ("true" if n[1] else "false"), "bool"

    def e_null(self, n):
        return "R.NULL", "any"

    def e_undef(self, n):
        return "nil", "any"

    def e_regex(self, n):
        return self.regex_obj(n[1], n[2]), "regex"

    def e_tpl(self, n):
        parts = []
        for p in n[1]:
            if isinstance(p, str):
                if p:
                    parts.append(lua_str(p))
            else:
                c, t = self.expr(p)
                parts.append(c if t == "str" else f"R.str({c})")
        if not parts:
            return '""', "str"
        return "(" + " .. ".join(parts) + ")", "str"

    def e_ident(self, n):
        name = n[1]
        lua = self.scope.lookup(name)
        if lua:
            return lua, "any"
        if name in self.consts:
            v = self.consts[name]
            if isinstance(v, str):
                return lua_str(v), "str"
            if isinstance(v, bool):
                return ("true" if v else "false"), "bool"
            return lua_num(v), "num"
        if name == "__e":
            return "e", "any"
        if name == "NaN":
            return "(0/0)", "num"
        if name == "Infinity":
            return "math.huge", "num"
        if name in JS_GLOBALS:
            raise Untranslatable(f"uso do global '{name}' como valor")
        return self.field_ref(name), "any"

    def e_array(self, n):
        if any(i[0] == "spread" for i in n[1]):
            parts = []
            for i in n[1]:
                if i[0] == "spread":
                    parts.append(self.expr(i[1])[0])
                else:
                    parts.append(f"R.arr({{{self.expr(i)[0]}}})")
            return f"R.concat(R.arr({{}}), {', '.join(parts)})", "any"
        return "R.arr({" + ", ".join(self.expr(i)[0] for i in n[1]) + "})", "any"

    def e_object(self, n):
        items = []
        spreads = []
        for key, val in n[1]:
            if key == "...":
                spreads.append(self.expr(val)[0])
                continue
            kcode = lua_str(key) if isinstance(key, str) else self.expr(key)[0]
            items.append(f"[{kcode}] = {self.expr(val)[0]}")
        base = "{" + ", ".join(items) + "}"
        if spreads:
            return f"R.assign({{}}, {', '.join(spreads)}, {base})", "any"
        return base, "any"

    def e_seq(self, n):
        raise Untranslatable("operador vírgula em expressão")

    def e_assign(self, n):
        raise Untranslatable("atribuição dentro de expressão")

    def e_update(self, n):
        raise Untranslatable("++/-- dentro de expressão")

    def e_func(self, n):
        lines = self._function_lines("function", n[1], n[2])
        return "\n".join(lines), "func"

    def e_unary(self, n):
        op = n[1]
        if op == "!":
            return f"(not {self.cond(n[2])})", "bool"
        a, t = self.expr(n[2])
        if op == "-":
            return (f"(-{a})" if t == "num" else f"(-R.num({a}))"), "num"
        if op == "+":
            return (a if t == "num" else f"R.num({a})"), "num"
        if op == "typeof":
            return f"R.typeof({a})", "str"
        if op == "void":
            return "nil", "any"
        if op == "~":
            return f"bit.bnot(R.num({a}))", "num"
        if op == "delete":
            raise Untranslatable("delete dentro de expressão")
        raise Untranslatable(f"operador unário {op}")

    def _is_nullish_lit(self, n):
        return n[0] in ("null", "undef")

    def e_binary(self, n):
        op, an, bn = n[1], n[2], n[3]
        if op in ("==", "!=", "===", "!=="):
            neg = op.startswith("!")
            if self._is_nullish_lit(an) or self._is_nullish_lit(bn):
                other = bn if self._is_nullish_lit(an) else an
                lit = an if self._is_nullish_lit(an) else bn
                o = self.expr(other)[0]
                if op in ("===", "!==") and lit[0] == "undef":
                    code = f"({o} == nil)"
                elif op in ("===", "!==") and lit[0] == "null":
                    code = f"({o} == R.NULL)"
                else:
                    code = f"({o} == nil or {o} == R.NULL)"
                return (f"(not {code})" if neg else code), "bool"
            a, ta = self.expr(an)
            b, tb = self.expr(bn)
            if op in ("===", "!==") or (ta == tb and ta in ("str", "num", "bool")):
                code = f"({a} {'~=' if neg else '=='} {b})"
                return code, "bool"
            code = f"R.eq({a}, {b})"
            return (f"(not {code})" if neg else code), "bool"
        if op == "in":
            b = self.expr(bn)[0]
            a = self.expr(an)[0]
            return f"(R.idx({b}, {a}) ~= nil)", "bool"
        if op == "instanceof":
            raise Untranslatable("instanceof")
        a, ta = self.expr(an)
        b, tb = self.expr(bn)
        if op == "+":
            if ta == "num" and tb == "num":
                return f"({a} + {b})", "num"
            if ta == "str" or tb == "str":
                sa = a if ta == "str" else f"R.str({a})"
                sb = b if tb == "str" else f"R.str({b})"
                return f"({sa} .. {sb})", "str"
            return f"R.add({a}, {b})", "any"
        na = a if ta == "num" else f"R.num({a})"
        nb = b if tb == "num" else f"R.num({b})"
        if op in ("-", "*", "/"):
            return f"({na} {op} {nb})", "num"
        if op == "%":
            return f"math.fmod({na}, {nb})", "num"
        if op == "**":
            return f"({na} ^ {nb})", "num"
        if op in ("<", ">", "<=", ">="):
            if ta == "num" and tb == "num":
                return f"({a} {op} {b})", "bool"
            fn = {"<": "lt", ">": "gt", "<=": "le", ">=": "ge"}[op]
            return f"R.{fn}({a}, {b})", "bool"
        bitops = {"&": "band", "|": "bor", "^": "bxor", "<<": "lshift", ">>": "arshift", ">>>": "rshift"}
        if op in bitops:
            return f"bit.{bitops[op]}({na}, {nb})", "num"
        raise Untranslatable(f"operador {op}")

    def e_logical(self, n):
        op = n[1]
        a, ta = self.expr(n[2])
        b, tb = self.expr(n[3])
        if op == "??":
            return f"R.coalesce({a}, {b})", "any"
        if op == "&&":
            if ta == "bool":
                return f"({a} and {b})", ("bool" if tb == "bool" else "any")
            return f"R.and_({a}, {b})", "any"
        if ta == "bool" and tb == "bool":
            return f"({a} or {b})", "bool"
        return f"R.or_({a}, {b})", "any"

    def e_cond(self, n):
        c = self.cond(n[1])
        a, ta = self.expr(n[2])
        b, tb = self.expr(n[3])
        t = ta if ta == tb else "any"
        if n[2][0] in ("str", "num") or (n[2][0] == "bool" and n[2][1]) or n[2][0] == "tpl":
            return f"({c} and {a} or {b})", t
        return f"(function() if {c} then return {a} end return {b} end)()", t

    def e_member(self, n):
        obj, prop, computed = n[1], n[2], n[3]
        from .fold import member_path
        path = member_path(n)
        if path:
            if path in self.consts:
                v = self.consts[path]
                return (lua_str(v), "str") if isinstance(v, str) else (lua_num(v), "num")
            if path.startswith("C.env."):
                return f"os.getenv({lua_str(path[6:])})", "str"
            if path.startswith("C.vars."):
                raise Untranslatable(f"variável global Cribl '{path}' não encontrada (vars.yml)")
            if path in ("Math.PI",):
                return "math.pi", "num"
            if path == "Math.E":
                return "math.exp(1)", "num"
            if path.split(".")[0] in ("C", "Math", "JSON", "Object", "Date", "Number") and \
                    not self.scope.lookup(path.split(".")[0]):
                raise Untranslatable(f"'{path}' não suportado")
        if obj == ("ident", "__e"):
            if prop[0] == "str":
                return self.field_ref(prop[1]), "any"
            return f"e[{self.expr(prop)[0]}]", "any"
        o = self.expr(obj)[0]
        if prop[0] == "str":
            if prop[1] == "length":
                return f"R.idx({o}, \"length\")", "num"
            return f"R.idx({o}, {lua_str(prop[1])})", "any"
        return f"R.idx({o}, {self.expr(prop)[0]})", "any"

    def e_new(self, n):
        callee = n[1]
        args = n[2]
        if callee == ("ident", "RegExp"):
            if args and args[0][0] == "str" and (len(args) == 1 or args[1][0] == "str"):
                return self.regex_obj(args[0][1], args[1][1] if len(args) > 1 else ""), "regex"
            raise Untranslatable("new RegExp com padrão dinâmico")
        if callee == ("ident", "Date"):
            if not args:
                return "R.now_ms()", "num"
            a, t = self.expr(args[0])
            return (a if t == "num" else f"R.num({a})"), "num"
        if callee == ("ident", "Array") and not args:
            return "R.arr({})", "any"
        if callee == ("ident", "Object") and not args:
            return "{}", "any"
        if callee == ("ident", "Set"):
            raise Untranslatable("new Set")
        raise Untranslatable("operador new")

    def _regex_arg(self, node, need_captures=True):
        if node[0] == "regex":
            return self.regex_obj(node[1], node[2], need_captures), True
        if node[0] == "new" and node[1] == ("ident", "RegExp"):
            return self.e_new(node)[0], True
        return None, False

    def e_call(self, n):
        callee, args = n[1], n[2]
        if any(a[0] == "spread" for a in args):
            raise Untranslatable("spread em argumentos")
        argc = [self.expr(a)[0] for a in args] if not any(a[0] in ("func",) for a in args) else None

        def A():
            return [self.expr(a)[0] for a in args]

        if callee[0] == "ident":
            name = callee[1]
            lua = self.scope.lookup(name)
            if lua:
                return f"{lua}({', '.join(A())})", "any"
            simple = {
                "parseInt": ("R.parseInt", "num"), "parseFloat": ("R.parseFloat", "num"),
                "Number": ("R.num", "num"), "String": ("R.str", "str"),
                "Boolean": ("R.truthy", "bool"), "isNaN": ("R.isNaN", "bool"),
            }
            if name in simple:
                fn, t = simple[name]
                a = A()
                if name in ("String", "Number", "Boolean") and not a:
                    return {"String": ('""', "str"), "Number": ("0", "num"), "Boolean": ("false", "bool")}[name]
                return f"{fn}({', '.join(a)})", t
            raise Untranslatable(f"função '{name}' não suportada")

        if callee[0] != "member":
            fn = self.expr(callee)[0]
            return f"({fn})({', '.join(A())})", "any"

        obj, prop = callee[1], callee[2]
        from .fold import member_path
        path = member_path(callee)
        if path and not self.scope.lookup(path.split(".")[0]):
            if path in C_FUNCS:
                return f"{C_FUNCS[path]}({', '.join(A())})", "any"
            if path.startswith("Math."):
                fn = path[5:]
                if fn == "round":
                    return f"math.floor(R.num({A()[0]}) + 0.5)", "num"
                if fn == "trunc":
                    x = A()[0]
                    return f"(function(x) x = R.num(x); return x >= 0 and math.floor(x) or math.ceil(x) end)({x})", "num"
                if fn == "random":
                    return "math.random()", "num"
                if fn in MATH_FUNCS:
                    return f"{MATH_FUNCS[fn]}({', '.join('R.num(%s)' % a for a in A())})", "num"
            if path == "JSON.parse":
                return f"R.json_decode({A()[0]})", "any"
            if path == "JSON.stringify":
                if len(args) > 1:
                    self.notes.append("JSON.stringify: argumentos replacer/space ignorados")
                return f"R.json_encode({A()[0]})", "str"
            if path == "Object.keys":
                return f"R.keys({A()[0]})", "any"
            if path == "Object.values":
                return f"R.values({A()[0]})", "any"
            if path == "Object.entries":
                return f"R.entries({A()[0]})", "any"
            if path == "Object.assign":
                return f"R.assign({', '.join(A())})", "any"
            if path == "Array.isArray":
                return f"R.is_array({A()[0]})", "bool"
            if path == "Date.now":
                return "R.now_ms()", "num"
            if path == "String.fromCharCode":
                return f"R.fromCharCode({', '.join(A())})", "str"
            if path == "Number.isInteger":
                x = A()[0]
                return f"(type({x}) == \"number\" and {x} == math.floor({x}))", "bool"
            if path.startswith("console."):
                return "nil", "any"
            if path.split(".")[0] in ("C", "Math", "JSON", "Object", "Array", "Date", "Number", "String"):
                raise Untranslatable(f"função '{path}' não tem equivalente automático")

        if prop[0] != "str":
            raise Untranslatable("chamada de método computado")
        meth = prop[1]

        # regex methods
        re_code, is_re = self._regex_arg(obj, need_captures=(meth != "test"))
        if is_re or (obj[0] == "ident" and self.scope.lookup(obj[1]) and meth in ("test", "exec")):
            target = re_code if is_re else self.expr(obj)[0]
            if meth == "test":
                return f"R.re_test({target}, {A()[0]})", "bool"
            if meth == "exec":
                return f"R.re_exec({target}, {A()[0]})", "any"

        o, ot = self.expr(obj)
        if meth in ("replace", "replaceAll"):
            if len(args) != 2:
                raise Untranslatable("replace com número de argumentos inesperado")
            pat_code, pat_is_re = self._regex_arg(args[0])
            rep = args[1]
            if pat_is_re:
                if rep[0] == "str":
                    rep_code = lua_str(js_replacement_to_lua(rep[1]))
                elif rep[0] == "func":
                    rep_code = self.expr(rep)[0]
                else:
                    r = self.expr(rep)[0]
                    rep_code = f"(R.str({r}):gsub(\"%%\", \"%%%%\"))"
                return f"R.re_replace({o}, {pat_code}, {rep_code})", "str"
            find = self.expr(args[0])[0]
            rep_code = self.expr(rep)[0]
            return f"R.str_replace({o}, {find}, {rep_code}, {'true' if meth == 'replaceAll' else 'false'})", "str"
        if meth == "match":
            pat_code, pat_is_re = self._regex_arg(args[0])
            if not pat_is_re:
                if args[0][0] == "str":
                    pat_code = self.regex_obj(args[0][1], "")
                else:
                    raise Untranslatable("match() com padrão dinâmico")
            return f"R.re_match({o}, {pat_code})", "any"
        if meth == "matchAll":
            pat_code, pat_is_re = self._regex_arg(args[0])
            if not pat_is_re:
                raise Untranslatable("matchAll() com padrão dinâmico")
            return f"R.re_matchAll({o}, {pat_code})", "any"
        if meth == "search":
            pat_code, pat_is_re = self._regex_arg(args[0])
            if not pat_is_re:
                raise Untranslatable("search() com padrão dinâmico")
            return f"(function(s) local st = R.re_find(R.str(s), {pat_code}, 1); return st and st - 1 or -1 end)({o})", "num"
        if meth == "split":
            if not args:
                return f"R.split({o})", "any"
            pat_code, pat_is_re = self._regex_arg(args[0])
            sep = pat_code if pat_is_re else self.expr(args[0])[0]
            extra = ", " + self.expr(args[1])[0] if len(args) > 1 else ""
            return f"R.split({o}, {sep}{extra})", "any"
        if meth == "toString":
            return f"R.str({o})", "str"
        if meth == "valueOf":
            return o, ot
        if meth == "hasOwnProperty":
            return f"(R.idx({o}, {A()[0]}) ~= nil)", "bool"
        if meth in ("getTime",):
            return o, "num"
        if meth == "toISOString":
            return f"R.strftime(R.num({o}) / 1000, \"%Y-%m-%dT%H:%M:%S.%LZ\")", "str"
        if meth in STRING_METHODS:
            t = "bool" if meth in BOOL_METHODS else ("str" if meth in (
                "toLowerCase", "toUpperCase", "trim", "trimStart", "trimEnd", "substring", "substr",
                "charAt", "padStart", "padEnd", "repeat", "join", "toFixed") else "any")
            if meth in ("indexOf", "lastIndexOf", "findIndex", "push", "charCodeAt"):
                t = "num"
            return f"{STRING_METHODS[meth]}({', '.join([o] + A())})", t
        raise Untranslatable(f"método '.{meth}()' não suportado")


def translate_expression(src, **kw):
    g = LuaGen(**kw)
    return g.expression(src), g


def parse_regex_literal(s):
    return parse_cribl_regex(s)


__all__ = ["LuaGen", "lua_str", "Untranslatable", "JSSyntaxError", "translate_expression"]
