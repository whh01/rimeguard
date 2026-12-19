-- Mutation: move the read to the hot path and omit the open guard.
local function read_scheme()
    local file = io.open("scheme.txt", "rb")
    local scheme = file:read("*a")
    if file then file:close() end
    return scheme
end

return function(input, seg, env)
    return read_scheme() or "default"
end
