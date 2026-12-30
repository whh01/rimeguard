"""Lua AST (tree-sitter-lua) to TAC IR and CFG builder."""

from __future__ import annotations

import math
import re
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from tree_sitter import Node

from rimeguard.frontend.ir import (
    Assign,
    BasicBlock,
    BinaryOp,
    Branch,
    Call,
    Const,
    Exit,
    FuncRef,
    GetField,
    GetIndex,
    Instruction,
    IRFunction,
    IRModule,
    Jump,
    NewTable,
    OpaqueExpr,
    Operand,
    Return,
    SetField,
    SetIndex,
    Terminator,
    UnaryOp,
    UnsupportedStmt,
    Var,
    Vararg,
)
from rimeguard.frontend.parser import ParseResult, SourceSpan, parse_lua_file, parse_lua_source


def _node_text(node: Node | None) -> str:
    """Safely decode a tree-sitter node's UTF-8 bytes (never slices str with byte offsets)."""
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


_SIMPLE_LUA_ESCAPES: dict[int, bytes] = {
    ord("a"): b"\a",
    ord("b"): b"\b",
    ord("f"): b"\f",
    ord("n"): b"\n",
    ord("r"): b"\r",
    ord("t"): b"\t",
    ord("v"): b"\v",
    ord("\\"): b"\\",
    ord('"'): b'"',
    ord("'"): b"'",
}


def _encode_lua_utf8(codepoint: int) -> bytes:
    """Encode a Lua Unicode escape using the original UTF-8 range of up to 31 bits."""
    if not 0 <= codepoint < 2**31:
        raise ValueError("Lua Unicode escape is out of range")
    if codepoint < 0x80:
        return bytes([codepoint])

    trailing = []
    leading_mask = 0x3F
    while codepoint > leading_mask:
        trailing.append(0x80 | (codepoint & 0x3F))
        codepoint >>= 6
        leading_mask >>= 1
    leading = (0xFF ^ ((leading_mask << 1) | 1)) | codepoint
    return bytes([leading, *reversed(trailing)])


def _unescape_lua_short_string(content: bytes) -> bytes:
    """Interpret escape sequences while preserving every byte of a Lua string."""
    buf = bytearray()
    i = 0
    n = len(content)
    while i < n:
        ch = content[i]
        if ch != ord("\\") or i + 1 >= n:
            buf.append(ch)
            i += 1
            continue

        nxt = content[i + 1]
        if nxt in _SIMPLE_LUA_ESCAPES:
            buf.extend(_SIMPLE_LUA_ESCAPES[nxt])
            i += 2
        elif nxt in b"\r\n":
            buf.append(ord("\n"))
            i += 2
            if i < n and content[i] in b"\r\n" and content[i] != nxt:
                i += 1
        elif nxt == ord("z"):
            i += 2
            while i < n and content[i] in b" \t\r\n\f\v":
                i += 1
        elif nxt == ord("x") and i + 3 < n:
            hex_part = content[i + 2 : i + 4]
            try:
                buf.append(int(hex_part, 16))
                i += 4
            except ValueError:
                buf.extend(b"\\x")
                i += 2
        elif nxt == ord("u") and i + 3 < n and content[i + 2] == ord("{"):
            close = content.find(b"}", i + 3)
            if close != -1:
                try:
                    cp = int(content[i + 3 : close], 16)
                    buf.extend(_encode_lua_utf8(cp))
                    i = close + 1
                    continue
                except (ValueError, OverflowError):
                    pass
            buf.extend(b"\\u")
            i += 2
        elif nxt in b"0123456789":
            # Up to 3 decimal digits representing a single raw byte (0..255)
            j = i + 1
            end = min(n, i + 4)
            while j < end and content[j] in b"0123456789":
                j += 1
            code = int(content[i + 1 : j], 10)
            if 0 <= code <= 255:
                buf.append(code)
            else:
                buf.extend(content[i:j])
            i = j
        else:
            buf.append(nxt)
            i += 2
    return bytes(buf)


def _extract_string_bytes(node: Node) -> bytes:
    """Extract the Lua value of a short or long string literal."""
    raw = node.text or b""
    content = node.child_by_field_name("content")
    inner = content.text if content is not None else raw
    if inner is None:
        inner = raw
    if raw.startswith(b"["):
        return re.sub(rb"\r\n|\n\r|\r", b"\n", inner).removeprefix(b"\n")
    if content is None and len(raw) >= 2 and raw[0] in b"'\"" and raw[-1] == raw[0]:
        inner = raw[1:-1]
    return _unescape_lua_short_string(inner)


def _extract_string_value(node: Node) -> str:
    return _extract_string_bytes(node).decode("utf-8", errors="backslashreplace")


_LUA_INT64_MAX = (1 << 63) - 1
_LUA_INT64_MIN = -(1 << 63)
_LUA_UINT64_MASK = (1 << 64) - 1


def _parse_number(raw: str) -> int | float:
    """Parse Lua 5.4 numeric literal with exact int64 hex wraparound & decimal-to-float promotion."""
    cleaned = raw.strip()
    try:
        if cleaned.lower().startswith(("0x", "-0x", "+0x")):
            if "." in cleaned or "p" in cleaned.lower():
                return float.fromhex(cleaned)
            # Lua 5.4 §3.1: hex integer constants wrap modulo 2^64 into signed int64
            val = int(cleaned, 16) & _LUA_UINT64_MASK
            if val > _LUA_INT64_MAX:
                val -= 1 << 64
            return val
        if "." in cleaned or "e" in cleaned.lower():
            return float(cleaned)
        val = int(cleaned, 10)
        # Lua 5.4 §3.1: decimal integer constants outside signed int64 range become floats
        if val < _LUA_INT64_MIN or val > _LUA_INT64_MAX:
            return float(cleaned)
        return val
    except OverflowError:
        return -math.inf if cleaned.startswith("-") else math.inf
    except ValueError:
        return 0


@dataclass(frozen=True)
class _TableTarget:
    base: Operand
    key: str | Operand  # Static field name or evaluated index


@dataclass
class _LabelScope:
    # A goto in a child block sees its parent's current statement position.
    position: int = 0
    targets: dict[str, tuple[BasicBlock, int] | None] = field(default_factory=dict)


def _jump_name(node: Node) -> str:
    return next((_node_text(n) for n in node.named_children if n.type == "identifier"), "")


@dataclass
class _FuncCtx:
    """Mutable lowering context for a single IRFunction."""

    func: IRFunction
    outer_locals: dict[str, tuple[str, str]]  # lexical_name -> (ir_name, owner_func_id)
    parent_ctx: _FuncCtx | None = None
    is_top_level: bool = False
    temp_counter: int = 0
    scopes: list[dict[str, str]] = field(default_factory=list)
    local_name_counts: dict[str, int] = field(default_factory=dict)
    all_declared_ir_names: set[str] = field(default_factory=set)
    label_scopes: list[_LabelScope] = field(default_factory=list)
    break_targets: list[int] = field(default_factory=list)
    current_bb: BasicBlock = field(init=False)

    def __post_init__(self) -> None:
        entry = BasicBlock(id=0, label="entry")
        self.func.blocks.append(entry)
        self.current_bb = entry
        param_scope: dict[str, str] = {}
        for p in self.func.params:
            param_scope[p] = p
            self.local_name_counts[p] = 1
        self.scopes.append(param_scope)

    def new_block(self, label: str = "") -> BasicBlock:
        bb = BasicBlock(id=len(self.func.blocks), label=label)
        self.func.blocks.append(bb)
        return bb

    def switch_to(self, bb: BasicBlock) -> None:
        self.current_bb = bb

    def new_temp(self, prefix: str = "%t") -> Var:
        self.temp_counter += 1
        return Var(name=f"{prefix}{self.temp_counter}", is_temp=True)

    def push_scope(self) -> None:
        self.scopes.append({})

    def pop_scope(self) -> None:
        if len(self.scopes) > 1:
            self.scopes.pop()

    def new_local(self, name: str) -> Var:
        """Allocate a local binding before it becomes visible in the current scope."""
        count = self.local_name_counts.get(name, 0) + 1
        self.local_name_counts[name] = count
        ir_name = name if count == 1 else f"{name}${count}"
        self.all_declared_ir_names.add(ir_name)
        return Var(name=ir_name, owner_func=self.func.func_id)

    def declare_local(self, name: str) -> Var:
        var = self.new_local(name)
        self.scopes[-1][name] = var.name
        return var

    def all_local_bindings(self) -> dict[str, tuple[str, str]]:
        bindings: dict[str, tuple[str, str]] = dict(self.outer_locals)
        for s in self.scopes:
            for lex_name, ir_name in s.items():
                bindings[lex_name] = (ir_name, self.func.func_id)
        return bindings

    def _mark_captured_in_ancestor(self, ir_name: str, owner_func: str) -> None:
        anc = self.parent_ctx
        while anc is not None:
            if anc.func.func_id == owner_func:
                anc.func.captured_vars.add(ir_name)
                return
            anc = anc.parent_ctx

    def resolve_var(self, name: str) -> Var:
        for scope in reversed(self.scopes):
            if name in scope:
                return Var(name=scope[name], owner_func=self.func.func_id)
        if name in self.outer_locals:
            ir_name, owner_func = self.outer_locals[name]
            self._mark_captured_in_ancestor(ir_name, owner_func)
            return Var(name=ir_name, is_upvalue=True, owner_func=owner_func)
        return Var(name=name, is_global=True)

    def emit(self, inst: Instruction) -> None:
        if self.current_bb.is_terminated:
            # Dead code after return/break: divert to an unreachable block
            dead = self.new_block("unreachable")
            self.current_bb = dead
        self.current_bb.instructions.append(inst)

    def terminate(self, term: Terminator) -> None:
        if not self.current_bb.is_terminated:
            self.current_bb.terminator = term


class CFGBuilder:
    """Lowers a parsed Lua file into an IRModule with TAC instructions and CFGs."""

    def __init__(self, parse_result: ParseResult, module_name: str | None = None) -> None:
        self.parse_result = parse_result
        self.file_path = str(parse_result.path)
        self.module_name = module_name or parse_result.path.stem
        self._table_counter = 0
        self._anon_counter = 0
        self._func_id_counts: dict[str, int] = {}
        self.module = IRModule(
            module_name=self.module_name,
            file_path=self.file_path,
            syntax_error_count=len(parse_result.syntax_errors),
        )
        # Track top-level local bindings to infer export kind (table vs function)
        self._top_var_kinds: dict[Var, Literal["table", "function", "other"]] = {}
        self._top_var_func_ids: dict[Var, str] = {}

    def _span(self, node: Node) -> SourceSpan:
        return SourceSpan.from_node(self.file_path, node)

    def _next_table_site(self, node: Node) -> str:
        self._table_counter += 1
        line = node.start_point[0] + 1
        return f"T{self._table_counter}@{self.module_name}:{line}"

    def _unique_func_id(self, base: str) -> str:
        clean = base.replace(":", ".").strip() or "fn"
        count = self._func_id_counts.get(clean, 0) + 1
        self._func_id_counts[clean] = count
        return clean if count == 1 else f"{clean}#{count}"

    def build(self) -> IRModule:
        """Build the complete IRModule for the parsed Lua chunk."""
        root = self.parse_result.tree.root_node
        top_id = self._unique_func_id(f"{self.module_name}.<top>")
        top_fn = IRFunction(
            func_id=top_id,
            name="<top>",
            span=self._span(root),
        )
        self.module.top_level_id = top_id
        self.module.functions[top_id] = top_fn

        ctx = _FuncCtx(func=top_fn, outer_locals={}, is_top_level=True)
        try:
            self._lower_block_children(ctx, root.children)
        except RecursionError:
            # Discard partial CFGs and exports when nested statements exhaust the stack.
            module = CFGBuilder(self.parse_result, self.module_name).module
            module.top_level_id = top_id
            stub = IRFunction(func_id=top_id, name="<top>", span=self._span(root))
            module.functions[top_id] = stub
            ctx = _FuncCtx(func=stub, outer_locals={}, is_top_level=True)
            stub.has_degraded_control_flow = True
            module.unsupported_count = module.degraded_control_flow_count = 1
            module.warnings.append(f"{self.file_path}:1: nesting limit exceeded")
            ctx.emit(UnsupportedStmt(kind="nesting_limit", raw_text=_node_text(root), span=stub.span))
            ctx.terminate(Exit(span=stub.span))
            return module
        if not ctx.current_bb.is_terminated:
            ctx.terminate(Exit(span=self._span(root)))

        self.module.top_level_locals = set(ctx.all_declared_ir_names)
        return self.module

    # -----------------------------------------------------------------------
    # Statements
    # -----------------------------------------------------------------------

    def _lower_block_children(
        self, ctx: _FuncCtx, children: list[Node], *, repeat_body: bool = False
    ) -> None:
        statements = [
            n for n in children if n.is_named and n.type not in ("comment", "empty_statement")
        ]
        scope = _LabelScope()
        # Trailing labels are outside locals' scope except in repeat bodies
        # where declarations remain visible in the until condition.
        last_statement = next(
            (i for i in reversed(range(len(statements))) if statements[i].type != "label_statement"),
            -1,
        )
        last_local = -1
        for i, child in enumerate(statements):
            if child.type == "variable_declaration" or (
                child.type == "function_declaration" and child.children[0].type == "local"
            ):
                last_local = i
            elif child.type == "label_statement":
                name = _jump_name(child)
                if not name or name in scope.targets or any(
                    name in outer.targets for outer in ctx.label_scopes
                ):
                    scope.targets[name] = None
                    continue
                barrier = last_local if repeat_body or i < last_statement else -1
                scope.targets[name] = (ctx.new_block(f"label_{name}"), barrier)

        ctx.label_scopes.append(scope)
        for i, child in enumerate(statements):
            scope.position = i
            if child.type == "label_statement":
                target = scope.targets[_jump_name(child)]
                if target is not None:
                    bb, _ = target
                    ctx.terminate(Jump(target=bb.id, span=self._span(child)))
                    ctx.switch_to(bb)
                    continue
            if child.type == "goto_statement":
                name = _jump_name(child)
                owner = next((s for s in reversed(ctx.label_scopes) if name in s.targets), None)
                if owner and (target := owner.targets[name]) and owner.position > target[1]:
                    ctx.terminate(Jump(target=target[0].id, span=self._span(child)))
                    ctx.switch_to(ctx.new_block("unreachable"))
                    continue
            # Missing, ambiguous, or illegal jumps use the explicit degraded IR.
            self._lower_stmt(ctx, child)
        ctx.label_scopes.pop()

    def _lower_block_node(self, ctx: _FuncCtx, block_node: Node | None, new_scope: bool = True) -> None:
        if block_node is None:
            return
        if new_scope:
            ctx.push_scope()
        self._lower_block_children(ctx, block_node.children)
        if new_scope:
            ctx.pop_scope()

    def _lower_stmt(self, ctx: _FuncCtx, node: Node) -> None:
        ntype = node.type
        if ntype == "variable_declaration":
            self._lower_variable_declaration(ctx, node)
        elif ntype == "assignment_statement":
            self._lower_assignment_statement(ctx, node, is_local=False)
        elif ntype == "function_call":
            self._lower_function_call(ctx, node, dsts=())
        elif ntype == "function_declaration":
            self._lower_function_declaration(ctx, node)
        elif ntype == "if_statement":
            self._lower_if_statement(ctx, node)
        elif ntype == "for_statement":
            self._lower_for_statement(ctx, node)
        elif ntype == "while_statement":
            self._lower_while_statement(ctx, node)
        elif ntype == "repeat_statement":
            self._lower_repeat_statement(ctx, node)
        elif ntype == "do_statement":
            body = node.child_by_field_name("body")
            if body is not None:
                self._lower_block_node(ctx, body, new_scope=True)
            else:
                ctx.push_scope()
                self._lower_block_children(ctx, node.children)
                ctx.pop_scope()
        elif ntype == "return_statement":
            self._lower_return_statement(ctx, node)
        elif ntype == "break_statement":
            self._lower_break_statement(ctx, node)
        else:
            # Conservative graceful degradation (goto, label, ERROR, etc.)
            self.module.unsupported_count += 1
            if ntype in ("goto_statement", "label_statement", "ERROR"):
                self.module.degraded_control_flow_count += 1
                ctx.func.has_degraded_control_flow = True
            self.module.warnings.append(
                f"{self.file_path}:{node.start_point[0] + 1}: unsupported statement `{ntype}`"
            )
            ctx.emit(UnsupportedStmt(kind=ntype, raw_text=_node_text(node), span=self._span(node)))

    def _lower_variable_declaration(self, ctx: _FuncCtx, node: Node) -> None:
        # Either `local a, b = e1, e2` (contains assignment_statement)
        # or `local a, b` (contains variable_list only).
        for child in node.named_children:
            if child.type == "assignment_statement":
                self._lower_assignment_statement(ctx, child, is_local=True)
                return
            if child.type == "variable_list":
                span = self._span(node)
                for var_node in self._assignment_variables(ctx, child):
                    name = _node_text(var_node)
                    dst = ctx.declare_local(name)
                    ctx.emit(Assign(dst=dst, src=Const(None, "nil"), span=span))
                return
            if child.type == "function_declaration":
                self._lower_function_declaration(ctx, child, force_local=True)
                return

    def _assignment_variables(self, ctx: _FuncCtx, var_list: Node) -> list[Node]:
        variables = []
        for child in var_list.named_children:
            if child.type == "attribute":
                # Attributes never consume a result slot. Closing a variable can
                # invoke user code, so retain the explicit degradation for <close>.
                if not re.fullmatch(r"<\s*const\s*>", _node_text(child)):
                    self.module.unsupported_count += 1
                    self.module.degraded_control_flow_count += 1
                    ctx.func.has_degraded_control_flow = True
                    ctx.emit(
                        UnsupportedStmt(
                            kind="attribute", raw_text=_node_text(child), span=self._span(child)
                        )
                    )
            elif child.type != "comment":
                variables.append(child)
        return variables

    def _prepare_targets(self, ctx: _FuncCtx, nodes: list[Node]) -> list[Node | _TableTarget]:
        # Lua evaluates table addresses before the RHS. In 'i, t[i] = ...'
        # the second store must still use the old i, even after the first store.
        targets: list[Node | _TableTarget] = []
        overwritten: set[Var] = set()

        def capture(expr: Node) -> Operand:
            value = self._lower_expr(ctx, expr)
            if isinstance(value, Var) and value in overwritten:
                tmp = ctx.new_temp()
                ctx.emit(Assign(dst=tmp, src=value, span=self._span(expr)))
                return tmp
            return value

        for lhs in nodes:
            if lhs.type == "identifier":
                overwritten.add(ctx.resolve_var(_node_text(lhs)))
            elif lhs.type in ("dot_index_expression", "bracket_index_expression"):
                table = lhs.child_by_field_name("table")
                field_node = lhs.child_by_field_name("field")
                if table is not None and field_node is not None:
                    base = capture(table)
                    if lhs.type == "dot_index_expression":
                        key = _node_text(field_node)
                    elif field_node.type == "string":
                        key = _extract_string_value(field_node)
                    else:
                        key = capture(field_node)
                    targets.append(_TableTarget(base, key))
                    continue
            targets.append(lhs)
        return targets

    def _lower_assignment_statement(self, ctx: _FuncCtx, node: Node, is_local: bool) -> None:
        var_list = None
        expr_list = None
        for child in node.named_children:
            if child.type == "variable_list":
                var_list = child
            elif child.type == "expression_list":
                expr_list = child

        if var_list is None:
            return

        lhs_nodes = self._assignment_variables(ctx, var_list)
        rhs_nodes = (
            [c for c in expr_list.named_children if c.type != "comment"]
            if expr_list is not None
            else []
        )
        span = self._span(node)

        simple = is_local or all(lhs.type == "identifier" for lhs in lhs_nodes)
        targets = lhs_nodes if simple else self._prepare_targets(ctx, lhs_nodes)

        # In Lua, RHS is evaluated BEFORE local variables enter scope in `local x = x`.
        # Special case: single RHS call feeding multiple LHS variables (`local f, err = io.open(...)`).
        if len(rhs_nodes) == 1 and rhs_nodes[0].type == "function_call":
            if is_local:
                names = [_node_text(lhs) for lhs in lhs_nodes]
                dsts = tuple(ctx.new_local(name) for name in names)
                self._lower_function_call(ctx, rhs_nodes[0], dsts=dsts)
                ctx.scopes[-1].update((name, dst.name) for name, dst in zip(names, dsts))
                if ctx.is_top_level and len(ctx.scopes) == 1:
                    for dst in dsts:
                        self._top_var_kinds[dst] = "other"
                return
            if simple:
                dsts = tuple(ctx.resolve_var(_node_text(lhs)) for lhs in lhs_nodes)
                self._lower_function_call(ctx, rhs_nodes[0], dsts=dsts)
                if ctx.is_top_level and len(ctx.scopes) == 1:
                    for dst in dsts:
                        self._top_var_kinds[dst] = "other"
                return
            # Complex LHS targets (e.g. t.a, t.b = f()): capture into temps then store
            temps = tuple(ctx.new_temp() for _ in lhs_nodes)
            self._lower_function_call(ctx, rhs_nodes[0], dsts=temps)
            for lhs, tmp in zip(targets, temps):
                self._assign_to_lhs(ctx, lhs, tmp, is_local=False, span=span)
            return

        # General case: evaluate all RHS expressions first (supports `a, b = b, a` and `local x = x`)
        rhs_vals: list[Operand] = []
        rhs_node_types: list[str] = []
        for idx, rhs in enumerate(rhs_nodes):
            # If the last RHS is a function_call and there are more LHS targets, capture extra results
            if (
                idx == len(rhs_nodes) - 1
                and rhs.type == "function_call"
                and len(lhs_nodes) > len(rhs_nodes)
            ):
                extra_count = len(lhs_nodes) - idx
                temps = tuple(ctx.new_temp() for _ in range(extra_count))
                self._lower_function_call(ctx, rhs, dsts=temps)
                rhs_vals.extend(temps)
                rhs_node_types.extend(["function_call"] * extra_count)
            elif rhs.type == "vararg_expression" and idx == len(rhs_nodes) - 1:
                count = max(1, len(lhs_nodes) - idx)
                rhs_vals.extend(Vararg(i) for i in range(count))
                rhs_node_types.extend([rhs.type] * count)
            else:
                val = self._lower_expr(ctx, rhs)
                rhs_vals.append(val)
                rhs_node_types.append(rhs.type)

        # If multiple assignments in non-local swap (`a, b = b, a`), snapshot non-temp vars
        if len(lhs_nodes) > 1 and not is_local:
            buffered: list[Operand] = []
            for val in rhs_vals:
                if isinstance(val, Var) and not val.is_temp:
                    tmp = ctx.new_temp()
                    ctx.emit(Assign(dst=tmp, src=val, span=span))
                    buffered.append(tmp)
                else:
                    buffered.append(val)
            rhs_vals = buffered

        for i, lhs in enumerate(lhs_nodes):
            val = rhs_vals[i] if i < len(rhs_vals) else Const(None, "nil")
            self._assign_to_lhs(ctx, targets[i], val, is_local=is_local, span=span)
            if ctx.is_top_level and len(ctx.scopes) == 1 and lhs.type == "identifier":
                dst = ctx.resolve_var(_node_text(lhs))
                rkind = rhs_node_types[i] if i < len(rhs_node_types) else "nil"
                if rkind == "table_constructor":
                    self._top_var_kinds[dst] = "table"
                elif isinstance(val, FuncRef):
                    self._top_var_kinds[dst] = "function"
                    self._top_var_func_ids[dst] = val.func_id
                else:
                    self._top_var_kinds[dst] = "other"

    def _assign_to_lhs(
        self,
        ctx: _FuncCtx,
        lhs: Node | _TableTarget,
        value: Operand,
        *,
        is_local: bool,
        span: SourceSpan,
    ) -> None:
        if isinstance(lhs, _TableTarget):
            if isinstance(lhs.key, str):
                ctx.emit(SetField(base=lhs.base, field=lhs.key, value=value, span=span))
            else:
                ctx.emit(SetIndex(base=lhs.base, index=lhs.key, value=value, span=span))
            return

        if lhs.type == "identifier":
            name = _node_text(lhs)
            dst = ctx.declare_local(name) if is_local else ctx.resolve_var(name)
            ctx.emit(Assign(dst=dst, src=value, span=span))
            return

        self.module.unsupported_count += 1
        ctx.emit(UnsupportedStmt(kind=f"lhs:{lhs.type}", raw_text=_node_text(lhs), span=span))

    def _lower_function_declaration(
        self,
        ctx: _FuncCtx,
        node: Node,
        force_local: bool = False,
    ) -> None:
        is_local = force_local or any(
            (not c.is_named) and _node_text(c) == "local" for c in node.children
        )
        name_node = node.child_by_field_name("name")
        params_node = node.child_by_field_name("parameters")
        body_node = node.child_by_field_name("body")
        span = self._span(node)

        raw_name = _node_text(name_node) if name_node is not None else "anon"
        is_method = name_node is not None and name_node.type == "method_index_expression"

        # Local function name must be in scope before lowering body (for recursion)
        local_dst: Var | None = None
        if is_local and name_node is not None and name_node.type == "identifier":
            local_dst = ctx.declare_local(raw_name)

        func_id = self._build_subfunction(
            parent_ctx=ctx,
            base_name=raw_name,
            params_node=params_node,
            body_node=body_node,
            is_anonymous=False,
            is_method=is_method,
            span=span,
        )
        fref = FuncRef(func_id=func_id)

        if local_dst is not None:
            ctx.emit(Assign(dst=local_dst, src=fref, span=span))
            if ctx.is_top_level and len(ctx.scopes) == 1:
                self._top_var_kinds[local_dst] = "function"
                self._top_var_func_ids[local_dst] = func_id
            return

        if name_node is None:
            return

        if name_node.type == "identifier":
            dst = ctx.resolve_var(raw_name)
            ctx.emit(Assign(dst=dst, src=fref, span=span))
            if ctx.is_top_level and len(ctx.scopes) == 1:
                self._top_var_kinds[dst] = "function"
                self._top_var_func_ids[dst] = func_id
        elif name_node.type == "dot_index_expression":
            table_node = name_node.child_by_field_name("table")
            field_node = name_node.child_by_field_name("field")
            if table_node is not None and field_node is not None:
                base = self._lower_expr(ctx, table_node)
                ctx.emit(SetField(base=base, field=_node_text(field_node), value=fref, span=span))
        elif name_node.type == "method_index_expression":
            table_node = name_node.child_by_field_name("table")
            method_node = name_node.child_by_field_name("method")
            if table_node is not None and method_node is not None:
                base = self._lower_expr(ctx, table_node)
                ctx.emit(SetField(base=base, field=_node_text(method_node), value=fref, span=span))

    def _build_subfunction(
        self,
        *,
        parent_ctx: _FuncCtx,
        base_name: str,
        params_node: Node | None,
        body_node: Node | None,
        is_anonymous: bool,
        is_method: bool,
        span: SourceSpan,
    ) -> str:
        params: list[str] = ["self"] if is_method else []
        has_vararg = False
        if params_node is not None:
            for p in params_node.named_children:
                if p.type == "identifier":
                    params.append(_node_text(p))
                elif p.type == "vararg_expression":
                    has_vararg = True

        func_id = self._unique_func_id(base_name)
        ir_fn = IRFunction(
            func_id=func_id,
            name=base_name,
            params=params,
            has_vararg=has_vararg,
            is_anonymous=is_anonymous,
            is_method=is_method,
            span=span,
        )
        self.module.functions[func_id] = ir_fn

        sub_ctx = _FuncCtx(
            func=ir_fn,
            outer_locals=parent_ctx.all_local_bindings(),
            parent_ctx=parent_ctx,
            is_top_level=False,
        )
        if body_node is not None:
            self._lower_block_children(sub_ctx, body_node.children)
        if not sub_ctx.current_bb.is_terminated:
            sub_ctx.terminate(Exit(span=span))

        return func_id

    def _lower_if_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        cond_node = node.child_by_field_name("condition")
        then_node = node.child_by_field_name("consequence")
        alternatives = node.children_by_field_name("alternative")

        merge_bb = ctx.new_block("if_merge")

        # Chain of (cond_node, body_node) for if + elseif*
        branches: list[tuple[Node | None, Node | None]] = [(cond_node, then_node)]
        else_body: Node | None = None
        for alt in alternatives:
            if alt.type == "elseif_statement":
                branches.append(
                    (alt.child_by_field_name("condition"), alt.child_by_field_name("consequence"))
                )
            elif alt.type == "else_statement":
                else_body = alt.child_by_field_name("body")

        for idx, (b_cond, b_body) in enumerate(branches):
            cond_val = self._lower_expr(ctx, b_cond) if b_cond is not None else Const(True, "bool")
            then_bb = ctx.new_block(f"if_then_{idx}")
            has_more = (idx + 1 < len(branches)) or (else_body is not None)
            false_bb = ctx.new_block(f"if_false_{idx}") if has_more else merge_bb
            ctx.terminate(
                Branch(
                    cond=cond_val,
                    true_target=then_bb.id,
                    false_target=false_bb.id,
                    span=self._span(b_cond) if b_cond is not None else span,
                )
            )

            ctx.switch_to(then_bb)
            self._lower_block_node(ctx, b_body, new_scope=True)
            if not ctx.current_bb.is_terminated:
                ctx.terminate(Jump(target=merge_bb.id, span=span))

            if has_more:
                ctx.switch_to(false_bb)

        if else_body is not None:
            self._lower_block_node(ctx, else_body, new_scope=True)
            if not ctx.current_bb.is_terminated:
                ctx.terminate(Jump(target=merge_bb.id, span=span))

        ctx.switch_to(merge_bb)

    def _lower_for_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        clause = node.child_by_field_name("clause")
        body = node.child_by_field_name("body")
        if clause is None:
            self.module.unsupported_count += 1
            ctx.emit(UnsupportedStmt(kind="for_no_clause", raw_text=_node_text(node), span=span))
            return

        if clause.type == "for_numeric_clause":
            self._lower_for_numeric(ctx, clause, body, span)
        elif clause.type == "for_generic_clause":
            self._lower_for_generic(ctx, clause, body, span)
        else:
            self.module.unsupported_count += 1
            ctx.emit(UnsupportedStmt(kind=clause.type, raw_text=_node_text(node), span=span))

    def _static_step_sign(self, step_node: Node | None) -> int:
        """Return +1 for statically positive step, -1 for negative, 0 for dynamic/unknown."""
        if step_node is None:
            return 1
        if step_node.type == "number":
            val = _parse_number(_node_text(step_node))
            if val > 0:
                return 1
            if val < 0:
                return -1
            return 0
        if step_node.type == "unary_expression":
            op = _node_text(step_node.child_by_field_name("operator"))
            operand = step_node.child_by_field_name("operand")
            if op == "-" and operand is not None and operand.type == "number":
                val = _parse_number(_node_text(operand))
                if val > 0:
                    return -1
                if val < 0:
                    return 1
        return 0

    def _lower_for_numeric(
        self,
        ctx: _FuncCtx,
        clause: Node,
        body: Node | None,
        span: SourceSpan,
    ) -> None:
        name_node = clause.child_by_field_name("name")
        start_node = clause.child_by_field_name("start")
        end_node = clause.child_by_field_name("end")
        step_node = clause.child_by_field_name("step")

        start_val = self._lower_expr(ctx, start_node) if start_node is not None else Const(1, "number")
        end_val = self._lower_expr(ctx, end_node) if end_node is not None else Const(0, "number")
        step_val = self._lower_expr(ctx, step_node) if step_node is not None else Const(1, "number")

        ctx.push_scope()
        loop_var = ctx.declare_local(_node_text(name_node) if name_node is not None else "_i")
        ctx.emit(Assign(dst=loop_var, src=start_val, span=span))

        header_bb = ctx.new_block("for_header")
        body_bb = ctx.new_block("for_body")
        exit_bb = ctx.new_block("for_exit")

        ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.switch_to(header_bb)
        cond_tmp = ctx.new_temp()
        step_sign = self._static_step_sign(step_node)
        if step_sign > 0:
            ctx.emit(BinaryOp(dst=cond_tmp, op="<=", left=loop_var, right=end_val, span=span))
        elif step_sign < 0:
            ctx.emit(BinaryOp(dst=cond_tmp, op=">=", left=loop_var, right=end_val, span=span))
        else:
            # Dynamic step sign: `(step > 0 and i <= end) or (step < 0 and i >= end)`
            pos_bb = ctx.new_block("for_step_pos")
            neg_bb = ctx.new_block("for_step_neg")
            step_pos_cond = ctx.new_temp()
            ctx.emit(
                BinaryOp(dst=step_pos_cond, op=">", left=step_val, right=Const(0, "number"), span=span)
            )
            ctx.terminate(
                Branch(cond=step_pos_cond, true_target=pos_bb.id, false_target=neg_bb.id, span=span)
            )

            ctx.switch_to(pos_bb)
            ctx.emit(BinaryOp(dst=cond_tmp, op="<=", left=loop_var, right=end_val, span=span))
            ctx.terminate(
                Branch(cond=cond_tmp, true_target=body_bb.id, false_target=exit_bb.id, span=span)
            )

            ctx.switch_to(neg_bb)
            ctx.emit(BinaryOp(dst=cond_tmp, op=">=", left=loop_var, right=end_val, span=span))
            ctx.terminate(
                Branch(cond=cond_tmp, true_target=body_bb.id, false_target=exit_bb.id, span=span)
            )

        if step_sign != 0:
            ctx.terminate(
                Branch(cond=cond_tmp, true_target=body_bb.id, false_target=exit_bb.id, span=span)
            )

        ctx.switch_to(body_bb)
        ctx.break_targets.append(exit_bb.id)
        self._lower_block_node(ctx, body, new_scope=False)
        ctx.break_targets.pop()

        if not ctx.current_bb.is_terminated:
            next_tmp = ctx.new_temp()
            ctx.emit(BinaryOp(dst=next_tmp, op="+", left=loop_var, right=step_val, span=span))
            ctx.emit(Assign(dst=loop_var, src=next_tmp, span=span))
            ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.pop_scope()
        ctx.switch_to(exit_bb)

    def _lower_for_generic(
        self,
        ctx: _FuncCtx,
        clause: Node,
        body: Node | None,
        span: SourceSpan,
    ) -> None:
        var_list = None
        expr_list = None
        for child in clause.named_children:
            if child.type == "variable_list":
                var_list = child
            elif child.type == "expression_list":
                expr_list = child

        # Evaluate iterator expressions once before entering loop (preserves `input:iter()` / `pairs(t)`)
        iter_fn = ctx.new_temp("%iter_fn")
        iter_state = ctx.new_temp("%iter_st")
        iter_ctrl = ctx.new_temp("%iter_ctrl")

        exprs = [c for c in expr_list.named_children if c.type != "comment"] if expr_list else []
        if len(exprs) == 1 and exprs[0].type == "function_call":
            self._lower_function_call(ctx, exprs[0], dsts=(iter_fn, iter_state, iter_ctrl))
        else:
            vals = [self._lower_expr(ctx, e) for e in exprs]
            ctx.emit(Assign(dst=iter_fn, src=vals[0] if len(vals) > 0 else Const(None, "nil"), span=span))
            ctx.emit(Assign(dst=iter_state, src=vals[1] if len(vals) > 1 else Const(None, "nil"), span=span))
            ctx.emit(Assign(dst=iter_ctrl, src=vals[2] if len(vals) > 2 else Const(None, "nil"), span=span))

        header_bb = ctx.new_block("for_in_header")
        body_bb = ctx.new_block("for_in_body")
        exit_bb = ctx.new_block("for_in_exit")

        ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.push_scope()
        ctx.switch_to(header_bb)
        loop_vars: list[Var] = []
        if var_list is not None:
            for v in var_list.named_children:
                if v.type == "identifier":
                    loop_vars.append(ctx.declare_local(_node_text(v)))
        if not loop_vars:
            loop_vars.append(ctx.new_temp("%iter_v"))

        ctx.emit(
            Call(
                dsts=tuple(loop_vars),
                callee=iter_fn,
                args=(iter_state, iter_ctrl),
                span=span,
            )
        )
        ctx.emit(Assign(dst=iter_ctrl, src=loop_vars[0], span=span))
        # Lua 5.4 §3.3.5: generic `for` terminates ONLY when the first loop variable is `nil`
        # (a `false` key/value does NOT end iteration).
        not_nil_tmp = ctx.new_temp("%iter_cond")
        ctx.emit(
            BinaryOp(
                dst=not_nil_tmp,
                op="~=",
                left=loop_vars[0],
                right=Const(None, "nil"),
                span=span,
            )
        )
        ctx.terminate(
            Branch(cond=not_nil_tmp, true_target=body_bb.id, false_target=exit_bb.id, span=span)
        )

        ctx.switch_to(body_bb)
        ctx.break_targets.append(exit_bb.id)
        self._lower_block_node(ctx, body, new_scope=False)
        ctx.break_targets.pop()

        if not ctx.current_bb.is_terminated:
            ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.pop_scope()
        ctx.switch_to(exit_bb)

    def _lower_while_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        cond_node = node.child_by_field_name("condition")
        body_node = node.child_by_field_name("body")

        header_bb = ctx.new_block("while_header")
        body_bb = ctx.new_block("while_body")
        exit_bb = ctx.new_block("while_exit")

        ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.switch_to(header_bb)
        cond_val = self._lower_expr(ctx, cond_node) if cond_node is not None else Const(True, "bool")
        ctx.terminate(Branch(cond=cond_val, true_target=body_bb.id, false_target=exit_bb.id, span=span))

        ctx.switch_to(body_bb)
        ctx.break_targets.append(exit_bb.id)
        self._lower_block_node(ctx, body_node, new_scope=True)
        ctx.break_targets.pop()
        if not ctx.current_bb.is_terminated:
            ctx.terminate(Jump(target=header_bb.id, span=span))

        ctx.switch_to(exit_bb)

    def _lower_repeat_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        body_node = node.child_by_field_name("body")
        cond_node = node.child_by_field_name("condition")

        body_bb = ctx.new_block("repeat_body")
        exit_bb = ctx.new_block("repeat_exit")

        ctx.terminate(Jump(target=body_bb.id, span=span))

        ctx.switch_to(body_bb)
        ctx.push_scope()
        ctx.break_targets.append(exit_bb.id)
        if body_node is not None:
            self._lower_block_children(ctx, body_node.children, repeat_body=True)
        ctx.break_targets.pop()

        if not ctx.current_bb.is_terminated:
            cond_val = self._lower_expr(ctx, cond_node) if cond_node is not None else Const(True, "bool")
            # `repeat ... until cond`: exits when cond is truthy
            ctx.terminate(Branch(cond=cond_val, true_target=exit_bb.id, false_target=body_bb.id, span=span))
        ctx.pop_scope()
        ctx.switch_to(exit_bb)

    def _lower_return_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        expr_list = None
        for child in node.named_children:
            if child.type == "expression_list":
                expr_list = child
                break

        ret_vals: list[Operand] = []
        first_expr_node: Node | None = None
        if expr_list is not None:
            exprs = [c for c in expr_list.named_children if c.type != "comment"]
            if exprs:
                first_expr_node = exprs[0]
            for index, e in enumerate(exprs):
                if e.type == "vararg_expression" and index == len(exprs) - 1:
                    ret_vals.append(Vararg(spread=True))
                else:
                    ret_vals.append(self._lower_expr(ctx, e))

        # Record module-level export metadata for Lifecycle Harness
        if ctx.is_top_level and first_expr_node is not None and ret_vals:
            first_val = ret_vals[0]
            if first_expr_node.type == "table_constructor":
                self.module.exported_kind = "table_literal"
                if isinstance(first_val, Var):
                    self.module.exported_var = first_val.name
            elif first_expr_node.type == "function_definition" and isinstance(first_val, FuncRef):
                self.module.exported_kind = "function"
                self.module.exported_func_id = first_val.func_id
            elif first_expr_node.type == "identifier" and isinstance(first_val, Var):
                self.module.exported_var = first_val.name
                vkind = self._top_var_kinds.get(first_val)
                if vkind == "function":
                    self.module.exported_kind = "function"
                    self.module.exported_func_id = self._top_var_func_ids.get(first_val)
                elif vkind == "table":
                    self.module.exported_kind = "table_var"
                else:
                    self.module.exported_kind = "unknown"
            else:
                self.module.exported_kind = "unknown"

        ctx.terminate(Return(values=tuple(ret_vals), span=span))

    def _lower_break_statement(self, ctx: _FuncCtx, node: Node) -> None:
        span = self._span(node)
        if ctx.break_targets:
            ctx.terminate(Jump(target=ctx.break_targets[-1], span=span))
        else:
            self.module.unsupported_count += 1
            self.module.degraded_control_flow_count += 1
            ctx.func.has_degraded_control_flow = True
            ctx.emit(UnsupportedStmt(kind="stray_break", raw_text=_node_text(node), span=span))

    # -----------------------------------------------------------------------
    # Expressions
    # -----------------------------------------------------------------------

    def _lower_expr(self, ctx: _FuncCtx, node: Node) -> Operand:
        ntype = node.type

        if ntype == "identifier":
            return ctx.resolve_var(_node_text(node))
        if ntype == "nil":
            return Const(None, "nil")
        if ntype == "true":
            return Const(True, "bool")
        if ntype == "false":
            return Const(False, "bool")
        if ntype == "number":
            return Const(_parse_number(_node_text(node)), "number")
        if ntype == "string":
            raw_bytes = _extract_string_bytes(node)
            value = raw_bytes.decode("utf-8", errors="backslashreplace")
            return Const(value, "string", raw_bytes=raw_bytes)
        if ntype == "vararg_expression":
            return Vararg()
        if ntype == "parenthesized_expression":
            for child in node.named_children:
                if child.type != "comment":
                    return self._lower_expr(ctx, child)
            return Const(None, "nil")

        if ntype == "unary_expression":
            op_node = node.child_by_field_name("operator")
            operand_node = node.child_by_field_name("operand")
            op = _node_text(op_node)
            operand = self._lower_expr(ctx, operand_node) if operand_node else Const(None, "nil")
            dst = ctx.new_temp()
            ctx.emit(UnaryOp(dst=dst, op=op, operand=operand, span=self._span(node)))
            return dst

        if ntype == "binary_expression":
            return self._lower_binary_expr(ctx, node)

        if ntype == "dot_index_expression":
            table_node = node.child_by_field_name("table")
            field_node = node.child_by_field_name("field")
            base = self._lower_expr(ctx, table_node) if table_node else Const(None, "nil")
            dst = ctx.new_temp()
            ctx.emit(GetField(dst=dst, base=base, field=_node_text(field_node), span=self._span(node)))
            return dst

        if ntype == "bracket_index_expression":
            table_node = node.child_by_field_name("table")
            field_node = node.child_by_field_name("field")
            base = self._lower_expr(ctx, table_node) if table_node else Const(None, "nil")
            dst = ctx.new_temp()
            span = self._span(node)
            if field_node is not None and field_node.type == "string":
                ctx.emit(GetField(dst=dst, base=base, field=_extract_string_value(field_node), span=span))
            else:
                idx = self._lower_expr(ctx, field_node) if field_node else Const(None, "nil")
                ctx.emit(GetIndex(dst=dst, base=base, index=idx, span=span))
            return dst

        if ntype == "table_constructor":
            return self._lower_table_constructor(ctx, node)

        if ntype == "function_call":
            dst = ctx.new_temp()
            self._lower_function_call(ctx, node, dsts=(dst,))
            return dst

        if ntype == "function_definition":
            self._anon_counter += 1
            base_name = f"{self.module_name}.<anon_{self._anon_counter}>"
            func_id = self._build_subfunction(
                parent_ctx=ctx,
                base_name=base_name,
                params_node=node.child_by_field_name("parameters"),
                body_node=node.child_by_field_name("body"),
                is_anonymous=True,
                is_method=False,
                span=self._span(node),
            )
            return FuncRef(func_id=func_id)

        self.module.unsupported_count += 1
        return OpaqueExpr(reason=ntype, raw_text=_node_text(node))

    def _lower_binary_expr(self, ctx: _FuncCtx, node: Node) -> Operand:
        """Drive suspended operands iteratively for both left- and right-deep chains."""
        stack = [self._binary_frame(ctx, node)]
        value = None
        while stack:
            try:
                child = next(stack[-1]) if value is None else stack[-1].send(value)
            except StopIteration as done:
                value = done.value
                stack.pop()
                continue
            if child is not None and child.type == "binary_expression":
                stack.append(self._binary_frame(ctx, child))
                value = None
            else:
                value = self._lower_expr(ctx, child) if child is not None else Const(None, "nil")
        assert value is not None
        return value

    def _binary_frame(
        self, ctx: _FuncCtx, node: Node
    ) -> Generator[Node | None, Operand, Operand]:
        op = _node_text(node.child_by_field_name("operator"))
        span = self._span(node)
        lhs = yield node.child_by_field_name("left")
        if op not in ("or", "and"):
            rhs = yield node.child_by_field_name("right")
            dst = ctx.new_temp()
            ctx.emit(BinaryOp(dst=dst, op=op, left=lhs, right=rhs, span=span))
            return dst

        # Short-circuit results retain the selected operand's value.
        res = ctx.new_temp(f"%{op}")
        lhs_bb = ctx.new_block(f"{op}_lhs")
        rhs_bb = ctx.new_block(f"{op}_rhs")
        merge_bb = ctx.new_block(f"{op}_merge")
        yes, no = (lhs_bb, rhs_bb) if op == "or" else (rhs_bb, lhs_bb)
        ctx.terminate(Branch(cond=lhs, true_target=yes.id, false_target=no.id, span=span))
        ctx.switch_to(lhs_bb)
        ctx.emit(Assign(dst=res, src=lhs, span=span))
        ctx.terminate(Jump(target=merge_bb.id, span=span))
        ctx.switch_to(rhs_bb)
        rhs = yield node.child_by_field_name("right")
        ctx.emit(Assign(dst=res, src=rhs, span=span))
        ctx.terminate(Jump(target=merge_bb.id, span=span))
        ctx.switch_to(merge_bb)
        return res

    def _lower_table_constructor(self, ctx: _FuncCtx, node: Node) -> Var:
        span = self._span(node)
        tbl = ctx.new_temp("%tbl")
        ctx.emit(NewTable(dst=tbl, site_id=self._next_table_site(node), span=span))

        array_index = 1
        for child in node.named_children:
            if child.type != "field":
                continue
            fspan = self._span(child)
            name_node = child.child_by_field_name("name")
            val_node = child.child_by_field_name("value")
            val = self._lower_expr(ctx, val_node) if val_node is not None else Const(None, "nil")

            if name_node is None:
                ctx.emit(SetIndex(base=tbl, index=Const(array_index, "number"), value=val, span=fspan))
                array_index += 1
            elif name_node.type == "identifier":
                ctx.emit(SetField(base=tbl, field=_node_text(name_node), value=val, span=fspan))
            elif name_node.type == "string":
                ctx.emit(SetField(base=tbl, field=_extract_string_value(name_node), value=val, span=fspan))
            else:
                key = self._lower_expr(ctx, name_node)
                ctx.emit(SetIndex(base=tbl, index=key, value=val, span=fspan))

        return tbl

    def _lower_function_call(
        self,
        ctx: _FuncCtx,
        node: Node,
        *,
        dsts: tuple[Var, ...],
    ) -> None:
        span = self._span(node)
        name_node = node.child_by_field_name("name")
        args_node = node.child_by_field_name("arguments")

        # Lower arguments
        arg_vals: list[Operand] = []
        if args_node is not None:
            if args_node.type in ("string", "table_constructor"):
                arg_vals.append(self._lower_expr(ctx, args_node))
            else:
                args = [arg for arg in args_node.named_children if arg.type != "comment"]
                for index, arg in enumerate(args):
                    if arg.type == "vararg_expression" and index == len(args) - 1:
                        arg_vals.append(Vararg(spread=True))
                    else:
                        arg_vals.append(self._lower_expr(ctx, arg))

        if name_node is None:
            ctx.emit(
                Call(
                    dsts=dsts,
                    callee=OpaqueExpr("missing_callee"),
                    args=tuple(arg_vals),
                    span=span,
                )
            )
            return

        # Method call `obj:m(a)` -> evaluate `obj` ONCE into receiver, lookup `m`, pass `(recv, a)`
        if name_node.type == "method_index_expression":
            table_node = name_node.child_by_field_name("table")
            method_node = name_node.child_by_field_name("method")
            method_name = _node_text(method_node)

            raw_recv = self._lower_expr(ctx, table_node) if table_node else Const(None, "nil")
            if isinstance(raw_recv, Var):
                recv: Operand = raw_recv
            else:
                recv_tmp = ctx.new_temp("%recv")
                ctx.emit(Assign(dst=recv_tmp, src=raw_recv, span=span))
                recv = recv_tmp

            callee_tmp = ctx.new_temp("%mfn")
            ctx.emit(GetField(dst=callee_tmp, base=recv, field=method_name, span=span))
            ctx.emit(
                Call(
                    dsts=dsts,
                    callee=callee_tmp,
                    args=(recv, *arg_vals),
                    is_method=True,
                    method_name=method_name,
                    receiver=recv,
                    span=span,
                )
            )
            return

        callee = self._lower_expr(ctx, name_node)
        ctx.emit(
            Call(
                dsts=dsts,
                callee=callee,
                args=tuple(arg_vals),
                is_method=False,
                span=span,
            )
        )


def build_ir_from_parse_result(
    parse_result: ParseResult,
    module_name: str | None = None,
) -> IRModule:
    """Build an IRModule from an already-parsed Lua file."""
    return CFGBuilder(parse_result, module_name=module_name).build()


def build_ir_from_source(
    source: str | bytes,
    filename: str = "<memory>",
    module_name: str | None = None,
) -> IRModule:
    """Parse Lua source text and build its IRModule."""
    parsed = parse_lua_source(source, filename=filename)
    return build_ir_from_parse_result(parsed, module_name=module_name)


def build_ir_from_file(path: Path, module_name: str | None = None) -> IRModule:
    """Read, parse, and build an IRModule for a `.lua` file on disk."""
    parsed = parse_lua_file(path)
    return build_ir_from_parse_result(parsed, module_name=module_name or path.stem)
