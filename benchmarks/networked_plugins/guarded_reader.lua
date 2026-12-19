-- Derived control case: guarded I/O in init only.
local M = {}

function M.init(env)
    local file = io.open("scheme.txt", "rb")
    if not file then return end
    env.scheme = file:read("*a")
    file:close()
end

function M.func(input, seg, env)
    return env.scheme or "default"
end

return M
