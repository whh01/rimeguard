-- Derived case: buffer at most three candidates before yielding.
return function(input, env)
    local prefix = {}
    for cand in input:iter() do
        table.insert(prefix, cand)
        if #prefix >= 3 then break end
    end
    for _, cand in ipairs(prefix) do yield(cand) end
    for cand in input:iter() do yield(cand) end
end
