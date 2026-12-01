-- Sample synthetic Rime Lua plugin demonstrating init/func lifecycle,
-- nil guards, short-circuit default, and hot-path patterns.

local M = {}

function M.init(env)
    env.cache = {}
    env.last_mtime = 0
end

function M.func(input, env)
    local ctx = env.engine and env.engine.context
    if not ctx then
        return
    end
    local text = ctx.input or ""
    for cand in input:iter() do
        if cand.text ~= "" and text ~= "" then
            yield(cand)
        end
    end
end

function M.fini(env)
    env.cache = nil
end

return M
