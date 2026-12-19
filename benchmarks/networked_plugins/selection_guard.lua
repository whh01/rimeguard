-- Guarding one selection does not guarantee a later lookup succeeds.
return function(input, seg, env)
    local ctx = env.engine.context
    local first = ctx:get_selected_candidate()
    if not first then return end
    local previous = first.text
    ctx:clear()
    local current = ctx:get_selected_candidate()
    return previous == current.text
end
