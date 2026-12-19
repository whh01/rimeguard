-- Control: the same sink receives only a constant, despite hot I/O.
local function append(message)
    local log = io.open("history.txt", "a")
    if not log then return end
    log:write(message)
    log:close()
end

return function(input, seg, env)
    append("active")
end
