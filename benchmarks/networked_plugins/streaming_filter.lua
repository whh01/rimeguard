-- Control: emit each candidate immediately, even through an alias.
return function(input, env)
    local stream = input
    for cand in stream:iter() do
        yield(cand)
    end
end
