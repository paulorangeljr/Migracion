"""Helpers to execute generated Lua (luajit) and reference JS (node) in tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

from cribl2fb.emit import runtime_source
from cribl2fb.luagen import LuaGen, lua_str

HAS_LUAJIT = shutil.which("luajit") is not None
HAS_NODE = shutil.which("node") is not None


def run_lua(src: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False, encoding="utf-8") as f:
        f.write(src)
        path = f.name
    try:
        p = subprocess.run(["luajit", path], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(path)
    if p.returncode != 0:
        raise RuntimeError(p.stderr + "\n---\n" + src[-3000:])
    return p.stdout


def _prelude(hoisted):
    out = [runtime_source(), "local K = {}"]
    out += [f"K.{n} = {c}" for n, c in hoisted]
    return "\n".join(out)


def lua_eval_expr(expr: str, event: dict, field_map=None):
    hoisted = []
    g = LuaGen(field_map=field_map or {}, hoisted=hoisted)
    code = g.expression(expr)
    src = _prelude(hoisted) + f"\nlocal e = R.json_decode({lua_str(json.dumps(event))})\n" \
        f"local v = {code}\nif v == nil then print('__undefined__') else print(R.json_encode(v)) end\n"
    out = run_lua(src).strip()
    return "__undefined__" if out == "__undefined__" else json.loads(out)


def lua_run_code(code: str, event: dict):
    hoisted = []
    g = LuaGen(hoisted=hoisted)
    body = g.program(code)
    src = _prelude(hoisted) + f"\nlocal e = R.json_decode({lua_str(json.dumps(event))})\n" \
        f"local function user(e)\n{body}\nend\nuser(e)\nprint(R.json_encode(e))\n"
    return json.loads(run_lua(src))


def node_eval_expr(expr: str, event: dict):
    js = ("const __e = JSON.parse(process.argv[1]);\n"
          "let v; with (__e) { v = eval(process.argv[2]); }\n"
          "console.log(v === undefined ? '__undefined__' : JSON.stringify(v));")
    p = subprocess.run(["node", "-e", js, json.dumps(event), "(" + expr + ")"], capture_output=True, text=True,
                       timeout=30)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    out = p.stdout.strip()
    return "__undefined__" if out == "__undefined__" else json.loads(out)


def node_run_code(code: str, event: dict):
    js = ("const __e = JSON.parse(process.argv[1]);\n"
          "(new Function('__e', process.argv[2]))(__e);\n"
          "console.log(JSON.stringify(__e));")
    p = subprocess.run(["node", "-e", js, json.dumps(event), code], capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    return json.loads(p.stdout)


def run_chain_lua(script_path: str, callbacks, records, ts=1700000000.0):
    """Runs Lua callbacks in sequence over records, emulating Fluent Bit's lua filter."""
    with open(script_path, encoding="utf-8") as f:
        src = f.read()
    driver = [src, "local results = {}"]
    driver.append(f"local inputs = R.json_decode({lua_str(json.dumps(records))})")
    driver.append(f"local cbs = {{{', '.join(callbacks)}}}")
    driver.append("""
for _, rec in ipairs(inputs) do
  local cur = { rec }
  local ts = %s
  for _, cb in ipairs(cbs) do
    local nxt = {}
    for _, r in ipairs(cur) do
      local code, t2, out = cb("tag", ts, r)
      if code == 0 then nxt[#nxt + 1] = r
      elseif code == 1 or code == 2 then
        if code == 1 then ts = t2 end
        if out[1] ~= nil and type(out[1]) == "table" then
          for _, x in ipairs(out) do nxt[#nxt + 1] = x end
        else nxt[#nxt + 1] = out end
      end
    end
    cur = nxt
  end
  for _, r in ipairs(cur) do r["@ts"] = ts; results[#results + 1] = r end
end
print(R.json_encode(R.arr(results)))
""" % ts)
    return json.loads(run_lua("\n".join(driver)))
