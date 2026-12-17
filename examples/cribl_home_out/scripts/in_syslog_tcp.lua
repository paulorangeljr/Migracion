-- ===========================================================================
-- cribl2fb runtime: helpers that emulate JavaScript / Cribl semantics in Lua.
-- Generated automatically by cribl2fb. Do not edit by hand: re-run the
-- converter instead.
-- ===========================================================================
local R = {}
R.NULL = setmetatable({}, { __tostring = function() return "null" end })
R.ARRAY_MT = { __jsarray = true }

local function is_array(t)
  if type(t) ~= "table" then return false end
  if getmetatable(t) == R.ARRAY_MT then return true end
  local n = 0
  for k, _ in pairs(t) do
    if type(k) ~= "number" then return false end
    n = n + 1
  end
  return n > 0 and n == #t
end
R.is_array = is_array

function R.arr(t) return setmetatable(t or {}, R.ARRAY_MT) end

function R.truthy(v)
  if v == nil or v == false or v == R.NULL then return false end
  if v == "" or v == 0 then return false end
  if type(v) == "number" and v ~= v then return false end
  return true
end

function R.str(v)
  if v == nil then return "undefined" end
  if v == R.NULL then return "null" end
  local t = type(v)
  if t == "number" then
    if v ~= v then return "NaN" end
    if v == math.floor(v) and math.abs(v) < 1e15 then return string.format("%d", v) end
    return string.format("%.14g", v)
  elseif t == "boolean" then
    return v and "true" or "false"
  elseif t == "table" then
    if is_array(v) then
      local parts = {}
      for i = 1, #v do parts[i] = (v[i] == nil or v[i] == R.NULL) and "" or R.str(v[i]) end
      return table.concat(parts, ",")
    end
    return "[object Object]"
  end
  return tostring(v)
end

function R.num(v)
  if type(v) == "number" then return v end
  if v == nil then return 0 / 0 end
  if v == R.NULL or v == false then return 0 end
  if v == true then return 1 end
  if type(v) == "string" then
    local s = v:match("^%s*(.-)%s*$")
    if s == "" then return 0 end
    local n = tonumber(s)
    if n == nil then return 0 / 0 end
    return n
  end
  return 0 / 0
end

function R.parseInt(v, base)
  local s = R.str(v):match("^%s*([+-]?%w+)")
  if not s then return 0 / 0 end
  base = tonumber(base)
  if (base == nil or base == 16) and s:match("^[+-]?0[xX]") then
    local sign = s:sub(1, 1) == "-" and -1 or 1
    local n = tonumber(s:gsub("^[+-]?0[xX]", ""):match("^%x+") or "", 16)
    return n and sign * n or 0 / 0
  end
  base = base or 10
  local digits = s:match("^[+-]?%d+") or s
  if base ~= 10 then digits = s end
  local sign = 1
  if digits:sub(1, 1) == "-" then sign = -1; digits = digits:sub(2) elseif digits:sub(1, 1) == "+" then digits = digits:sub(2) end
  local acc, any = 0, false
  for ch in digits:gmatch(".") do
    local d = tonumber(ch, 36)
    if d == nil or d >= base then break end
    acc = acc * base + d
    any = true
  end
  if not any then return 0 / 0 end
  return sign * acc
end

function R.parseFloat(v)
  local s = R.str(v):match("^%s*([+-]?%d*%.?%d+[eE][+-]?%d+)") or R.str(v):match("^%s*([+-]?%d*%.?%d*)")
  local n = s and tonumber(s)
  if n == nil then return 0 / 0 end
  return n
end

function R.isNaN(v) local n = R.num(v); return n ~= n end

function R.typeof(v)
  if v == nil then return "undefined" end
  if v == R.NULL then return "object" end
  local t = type(v)
  if t == "table" then return "object" end
  if t == "function" then return "function" end
  return t
end

-- JS loose equality (==)
function R.eq(a, b)
  local na, nb = (a == nil or a == R.NULL), (b == nil or b == R.NULL)
  if na or nb then return na and nb end
  if type(a) == type(b) then return a == b end
  if type(a) == "boolean" then a = a and 1 or 0 end
  if type(b) == "boolean" then b = b and 1 or 0 end
  if type(a) == "number" or type(b) == "number" then
    return R.num(a) == R.num(b)
  end
  return R.str(a) == R.str(b)
end

function R.seq(a, b)
  if (a == nil) ~= (b == nil) then return false end
  return a == b
end

local function cmp_prep(a, b)
  if type(a) == "string" and type(b) == "string" then return a, b end
  return R.num(a), R.num(b)
end
function R.lt(a, b) a, b = cmp_prep(a, b); return a < b end
function R.le(a, b) a, b = cmp_prep(a, b); return a <= b end
function R.gt(a, b) a, b = cmp_prep(a, b); return a > b end
function R.ge(a, b) a, b = cmp_prep(a, b); return a >= b end

function R.add(a, b)
  if type(a) == "number" and type(b) == "number" then return a + b end
  if type(a) == "string" or type(b) == "string" or type(a) == "table" or type(b) == "table" then
    return R.str(a) .. R.str(b)
  end
  return R.num(a) + R.num(b)
end

function R.or_(a, b) if R.truthy(a) then return a end return b end
function R.and_(a, b) if not R.truthy(a) then return a end return b end
function R.coalesce(a, b) if a == nil or a == R.NULL then return b end return a end

-- property access with JS semantics (0-based arrays, .length)
function R.idx(o, k)
  if o == nil or o == R.NULL then return nil end
  local t = type(o)
  if t == "string" then
    if k == "length" then return #o end
    if type(k) == "number" then
      local c = o:sub(k + 1, k + 1)
      if c == "" then return nil end
      return c
    end
    return nil
  end
  if t ~= "table" then return nil end
  if type(k) == "number" and (is_array(o) or next(o) == nil) then return o[k + 1] end
  if k == "length" and is_array(o) then return #o end
  local v = o[k]
  if v == nil and type(k) == "number" then v = o[tostring(k)] end
  return v
end

function R.setidx(o, k, v)
  if type(o) ~= "table" then return v end
  if type(k) == "number" and (is_array(o) or next(o) == nil) then
    o[k + 1] = v
  else
    o[k] = v
  end
  return v
end

function R.len(o)
  if type(o) == "string" then return #o end
  if type(o) == "table" then return #o end
  return nil
end

-- dotted path helpers (eval "a.b.c")
function R.get_path(e, path)
  local cur = e
  for part in string.gmatch(path, "[^%.]+") do
    if type(cur) ~= "table" then return nil end
    cur = cur[part]
  end
  return cur
end

function R.set_path(e, path, v)
  local parts = {}
  for part in string.gmatch(path, "[^%.]+") do parts[#parts + 1] = part end
  local cur = e
  for i = 1, #parts - 1 do
    local p = parts[i]
    if type(cur[p]) ~= "table" then cur[p] = {} end
    cur = cur[p]
  end
  cur[parts[#parts]] = v
end

function R.del_path(e, path)
  local parts = {}
  for part in string.gmatch(path, "[^%.]+") do parts[#parts + 1] = part end
  local cur = e
  for i = 1, #parts - 1 do
    cur = cur[parts[i]]
    if type(cur) ~= "table" then return end
  end
  cur[parts[#parts]] = nil
end

-- wildcard field lists (Cribl "remove"/"keep": supports * and !negation)
local glob_cache = {}
local function glob_to_pat(g)
  local p = glob_cache[g]
  if p then return p end
  p = "^" .. g:gsub("[%^%$%(%)%%%.%[%]%+%-%?]", "%%%0"):gsub("%*", ".*") .. "$"
  glob_cache[g] = p
  return p
end
function R.glob(name, g) return string.match(name, glob_to_pat(g)) ~= nil end

function R.matches_any(name, globs)
  local hit = false
  for _, g in ipairs(globs) do
    if g:sub(1, 1) == "!" then
      if R.glob(name, g:sub(2)) then return false end
    elseif R.glob(name, g) then
      hit = true
    end
  end
  return hit
end

function R.remove_fields(e, remove, keep)
  local victims = {}
  for k, _ in pairs(e) do
    if type(k) == "string" and R.matches_any(k, remove) and not (keep and R.matches_any(k, keep)) then
      victims[#victims + 1] = k
    end
  end
  for _, k in ipairs(victims) do e[k] = nil end
  -- dotted (nested) names
  for _, g in ipairs(remove) do
    if g:find("%.") and not g:find("%*") then R.del_path(e, g) end
  end
end

function R.pick_fields(e, globs)
  local out = {}
  for k, v in pairs(e) do
    if type(k) == "string" and R.matches_any(k, globs) then out[k] = v end
  end
  return out
end

function R.keys(o)
  local out = R.arr({})
  if type(o) ~= "table" then return out end
  if is_array(o) then
    for i = 1, #o do out[i] = R.str(i - 1) end
    return out
  end
  for k, _ in pairs(o) do out[#out + 1] = k end
  table.sort(out, function(a, b) return tostring(a) < tostring(b) end)
  return out
end

function R.values(o)
  local out = R.arr({})
  for _, k in ipairs(R.keys(o)) do out[#out + 1] = R.idx(o, tonumber(k) or k) end
  return out
end

function R.entries(o)
  local out = R.arr({})
  for _, k in ipairs(R.keys(o)) do out[#out + 1] = R.arr({ k, o[k] }) end
  return out
end

function R.assign(dst, ...)
  for _, src in ipairs({ ... }) do
    if type(src) == "table" then for k, v in pairs(src) do dst[k] = v end end
  end
  return dst
end

function R.clone(v)
  if type(v) ~= "table" or v == R.NULL then return v end
  local out = {}
  for k, x in pairs(v) do out[k] = R.clone(x) end
  return setmetatable(out, getmetatable(v))
end

function R.iter(o)
  -- for...of
  if type(o) == "string" then
    local t = {}
    for c in o:gmatch(".") do t[#t + 1] = c end
    return ipairs(t)
  end
  if type(o) ~= "table" then return ipairs({}) end
  return ipairs(o)
end

function R.iter_keys(o)
  local ks = R.keys(o)
  local i = 0
  return function()
    i = i + 1
    return ks[i]
  end
end

-- ---------------------------------------------------------------- strings
function R.lower(s) return R.str(s):lower() end
function R.upper(s) return R.str(s):upper() end
function R.trim(s) return (R.str(s):gsub("^%s+", ""):gsub("%s+$", "")) end
function R.trimStart(s) return (R.str(s):gsub("^%s+", "")) end
function R.trimEnd(s) return (R.str(s):gsub("%s+$", "")) end

function R.includes(o, x, from)
  if type(o) == "table" then
    for i = (from or 0) + 1, #o do if o[i] == x then return true end end
    return false
  end
  if o == nil then return false end
  return string.find(R.str(o), R.str(x), (from or 0) + 1, true) ~= nil
end

function R.indexOf(o, x, from)
  if type(o) == "table" then
    for i = (from or 0) + 1, #o do if o[i] == x then return i - 1 end end
    return -1
  end
  local p = string.find(R.str(o), R.str(x), (from or 0) + 1, true)
  return p and (p - 1) or -1
end

function R.lastIndexOf(o, x)
  if type(o) == "table" then
    for i = #o, 1, -1 do if o[i] == x then return i - 1 end end
    return -1
  end
  local s, sub, last = R.str(o), R.str(x), -1
  local p = string.find(s, sub, 1, true)
  while p do last = p - 1; p = string.find(s, sub, p + 1, true) end
  return last
end

function R.startsWith(s, x, pos)
  if s == nil then return false end
  s = R.str(s); x = R.str(x); pos = pos or 0
  return s:sub(pos + 1, pos + #x) == x
end

function R.endsWith(s, x)
  if s == nil then return false end
  s = R.str(s); x = R.str(x)
  return x == "" or s:sub(-#x) == x
end

local function norm_index(i, len, default)
  if i == nil then return default end
  i = math.floor(R.num(i))
  if i ~= i then return 0 end
  if i < 0 then i = len + i; if i < 0 then i = 0 end end
  if i > len then i = len end
  return i
end

function R.slice(o, a, b)
  if type(o) == "table" then
    local len = #o
    a = norm_index(a, len, 0); b = norm_index(b, len, len)
    local out = R.arr({})
    for i = a + 1, b do out[#out + 1] = o[i] end
    return out
  end
  local s = R.str(o)
  local len = #s
  a = norm_index(a, len, 0); b = norm_index(b, len, len)
  if b <= a then return "" end
  return s:sub(a + 1, b)
end

function R.substring(s, a, b)
  s = R.str(s)
  local len = #s
  a = math.max(0, math.min(len, math.floor(R.num(a or 0))))
  b = (b == nil) and len or math.max(0, math.min(len, math.floor(R.num(b))))
  if a > b then a, b = b, a end
  return s:sub(a + 1, b)
end

function R.substr(s, a, n)
  s = R.str(s)
  local len = #s
  a = norm_index(a, len, 0)
  n = (n == nil) and (len - a) or math.floor(R.num(n))
  if n <= 0 then return "" end
  return s:sub(a + 1, a + n)
end

function R.charAt(s, i) return R.str(s):sub((i or 0) + 1, (i or 0) + 1) end
function R.charCodeAt(s, i) local b = R.str(s):byte((i or 0) + 1); return b or 0 / 0 end
function R.fromCharCode(...) local t = {}; for i, c in ipairs({ ... }) do t[i] = string.char(c) end; return table.concat(t) end
function R.repeat_(s, n) return string.rep(R.str(s), n) end

function R.padStart(s, n, p)
  s = R.str(s); p = p and R.str(p) or " "
  while #s < n do s = p .. s end
  return s:sub(-n)
end

function R.padEnd(s, n, p)
  s = R.str(s); p = p and R.str(p) or " "
  while #s < n do s = s .. p end
  return s:sub(1, n)
end

function R.toFixed(x, d)
  return string.format("%." .. (d or 0) .. "f", R.num(x))
end

function R.concat(o, ...)
  if type(o) == "table" then
    local out = R.arr({})
    for i = 1, #o do out[#out + 1] = o[i] end
    for _, x in ipairs({ ... }) do
      if type(x) == "table" and is_array(x) then
        for i = 1, #x do out[#out + 1] = x[i] end
      else
        out[#out + 1] = x
      end
    end
    return out
  end
  local s = R.str(o)
  for _, x in ipairs({ ... }) do s = s .. R.str(x) end
  return s
end

function R.join(t, sep)
  if type(t) ~= "table" then return "" end
  local parts = {}
  for i = 1, #t do parts[i] = (t[i] == nil or t[i] == R.NULL) and "" or R.str(t[i]) end
  return table.concat(parts, sep == nil and "," or R.str(sep))
end

function R.push(t, ...)
  for _, v in ipairs({ ... }) do t[#t + 1] = v end
  return #t
end

function R.pop(t) local v = t[#t]; t[#t] = nil; return v end
function R.shift(t) return table.remove(t, 1) end
function R.unshift(t, v) table.insert(t, 1, v); return #t end
function R.reverse(t)
  local n = #t
  for i = 1, math.floor(n / 2) do t[i], t[n - i + 1] = t[n - i + 1], t[i] end
  return t
end

function R.sort(t, f)
  if f then
    table.sort(t, function(a, b) return R.num(f(a, b)) < 0 end)
  else
    table.sort(t, function(a, b) return R.str(a) < R.str(b) end)
  end
  return t
end

function R.map(t, f) local o = R.arr({}); for i = 1, #t do o[i] = f(t[i], i - 1) end; return o end
function R.filter(t, f) local o = R.arr({}); for i = 1, #t do if R.truthy(f(t[i], i - 1)) then o[#o + 1] = t[i] end end; return o end
function R.forEach(t, f) for i = 1, #t do f(t[i], i - 1) end end
function R.find(t, f) for i = 1, #t do if R.truthy(f(t[i], i - 1)) then return t[i] end end end
function R.findIndex(t, f) for i = 1, #t do if R.truthy(f(t[i], i - 1)) then return i - 1 end end return -1 end
function R.some(t, f) for i = 1, #t do if R.truthy(f(t[i], i - 1)) then return true end end return false end
function R.every(t, f) for i = 1, #t do if not R.truthy(f(t[i], i - 1)) then return false end end return true end
function R.reduce(t, f, init)
  local acc, start = init, 1
  if acc == nil then acc = t[1]; start = 2 end
  for i = start, #t do acc = f(acc, t[i], i - 1) end
  return acc
end

-- ------------------------------------------------------------- regexes
-- A regex object: { pats = {lua patterns...}, g = bool, names = {...} }
local function re_find(s, re, init)
  local best_s, best_e, best_caps
  for _, p in ipairs(re.pats) do
    local res = { string.find(s, p, init) }
    if res[1] and (best_s == nil or res[1] < best_s) then
      best_s, best_e = res[1], res[2]
      best_caps = { select(3, unpack(res)) }
    end
  end
  return best_s, best_e, best_caps
end
R.re_find = re_find

function R.re_test(re, s)
  if s == nil then s = "undefined" end
  return (re_find(R.str(s), re, 1)) ~= nil
end

local function build_match(s, st, en, caps, re)
  local m = R.arr({ s:sub(st, en) })
  local groups = nil
  for i, c in ipairs(caps or {}) do
    if c == "" and false then c = nil end
    m[i + 1] = c
    local name = re.names and re.names[i]
    if name then groups = groups or {}; groups[name] = c end
  end
  m.index = st - 1
  m.groups = groups
  return m
end

function R.re_match(s, re)
  if s == nil then return R.NULL end
  s = R.str(s)
  if re.g then
    local out, init = R.arr({}), 1
    while init <= #s + 1 do
      local st, en = re_find(s, re, init)
      if not st then break end
      out[#out + 1] = s:sub(st, en)
      init = (en >= st) and (en + 1) or (st + 1)
    end
    if #out == 0 then return R.NULL end
    return out
  end
  local st, en, caps = re_find(s, re, 1)
  if not st then return R.NULL end
  return build_match(s, st, en, caps, re)
end
R.re_exec = function(re, s) return R.re_match(s, { pats = re.pats, names = re.names }) end

function R.re_matchAll(s, re)
  local out, init = R.arr({}), 1
  s = R.str(s)
  while init <= #s + 1 do
    local st, en, caps = re_find(s, re, init)
    if not st then break end
    out[#out + 1] = build_match(s, st, en, caps, re)
    init = (en >= st) and (en + 1) or (st + 1)
  end
  return out
end

-- rep: string (already in Lua %N form) or function(match, g1, g2, ...)
function R.re_replace(s, re, rep)
  if s == nil then return nil end
  s = R.str(s)
  local out, init, done = {}, 1, false
  while init <= #s + 1 and not done do
    local st, en, caps = re_find(s, re, init)
    if not st then break end
    out[#out + 1] = s:sub(init, st - 1)
    local whole = s:sub(st, en)
    if type(rep) == "function" then
      local args = { whole }
      for i, c in ipairs(caps) do args[i + 1] = c end
      out[#out + 1] = R.str(rep(unpack(args)))
    else
      local r = rep:gsub("%%(%d)", function(d)
        d = tonumber(d)
        if d == 0 then return whole end
        return caps[d] or ""
      end):gsub("%%%%", "%%")
      out[#out + 1] = r
    end
    if en >= st then init = en + 1 else out[#out + 1] = s:sub(st, st); init = st + 1 end
    if not re.g then done = true end
  end
  out[#out + 1] = s:sub(init)
  return table.concat(out)
end

function R.str_replace(s, find, rep, all)
  if s == nil then return nil end
  s = R.str(s); find = R.str(find)
  local out, init = {}, 1
  while true do
    local st, en = string.find(s, find, init, true)
    if not st then break end
    out[#out + 1] = s:sub(init, st - 1)
    if type(rep) == "function" then out[#out + 1] = R.str(rep(find)) else out[#out + 1] = R.str(rep) end
    init = en + 1
    if not all or find == "" then break end
  end
  out[#out + 1] = s:sub(init)
  return table.concat(out)
end

function R.replace(s, pat, rep, all)
  if type(pat) == "table" then return R.re_replace(s, pat, rep) end
  return R.str_replace(s, pat, rep, all)
end

function R.split(s, sep, limit)
  local out = R.arr({})
  if s == nil then return out end
  s = R.str(s)
  if sep == nil then out[1] = s; return out end
  if type(sep) == "table" then
    local init = 1
    while init <= #s do
      local st, en = re_find(s, sep, init)
      if not st or en < st then break end
      out[#out + 1] = s:sub(init, st - 1)
      init = en + 1
    end
    out[#out + 1] = s:sub(init)
  elseif sep == "" then
    for c in s:gmatch(".") do out[#out + 1] = c end
  else
    local init = 1
    while true do
      local st, en = string.find(s, sep, init, true)
      if not st then break end
      out[#out + 1] = s:sub(init, st - 1)
      init = en + 1
    end
    out[#out + 1] = s:sub(init)
  end
  if limit then for i = #out, limit + 1, -1 do out[i] = nil end end
  return out
end

-- ------------------------------------------------------------------ JSON
local function json_escape(s)
  return (s:gsub('[%c"\\]', function(c)
    local map = { ['"'] = '\\"', ["\\"] = "\\\\", ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t", ["\b"] = "\\b", ["\f"] = "\\f" }
    return map[c] or string.format("\\u%04x", c:byte())
  end))
end

function R.json_encode(v)
  local t = type(v)
  if v == nil or v == R.NULL then return "null" end
  if t == "boolean" then return v and "true" or "false" end
  if t == "number" then
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    return R.str(v)
  end
  if t == "string" then return '"' .. json_escape(v) .. '"' end
  if t == "table" then
    local parts = {}
    if is_array(v) then
      for i = 1, #v do parts[i] = R.json_encode(v[i]) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    local keys = {}
    for k, _ in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
    for _, k in ipairs(keys) do
      if type(v[k]) ~= "function" then
        parts[#parts + 1] = '"' .. json_escape(tostring(k)) .. '":' .. R.json_encode(v[k])
      end
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  return "null"
end

function R.json_decode(s)
  s = R.str(s)
  local pos = 1
  local function ws() pos = s:find("[^ \t\r\n]", pos) or (#s + 1) end
  local function err(m) error("JSON.parse: " .. m .. " at " .. pos) end
  local val
  local function str()
    local out = {}
    pos = pos + 1
    while true do
      local c = s:sub(pos, pos)
      if c == "" then err("unterminated string") end
      if c == '"' then pos = pos + 1; break end
      if c == "\\" then
        local e = s:sub(pos + 1, pos + 1)
        local map = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t" }
        if e == "u" then
          local cp = tonumber(s:sub(pos + 2, pos + 5), 16)
          if cp < 0x80 then out[#out + 1] = string.char(cp)
          elseif cp < 0x800 then out[#out + 1] = string.char(0xC0 + math.floor(cp / 64), 0x80 + cp % 64)
          else out[#out + 1] = string.char(0xE0 + math.floor(cp / 4096), 0x80 + math.floor(cp / 64) % 64, 0x80 + cp % 64) end
          pos = pos + 6
        else
          out[#out + 1] = map[e] or e
          pos = pos + 2
        end
      else
        local j = s:find('["\\]', pos)
        if not j then err("unterminated string") end
        out[#out + 1] = s:sub(pos, j - 1)
        pos = j
      end
    end
    return table.concat(out)
  end
  function val()
    ws()
    local c = s:sub(pos, pos)
    if c == "{" then
      local o = {}
      pos = pos + 1; ws()
      if s:sub(pos, pos) == "}" then pos = pos + 1; return o end
      while true do
        ws()
        if s:sub(pos, pos) ~= '"' then err("expected key") end
        local k = str(); ws()
        if s:sub(pos, pos) ~= ":" then err("expected ':'") end
        pos = pos + 1
        o[k] = val(); ws()
        local d = s:sub(pos, pos); pos = pos + 1
        if d == "}" then return o end
        if d ~= "," then err("expected ',' or '}'") end
      end
    elseif c == "[" then
      local a = R.arr({})
      pos = pos + 1; ws()
      if s:sub(pos, pos) == "]" then pos = pos + 1; return a end
      while true do
        a[#a + 1] = val(); ws()
        local d = s:sub(pos, pos); pos = pos + 1
        if d == "]" then return a end
        if d ~= "," then err("expected ',' or ']'") end
      end
    elseif c == '"' then
      return str()
    elseif s:sub(pos, pos + 3) == "true" then pos = pos + 4; return true
    elseif s:sub(pos, pos + 4) == "false" then pos = pos + 5; return false
    elseif s:sub(pos, pos + 3) == "null" then pos = pos + 4; return R.NULL
    else
      local num = s:match("^-?%d+%.?%d*[eE]?[+-]?%d*", pos)
      if not num or num == "" then err("unexpected character") end
      pos = pos + #num
      return tonumber(num)
    end
  end
  local ok, res = pcall(function()
    local v = val(); ws()
    if pos <= #s then err("trailing data") end
    return v
  end)
  if not ok then error(res, 0) end
  return res
end

-- try JSON.parse; returns nil on failure (used by the serde/parser function)
function R.try_json(s)
  local ok, v = pcall(R.json_decode, s)
  if ok then return v end
  return nil
end

-- --------------------------------------------------------- kvp / csv
function R.parse_kvp(s, clean)
  local out = {}
  s = R.str(s)
  for k, v in s:gmatch('([%w_%.%-]+)%s*=%s*("[^"]*"?)') do out[k] = v:gsub('^"', ""):gsub('"$', "") end
  for k, v in s:gmatch('([%w_%.%-]+)%s*=%s*([^%s"][^%s,;]*)') do if out[k] == nil then out[k] = v end end
  for k, v in s:gmatch('([%w_%.%-]+)%s*=%s*$') do if out[k] == nil then out[k] = "" end end
  return out
end

function R.split_delim(s, delim, quote)
  delim = delim or ","
  quote = quote or '"'
  local out, cur, inq, i = R.arr({}), {}, false, 1
  s = R.str(s)
  while i <= #s do
    local c = s:sub(i, i)
    if inq then
      if c == quote then
        if s:sub(i + 1, i + 1) == quote then cur[#cur + 1] = quote; i = i + 1 else inq = false end
      else
        cur[#cur + 1] = c
      end
    elseif c == quote then
      inq = true
    elseif s:sub(i, i + #delim - 1) == delim then
      out[#out + 1] = table.concat(cur); cur = {}
      i = i + #delim - 1
    else
      cur[#cur + 1] = c
    end
    i = i + 1
  end
  out[#out + 1] = table.concat(cur)
  return out
end

function R.csv_quote(v, delim)
  local s = (v == nil or v == R.NULL) and "" or R.str(v)
  if s:find('[' .. (delim or ",") .. '"\n\r]') then s = '"' .. s:gsub('"', '""') .. '"' end
  return s
end

function R.kvp_value(v)
  local s = (v == nil or v == R.NULL) and "" or (type(v) == "table" and R.json_encode(v) or R.str(v))
  if s:find('[%s"=]') or s == "" then s = '"' .. s:gsub('"', '\\"') .. '"' end
  return s
end

-- ------------------------------------------------------------ misc
function R.flatten(o, prefix, delim, depth, out)
  out = out or {}
  delim = delim or "_"
  for k, v in pairs(o) do
    local key = prefix and (prefix .. delim .. tostring(type(k) == "number" and k - 1 or k)) or tostring(k)
    if type(v) == "table" and v ~= R.NULL and (depth == nil or depth > 1) and next(v) ~= nil then
      R.flatten(v, key, delim, depth and depth - 1, out)
    else
      out[key] = v
    end
  end
  return out
end

function R.numerify(v)
  if type(v) == "string" then
    local n = tonumber(v)
    if n and v:match("^%s*[+-]?%d") and not v:match("^0%d") then return n end
  end
  return v
end

function R.now_ms()
  if R._now then return R._now end
  return os.time() * 1000
end

function R.strftime(t, fmt, utc)
  t = R.num(t)
  if t > 1e11 then t = t / 1000 end
  fmt = fmt:gsub("%%L", string.format("%03d", math.floor((t % 1) * 1000)))
  return os.date(((utc == false) and "" or "!") .. fmt, math.floor(t))
end

local b64chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
function R.b64encode(s)
  s = R.str(s)
  return ((s:gsub(".", function(x)
    local r, b = "", x:byte()
    for i = 8, 1, -1 do r = r .. (b % 2 ^ i - b % 2 ^ (i - 1) > 0 and "1" or "0") end
    return r
  end) .. "0000"):gsub("%d%d%d?%d?%d?%d?", function(x)
    if #x < 6 then return "" end
    local c = 0
    for i = 1, 6 do c = c + (x:sub(i, i) == "1" and 2 ^ (6 - i) or 0) end
    return b64chars:sub(c + 1, c + 1)
  end) .. ({ "", "==", "=" })[#s % 3 + 1])
end

function R.b64decode(s)
  s = R.str(s):gsub("[^" .. b64chars .. "=]", "")
  return (s:gsub(".", function(x)
    if x == "=" then return "" end
    local r, f = "", (b64chars:find(x, 1, true) - 1)
    for i = 6, 1, -1 do r = r .. (f % 2 ^ i - f % 2 ^ (i - 1) > 0 and "1" or "0") end
    return r
  end):gsub("%d%d%d?%d?%d?%d?%d?%d?", function(x)
    if #x ~= 8 then return "" end
    local c = 0
    for i = 1, 8 do c = c + (x:sub(i, i) == "1" and 2 ^ (8 - i) or 0) end
    return string.char(c)
  end))
end

local function ip4_to_num(ip)
  local a, b, c, d = R.str(ip):match("^(%d+)%.(%d+)%.(%d+)%.(%d+)$")
  if not a then return nil end
  return ((tonumber(a) * 256 + tonumber(b)) * 256 + tonumber(c)) * 256 + tonumber(d)
end

function R.cidr_match(cidr, ip)
  local net, bits = R.str(cidr):match("^([%d%.]+)/(%d+)$")
  if not net then net, bits = R.str(cidr), 32 end
  local n, i = ip4_to_num(net), ip4_to_num(ip)
  if not n or not i then return false end
  local size = 2 ^ (32 - tonumber(bits))
  return math.floor(n / size) == math.floor(i / size)
end

function R.is_private_ip(ip)
  return R.cidr_match("10.0.0.0/8", ip) or R.cidr_match("172.16.0.0/12", ip) or R.cidr_match("192.168.0.0/16", ip)
end

R._errs = {}
function R.err(where, msg)
  local n = (R._errs[where] or 0) + 1
  R._errs[where] = n
  if n <= 5 then
    io.stderr:write("[cribl2fb] erro em '" .. where .. "': " .. tostring(msg) .. "\n")
  end
end

local MONTHS = { jan = 1, feb = 2, mar = 3, apr = 4, may = 5, jun = 6, jul = 7, aug = 8, sep = 9, oct = 10, nov = 11, dec = 12 }
local function utc_time(y, mo, d, h, mi, s)
  -- days from civil (Howard Hinnant), avoids os.time() local timezone issues
  y = (mo <= 2) and (y - 1) or y
  local era = math.floor(y / 400)
  local yoe = y - era * 400
  local mp = (mo + 9) % 12
  local doy = math.floor((153 * mp + 2) / 5) + d - 1
  local doe = yoe * 365 + math.floor(yoe / 4) - math.floor(yoe / 100) + doy
  local days = era * 146097 + doe - 719468
  return days * 86400 + h * 3600 + mi * 60 + s
end
R.utc_time = utc_time

function R.auto_ts(s)
  if s == nil then return nil end
  s = R.str(s)
  local y, mo, d, h, mi, sec, frac, tz = s:match("(%d%d%d%d)%-(%d%d)%-(%d%d)[T ](%d%d):(%d%d):(%d%d)([%.,]?%d*)([Zz+%-]?[%d:]*)")
  if y then
    local t = utc_time(tonumber(y), tonumber(mo), tonumber(d), tonumber(h), tonumber(mi), tonumber(sec))
    if frac and #frac > 1 then t = t + tonumber("0." .. frac:sub(2)) end
    local sign, th, tm = tz:match("^([+-])(%d%d):?(%d%d)$")
    if sign then
      local off = tonumber(th) * 3600 + tonumber(tm) * 60
      t = (sign == "+") and (t - off) or (t + off)
    end
    return t
  end
  local mon, dd, hh, mm, ss = s:match("(%a%a%a) +(%d%d?) (%d%d):(%d%d):(%d%d)")
  if mon and MONTHS[mon:lower()] then
    local now = os.date("!*t")
    return utc_time(now.year, MONTHS[mon:lower()], tonumber(dd), tonumber(hh), tonumber(mm), tonumber(ss))
  end
  local ep = s:match("^%s*(%d%d%d%d%d%d%d%d%d%d)[%.%d]*%s*$") and tonumber(s)
  if ep then return ep end
  local ms = s:match("^%s*(%d%d%d%d%d%d%d%d%d%d%d%d%d)%s*$")
  if ms then return tonumber(ms) / 1000 end
  return nil
end

function R.unsupported(what)
  error("cribl2fb: não suportado em runtime: " .. what, 0)
end

-- lookups: CSV loaded once per Lua state
R._lookups = {}
function R.load_lookup(path)
  local cached = R._lookups[path]
  if cached then return cached end
  local f = io.open(path, "r")
  local rows = {}
  if not f then
    io.stderr:write("[cribl2fb] lookup não encontrado: " .. path .. "\n")
    R._lookups[path] = rows
    return rows
  end
  local header
  for line in f:lines() do
    line = line:gsub("\r$", "")
    if line ~= "" then
      local cols = R.split_delim(line, ",")
      if not header then header = cols else
        local row = {}
        for i, h in ipairs(header) do row[h] = cols[i] end
        rows[#rows + 1] = row
      end
    end
  end
  f:close()
  R._lookups[path] = rows
  return rows
end

function R.lookup(path, in_fields, e, ignore_case, mode)
  local rows = R.load_lookup(path)
  for _, row in ipairs(rows) do
    local ok = true
    for _, m in ipairs(in_fields) do
      local a, b = R.str(R.get_path(e, m[1]) or ""), row[m[2]] or ""
      if mode == "cidr" then
        if not R.cidr_match(b, a) then ok = false; break end
      else
        if ignore_case then a, b = a:lower(), b:lower() end
        if a ~= b then ok = false; break end
      end
    end
    if ok then return row end
  end
  return nil
end

-- final cleanup: Cribl drops internal fields (__*) at the destination
function R.drop_internal(e, keep)
  local victims = {}
  for k, _ in pairs(e) do
    if type(k) == "string" and k:sub(1, 2) == "__" and k ~= keep then victims[#victims + 1] = k end
  end
  for _, k in ipairs(victims) do e[k] = nil end
end

-- Fluent Bit record entry point helpers
function R.begin(e, ts)
  e["_time"] = ts
  return ts
end

function R.finish(e, ts)
  local t = e["_time"]
  e["_time"] = nil
  if type(t) == "number" and t ~= ts then return 1, t, e end
  if type(t) == "string" and tonumber(t) and tonumber(t) ~= ts then return 1, tonumber(t), e end
  return 2, ts, e
end
-- ============================== end of runtime ==============================


local DROP = {}
local K = {}
local S = {}

K.RE_1 = { pats = {"Accepted password", "Accepted publickey"}, g = false, names = {}, src = "/Accepted (password|publickey)/" }
K.RE_2 = { pats = {"audit"}, g = false, names = {}, src = "/audit/" }

-- [1] syslog: campos Cribl
S[1] = function(e)
  local pri = tonumber(e["pri"])
  if pri then
    local fac = {"kern","user","mail","daemon","auth","syslog","lpr","news","uucp","cron","authpriv","ftp","ntp","security","console","solaris-cron","local0","local1","local2","local3","local4","local5","local6","local7"}
    local sev = {"emerg","alert","crit","error","warn","notice","info","debug"}
    e["facility"] = math.floor(pri / 8); e["severity"] = pri % 8
    e["facilityName"] = fac[e["facility"] + 1]; e["severityName"] = sev[e["severity"] + 1]
  end
  e["pri"] = nil
  for _, k in ipairs({"procid", "msgid", "structuredData"}) do if e[k] == "-" then e[k] = nil end end
  if e["message"] == nil then e["message"] = e["log"] end
  local t = R.auto_ts(e["timestamp"]); if t then e["_time"] = t end
  e["timestamp"] = nil
end

-- [2] input in_syslog: seleção de rota
S[2] = function(e)
  if R.eq(e["appname"], "sshd") then
    e["__cribl_route"] = "r_auth"
  else
    e["__cribl_route"] = "r_syslog"
  end
end

-- [3] syslog_auth #2 code
S[3] = function(e)
  if R.eq(e["__cribl_route"], "r_auth") then
    local ok_, err_ = pcall(function()
        local v_msg = R.or_(e["message"], "")
        if R.startsWith(v_msg, "Failed password") then
          e["auth_result"] = "failure"
          e["risk"] = ((e["user"] == "root") and 10 or 5)
        elseif R.re_test(K.RE_1, v_msg) then
          e["auth_result"] = "success"
          e["risk"] = 0
        else
          e["auth_result"] = "other"
        end
        local v_tags = R.arr({})
        for _, v_w in R.iter(R.split(v_msg, " ")) do
          if ((R.idx(v_w, "length") > 3) and (v_w == R.upper(v_w))) then
            local __t1 = R.push(v_tags, v_w)
          end
        end
        if R.truthy(R.idx(v_tags, "length")) then
          e["tags"] = R.join(v_tags, ",")
        end
        e["host_lc"] = R.lower(R.or_(e["host"], ""))
        e["procid"] = nil
    end)
    if not ok_ then R.err("syslog_auth #2 code", err_) end
  end
end

-- [4] syslog_auth #3 eval
S[4] = function(e)
  if (R.eq(e["__cribl_route"], "r_auth") and R.eq(e["auth_result"], "failure")) then
    e["alert"] = (R.ge(e["risk"], 10) and "critical" or "warning")
  end
end

-- [5] syslog_common #1 drop (drop debug)
S[5] = function(e)
  if (R.eq(e["__cribl_route"], "r_syslog") and R.ge(e["severity"], 7)) then
    return DROP
  end
end

-- [6] syslog_common #3 sampling
S[6] = function(e)
  if R.eq(e["__cribl_route"], "r_syslog") then
    if (R.eq(e["appname"], "kernel") and R.re_test(K.RE_2, e["message"])) then if math.random(10) ~= 1 then return DROP end
    end
  end
end

-- [7] syslog_common #4 eval
S[7] = function(e)
  if R.eq(e["__cribl_route"], "r_syslog") then
    e["sourcetype"] = ("syslog:" .. R.str(R.or_(e["appname"], "unknown")))
    e["_time"] = e["_time"]
  end
end

-- [8] remove campos internos (__*)
S[8] = function(e)
  R.drop_internal(e, nil)
end

function cb_1(tag, ts, e)
  ts = R.begin(e, ts)
  local ok, r
  ok, r = pcall(S[1], e)  -- syslog: campos Cribl
  if not ok then R.err("syslog: campos Cribl", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[2], e)  -- input in_syslog: seleção de rota
  if not ok then R.err("input in_syslog: sele\195\167\195\163o de rota", r) elseif r == DROP then return -1, 0, 0 end
  return R.finish(e, ts)
end
function cb_2(tag, ts, e)
  ts = R.begin(e, ts)
  local ok, r
  ok, r = pcall(S[3], e)  -- syslog_auth #2 code
  if not ok then R.err("syslog_auth #2 code", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[4], e)  -- syslog_auth #3 eval
  if not ok then R.err("syslog_auth #3 eval", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[5], e)  -- syslog_common #1 drop (drop debug)
  if not ok then R.err("syslog_common #1 drop (drop debug)", r) elseif r == DROP then return -1, 0, 0 end
  return R.finish(e, ts)
end
function cb_3(tag, ts, e)
  ts = R.begin(e, ts)
  local ok, r
  ok, r = pcall(S[6], e)  -- syslog_common #3 sampling
  if not ok then R.err("syslog_common #3 sampling", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[7], e)  -- syslog_common #4 eval
  if not ok then R.err("syslog_common #4 eval", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[8], e)  -- remove campos internos (__*)
  if not ok then R.err("remove campos internos (__*)", r) elseif r == DROP then return -1, 0, 0 end
  return R.finish(e, ts)
end
