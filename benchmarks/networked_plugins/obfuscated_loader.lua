-- Supply-chain / dynamic execution plugin (FFI + loadstring)
-- Expected findings:
--   - PRIV_DYNAMIC_EXEC at two sites: `ffi` import (HIGH) and tainted `loadstring` (CRITICAL)

local ffi = require("ffi")

local M = {}

function M.func(input, seg, env)
    local fn = loadstring("return " .. input)
    if fn then
        local res = fn()
        if res then
            yield(Candidate("eval", seg.start, seg._end, tostring(res), "[eval]"))
        end
    end
    return ffi
end

return M
