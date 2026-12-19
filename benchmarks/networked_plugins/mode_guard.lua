-- Early return excludes one mode, but another still incurs hot I/O.
return function(input, seg, env)
    local mode = env.mode
    if mode == "disabled" then return end
    if mode == "disabled" then
        local dead = io.open("disabled.txt", "r")
        if dead then dead:close() end
    end
    if mode == "enabled" then
        local live = io.open("enabled.txt", "r")
        if live then live:close() end
    end
end
