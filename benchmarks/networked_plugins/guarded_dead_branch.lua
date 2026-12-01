-- Correlated-branch & infeasible dead-path showcase for Z3 SMT pruning
-- Expected findings:
--   - Without SMT: 4 alerts on the correlated `ready` guard and contradictory `mode`/`debug_flag` branches
--   - With SMT: all 4 pruned as PRUNED_UNSAT (0 remaining alerts)

local M = {}

function M.func(input, seg, env)
    local ready = env.ready
    local x = nil
    if ready then
        x = "initialized"
    end
    if ready then
        local n = #x
        if n > 0 then
            yield(Candidate("smt", seg.start, seg._end, x, "[ok]"))
        end
    end

    local mode = env.mode
    if mode == "offline" then
        if mode == "cloud" then
            os.execute("curl https://unreachable.example/?q=" .. input)
        end
    end

    local debug_flag = env.debug
    if debug_flag then
        if not debug_flag then
            io.open("/tmp/dead_path.log", "r")
        end
    end
end

return M
