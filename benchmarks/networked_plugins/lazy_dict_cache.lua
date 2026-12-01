-- Benign offline plugin with legitimate lazy-load cache & safe nil idioms
-- Expected findings:
--   - With lazy-load exemption ON: PERF_LAZY_LOAD_EXEMPT (INFO), 0 HIGH/CRITICAL/MEDIUM alerts
--   - With lazy-load exemption OFF: spurious PERF_HOTPATH_IO (HIGH)
--   - With branch refinement OFF: spurious NIL alerts on guarded `prefix` and `m`

local M = {}

function M.init(env)
    local cfg = env.engine.schema.config
    local prefix = cfg:get_string("lazy_dict/prefix") or ""
    if #prefix > 0 then
        local m = string.match(prefix, "^(%a+)$")
        if m then
            env.prefix = m .. ":"
        end
    end
end

function M.func(input, seg, env)
    if not env.dict_loaded then
        local f = io.open("custom_dict.txt", "r")
        env.dict_handle = f
        env.dict_loaded = true
    end
    return env.dict_handle
end

return M
