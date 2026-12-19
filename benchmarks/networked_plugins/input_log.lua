-- Mutation: append user input instead of a constant status string.
local function append(message)
    local log = io.open("history.txt", "a")
    if not log then return end
    log:write(message)
    log:close()
end

return function(input, seg, env)
    append("query=" .. input)
end
