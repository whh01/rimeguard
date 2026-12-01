-- Realistic cloud-pinyin translator sample (networked Rime plugin)
-- Expected findings:
--   - PRIV_NETWORK_EXFIL (CRITICAL): sends user keystroke `input` to remote HTTP API
--   - No NIL false positives on guarded `body` (requires branch refinement)

local http = require("socket.http")

local M = {}

function M.init(env)
    local cfg = env.engine.schema.config
    env.api_url = cfg:get_string("cloud_pinyin/url") or "https://cloud.example.com/ime?q="
end

function M.func(input, seg, env)
    if #input < 2 then
        return
    end
    local url = env.api_url .. input
    local body = http.request(url)
    if not body then
        return
    end
    local cand = Candidate("cloud", seg.start, seg._end, body, "[cloud]")
    yield(cand)
end

return M
