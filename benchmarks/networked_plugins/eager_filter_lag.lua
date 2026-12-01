-- Performance anti-pattern & unguarded nil dereference sample
-- Expected findings:
--   - PERF_FILTER_BUFFERING (HIGH): buffers all candidates from `input:iter()` before `yield`
--   - NIL_DEREF (MEDIUM): dereferences `cand.text` without checking `get_selected_candidate()`

local M = {}

function M.func(input, env)
    local ctx = env.engine.context
    local selected = ctx:get_selected_candidate()
    local selected_text = selected.text

    local buf = {}
    for cand in input:iter() do
        table.insert(buf, cand)
    end
    for _, cand in ipairs(buf) do
        if cand.text ~= selected_text then
            yield(cand)
        end
    end
end

return M
