-- Cross-file table-field exfiltration via require("net_helper")
-- Expected findings:
--   - PRIV_NETWORK_EXFIL (CRITICAL): `input` -> `req.query` -> `net_helper.send` -> `http.request`

local helper = require("net_helper")

local M = {}

function M.func(input, seg, env)
    local req = {}
    req.query = input
    helper.send(req)
end

return M
