"""Rime plugin lifecycle harness generator (synthetic_main CFG)."""

from __future__ import annotations

from collections.abc import Iterator

from rimeguard.frontend.ir import (
    BasicBlock,
    Branch,
    Call,
    Exit,
    FuncRef,
    GetField,
    IRFunction,
    IRModule,
    Jump,
    NewTable,
    Operand,
    SetField,
    Var,
    Vararg,
    adjusted_values,
)

RIME_INPUT = Var("%TaintedInput", is_temp=True)


def _discover_connect_callbacks(module: IRModule) -> list[Operand]:
    """Collect callback operands registered via `*:connect(cb)` across the module."""
    callbacks: list[Operand] = []
    seen: set[Operand] = set()
    for fn in module.functions.values():
        if fn.is_synthetic:
            continue
        for bb in fn.blocks:
            for inst in bb.instructions:
                if (
                    isinstance(inst, Call)
                    and inst.is_method
                    and inst.method_name == "connect"
                    and len(inst.args) >= 2
                ):
                    # args[0] is receiver (notifier), args[1] is callback function
                    cb = inst.args[1]
                    if cb not in seen:
                        seen.add(cb)
                        callbacks.append(cb)
    return callbacks


def argument_bindings(fn: IRFunction, args: tuple[Operand, ...]) -> Iterator[tuple[str, Operand]]:
    """Bind a static call, choosing the Rime ABI for the resolved entry function."""
    if args and args[0] == RIME_INPUT and len(fn.params) - int(fn.is_method) == 2:
        args = (args[0], args[-1])
    yield from zip(fn.params, adjusted_values(args, len(fn.params)))
    if not fn.has_vararg:
        return
    for index, arg in enumerate(args[len(fn.params):]):
        if not (isinstance(arg, Vararg) and arg.spread):
            yield Vararg(index).slot.name, arg
            yield "%varargs", arg
    if args and isinstance(args[-1], Vararg) and args[-1].spread:
        # A forwarded pack can contain arbitrarily many values. Join its possible
        # contents for positions beyond the explicitly supplied arguments.
        yield "%forwarded_varargs", args[-1]
        yield "%varargs", args[-1]


def attach_rime_harness(module: IRModule) -> IRFunction:
    """Synthesize and attach `synthetic_main` modeling the librime-lua lifecycle.

    Lifecycle modeled:
        M = <module_top_level>()
        env = new_table(ENV_SITE)
        [if M is table:]
            if M.init then M.init(env) end
            while (*) do
                if M.func then M.func(TaintedInput, Seg, env) end
                <registered connect callbacks>(TaintedCtx)
            end
            if M.fini then M.fini(env) end
        [if M is bare function:]
            while (*) do
                M(TaintedInput, Seg, env)
                <registered connect callbacks>(TaintedCtx)
            end
    """
    harness_id = f"{module.module_name}.synthetic_main"
    fn = IRFunction(
        func_id=harness_id,
        name="synthetic_main",
        params=[],
        is_synthetic=True,
    )

    def new_bb(label: str) -> BasicBlock:
        bb = BasicBlock(id=len(fn.blocks), label=label)
        fn.blocks.append(bb)
        return bb

    callbacks = _discover_connect_callbacks(module)

    # Shared abstract Rime runtime objects
    mod_var = Var("%M", is_temp=True)
    env_var = Var("%env", is_temp=True)
    engine_var = Var("%engine", is_temp=True)
    ctx_var = Var("%ctx", is_temp=True)
    seg_var = Var("%Seg", is_temp=True)
    loop_cond = Var("%RimeEventLoop", is_temp=True)

    hot_call_args: tuple[Operand, ...] = (RIME_INPUT, seg_var, env_var)

    entry = new_bb("harness_entry")
    # 1. Execute module top-level chunk
    entry.instructions.append(
        Call(
            dsts=(mod_var,),
            callee=FuncRef(func_id=module.top_level_id),
            args=(),
        )
    )
    # 2. Allocate shared env table object (and env.engine / context placeholders)
    entry.instructions.append(NewTable(dst=env_var, site_id=f"ENV_SITE@{module.module_name}"))
    entry.instructions.append(NewTable(dst=engine_var, site_id=f"ENGINE_SITE@{module.module_name}"))
    entry.instructions.append(NewTable(dst=ctx_var, site_id=f"CTX_SITE@{module.module_name}"))

    # Wire env.engine and env.engine.context so env.* field lookups resolve cleanly
    entry.instructions.append(SetField(base=engine_var, field="context", value=ctx_var))
    entry.instructions.append(SetField(base=env_var, field="engine", value=engine_var))

    if module.exported_kind == "function":
        # Bare function plugin: `return function(input, seg, env) ... end`
        loop_hdr = new_bb("hot_loop_header")
        loop_body = new_bb("hot_loop_body")
        exit_bb = new_bb("harness_exit")

        entry.terminator = Jump(target=loop_hdr.id)

        loop_hdr.terminator = Branch(
            cond=loop_cond,
            true_target=loop_body.id,
            false_target=exit_bb.id,
        )

        target_fn: Operand = (
            FuncRef(module.exported_func_id) if module.exported_func_id else mod_var
        )
        loop_body.instructions.append(
            Call(
                dsts=(),
                callee=target_fn,
                args=hot_call_args,
            )
        )
        for cb in callbacks:
            loop_body.instructions.append(Call(dsts=(), callee=cb, args=(ctx_var,)))
        loop_body.terminator = Jump(target=loop_hdr.id)

        exit_bb.terminator = Exit()
    else:
        # Standard table module (or unknown/script fallback): init -> while(*) { func; callbacks } -> fini
        init_check = new_bb("init_check")
        init_call = new_bb("init_call")
        loop_hdr = new_bb("hot_loop_header")
        func_check = new_bb("func_check")
        func_call = new_bb("func_call")
        cb_block = new_bb("callbacks_dispatch")
        fini_check = new_bb("fini_check")
        fini_call = new_bb("fini_call")
        exit_bb = new_bb("harness_exit")

        entry.terminator = Jump(target=init_check.id)

        # if M.init then M.init(env) end
        init_fn = Var("%M_init", is_temp=True)
        init_check.instructions.append(GetField(dst=init_fn, base=mod_var, field="init"))
        init_check.terminator = Branch(
            cond=init_fn,
            true_target=init_call.id,
            false_target=loop_hdr.id,
        )
        init_call.instructions.append(Call(dsts=(), callee=init_fn, args=(env_var,)))
        init_call.terminator = Jump(target=loop_hdr.id)

        # while (*) do
        loop_hdr.terminator = Branch(
            cond=loop_cond,
            true_target=func_check.id,
            false_target=fini_check.id,
        )

        # if M.func then M.func(TaintedInput, Seg, env) end
        func_fn = Var("%M_func", is_temp=True)
        func_check.instructions.append(GetField(dst=func_fn, base=mod_var, field="func"))
        func_check.terminator = Branch(
            cond=func_fn,
            true_target=func_call.id,
            false_target=cb_block.id,
        )
        func_call.instructions.append(
            Call(dsts=(), callee=func_fn, args=hot_call_args)
        )
        func_call.terminator = Jump(target=cb_block.id)

        # Dispatch any connect() callbacks inside the event loop
        for cb in callbacks:
            cb_block.instructions.append(Call(dsts=(), callee=cb, args=(ctx_var,)))
        cb_block.terminator = Jump(target=loop_hdr.id)

        # if M.fini then M.fini(env) end
        fini_fn = Var("%M_fini", is_temp=True)
        fini_check.instructions.append(GetField(dst=fini_fn, base=mod_var, field="fini"))
        fini_check.terminator = Branch(
            cond=fini_fn,
            true_target=fini_call.id,
            false_target=exit_bb.id,
        )
        fini_call.instructions.append(Call(dsts=(), callee=fini_fn, args=(env_var,)))
        fini_call.terminator = Jump(target=exit_bb.id)

        exit_bb.terminator = Exit()

    module.functions[harness_id] = fn
    module.harness_id = harness_id
    return fn
