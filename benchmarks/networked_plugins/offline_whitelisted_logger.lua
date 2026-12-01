-- Benign offline plugin: whitelisted rime.log write in cold fini(env) + full nil guards
-- Expected findings:
--   - 0 alerts (OFFLINE_VERIFIED, cold-path I/O is NOT hot-path)

local M = {}

function M.init(env)
    env.counter = 0
end

function M.func(input, seg, env)
    env.counter = env.counter + 1
end

function M.fini(env)
    local f = io.open("rime.log", "a")
    if f then
        f:write("sessions closed\n")
        f:close()
    end
end

return M
