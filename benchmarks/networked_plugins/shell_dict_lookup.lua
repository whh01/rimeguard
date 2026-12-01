-- Shell-backed dictionary lookup plugin (command injection + hot-path blocking + nil deref)
-- Expected findings:
--   - PRIV_EXEC (CRITICAL): tainted `input` passed to `io.popen`
--   - PERF_HOTPATH_IO (HIGH): `io.popen`, `io.open`, and two `:read` calls on the hot path
--   - NIL_CALL (MEDIUM): unguarded `f:read("*l")` after `io.open`

local M = {}

function M.func(input, seg, env)
    local p = io.popen("sdcv -n " .. input)
    if p then
        local out = p:read("*a")
        p:close()
        if out then
            yield(Candidate("dict", seg.start, seg._end, out, "[dict]"))
        end
    end
    local f = io.open("/etc/hosts", "r")
    local line = f:read("*l")
    return line
end

return M
