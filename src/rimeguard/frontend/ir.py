"""Three-Address Code (TAC) IR and Control Flow Graph (CFG) data structures."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from rimeguard.frontend.parser import SourceSpan

# ---------------------------------------------------------------------------
# Operands (Values)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Var:
    """Variable or compiler-generated temporary."""

    name: str
    is_temp: bool = False
    is_global: bool = False
    is_upvalue: bool = False
    owner_func: str | None = None

    def pretty(self) -> str:
        return self.name


@dataclass(frozen=True)
class Const:
    """Lua constant literal."""

    value: int | float | str | bool | None
    kind: Literal["nil", "bool", "number", "string"]
    raw_bytes: bytes | None = None  # Exact Lua string bytes when lowered from source

    def pretty(self) -> str:
        if self.kind == "nil":
            return "nil"
        if self.kind == "bool":
            return "true" if self.value else "false"
        if self.kind == "string":
            return repr(self.value)
        return str(self.value)


@dataclass(frozen=True)
class FuncRef:
    """Reference to an IRFunction (named or anonymous closure)."""

    func_id: str

    def pretty(self) -> str:
        return f"&{self.func_id}"


@dataclass(frozen=True)
class Vararg:
    """One value from Lua's vararg pack, indexed from zero."""

    index: int = 0
    spread: bool = False

    @property
    def slot(self) -> Var:
        return Var("%varargs" if self.spread else f"%vararg{self.index + 1}", is_temp=True)

    def pretty(self) -> str:
        return "..." if self.spread else f"...[{self.index + 1}]"


@dataclass(frozen=True)
class OpaqueExpr:
    """Conservative placeholder for unsupported or unparseable expressions."""

    reason: str
    raw_text: str = ""

    def pretty(self) -> str:
        return f"<opaque:{self.reason}>"


Operand = Var | Const | FuncRef | Vararg | OpaqueExpr


def adjusted_values(values: tuple[Operand, ...], count: int) -> Iterator[Operand]:
    """Expand an unparenthesized trailing vararg to the number of values consumed."""
    for index, operand in enumerate(values[:count]):
        if isinstance(operand, Vararg) and operand.spread:
            yield from (Vararg(i) for i in range(count - index))
            return
        yield operand


# ---------------------------------------------------------------------------
# TAC Instructions (non-terminating statements inside a BasicBlock)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Assign:
    """Simple copy: dst = src."""

    dst: Var
    src: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.dst.pretty()} = {self.src.pretty()}"


@dataclass(frozen=True)
class UnaryOp:
    """Unary operation: dst = op operand."""

    dst: Var
    op: str
    operand: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        sep = " " if self.op.isalpha() else ""
        return f"{self.dst.pretty()} = {self.op}{sep}{self.operand.pretty()}"


@dataclass(frozen=True)
class BinaryOp:
    """Binary operation: dst = left op right (excluding short-circuit and/or)."""

    dst: Var
    op: str
    left: Operand
    right: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.dst.pretty()} = {self.left.pretty()} {self.op} {self.right.pretty()}"


@dataclass(frozen=True)
class NewTable:
    """Table allocation site: dst = new_table(site_id)."""

    dst: Var
    site_id: str
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.dst.pretty()} = new_table({self.site_id})"


@dataclass(frozen=True)
class GetField:
    """Static field read: dst = base.field."""

    dst: Var
    base: Operand
    field: str
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.dst.pretty()} = {self.base.pretty()}.{self.field}"


@dataclass(frozen=True)
class SetField:
    """Static field write: base.field = value."""

    base: Operand
    field: str
    value: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.base.pretty()}.{self.field} = {self.value.pretty()}"


@dataclass(frozen=True)
class GetIndex:
    """Dynamic index read: dst = base[index]."""

    dst: Var
    base: Operand
    index: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.dst.pretty()} = {self.base.pretty()}[{self.index.pretty()}]"


@dataclass(frozen=True)
class SetIndex:
    """Dynamic index write: base[index] = value."""

    base: Operand
    index: Operand
    value: Operand
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"{self.base.pretty()}[{self.index.pretty()}] = {self.value.pretty()}"


@dataclass(frozen=True)
class Call:
    """Function or method call: dsts = callee(args...)."""

    dsts: tuple[Var, ...]
    callee: Operand
    args: tuple[Operand, ...]
    is_method: bool = False
    method_name: str | None = None
    receiver: Operand | None = None
    span: SourceSpan | None = None

    def pretty(self) -> str:
        args_str = ", ".join(a.pretty() for a in self.args)
        call_str = f"{self.callee.pretty()}({args_str})"
        if self.dsts:
            lhs = ", ".join(d.pretty() for d in self.dsts)
            return f"{lhs} = {call_str}"
        return call_str


@dataclass(frozen=True)
class UnsupportedStmt:
    """Conservative placeholder for unsupported Lua syntax (never crashes)."""

    kind: str
    raw_text: str = ""
    span: SourceSpan | None = None

    def pretty(self) -> str:
        snippet = self.raw_text.replace("\n", " ").strip()
        if len(snippet) > 40:
            snippet = snippet[:37] + "..."
        return f"<unsupported:{self.kind} {snippet!r}>" if snippet else f"<unsupported:{self.kind}>"


Instruction = (
    Assign
    | UnaryOp
    | BinaryOp
    | NewTable
    | GetField
    | SetField
    | GetIndex
    | SetIndex
    | Call
    | UnsupportedStmt
)


# ---------------------------------------------------------------------------
# Terminators (last instruction of every BasicBlock)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Jump:
    """Unconditional jump to target block ID."""

    target: int
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"goto BB{self.target}"


@dataclass(frozen=True)
class Branch:
    """Conditional branch: if truthy(cond) goto true_target else false_target."""

    cond: Operand
    true_target: int
    false_target: int
    span: SourceSpan | None = None

    def pretty(self) -> str:
        return f"if {self.cond.pretty()} then BB{self.true_target} else BB{self.false_target}"


@dataclass(frozen=True)
class Return:
    """Return zero or more values from the current function."""

    values: tuple[Operand, ...] = ()
    span: SourceSpan | None = None

    def pretty(self) -> str:
        if not self.values:
            return "return"
        return "return " + ", ".join(v.pretty() for v in self.values)


@dataclass(frozen=True)
class Exit:
    """Implicit function exit (fall-through return nil)."""

    span: SourceSpan | None = None

    def pretty(self) -> str:
        return "exit"


Terminator = Jump | Branch | Return | Exit


# ---------------------------------------------------------------------------
# CFG Containers
# ---------------------------------------------------------------------------


@dataclass
class BasicBlock:
    """A single basic block in a function's CFG."""

    id: int
    label: str = ""
    instructions: list[Instruction] = field(default_factory=list)
    terminator: Terminator | None = None

    @property
    def is_terminated(self) -> bool:
        return self.terminator is not None

    def successors(self) -> list[int]:
        if isinstance(self.terminator, Jump):
            return [self.terminator.target]
        if isinstance(self.terminator, Branch):
            if self.terminator.true_target == self.terminator.false_target:
                return [self.terminator.true_target]
            return [self.terminator.true_target, self.terminator.false_target]
        return []


@dataclass
class IRFunction:
    """Control Flow Graph for a single Lua function (or module top-level / synthetic harness)."""

    func_id: str
    name: str
    params: list[str] = field(default_factory=list)
    has_vararg: bool = False
    blocks: list[BasicBlock] = field(default_factory=list)
    entry_id: int = 0
    is_anonymous: bool = False
    is_method: bool = False
    is_synthetic: bool = False
    captured_vars: set[str] = field(default_factory=set)
    has_degraded_control_flow: bool = False
    span: SourceSpan | None = None

    def get_block(self, block_id: int) -> BasicBlock:
        return self.blocks[block_id]

    def successors(self, block_id: int) -> list[int]:
        return self.blocks[block_id].successors()

    def predecessors(self) -> dict[int, list[int]]:
        preds: dict[int, list[int]] = {bb.id: [] for bb in self.blocks}
        for bb in self.blocks:
            for succ in bb.successors():
                if succ in preds:
                    preds[succ].append(bb.id)
        return preds

    def instruction_count(self) -> int:
        return sum(len(bb.instructions) for bb in self.blocks)


@dataclass
class IRModule:
    """Complete IR for a parsed Lua file."""

    module_name: str
    file_path: str
    functions: dict[str, IRFunction] = field(default_factory=dict)
    top_level_id: str = ""
    top_level_locals: set[str] = field(default_factory=set)
    exported_kind: Literal["table_var", "table_literal", "function", "unknown", "none"] = "none"
    exported_var: str | None = None
    exported_func_id: str | None = None
    harness_id: str | None = None
    syntax_error_count: int = 0
    degraded_control_flow_count: int = 0
    unsupported_count: int = 0
    warnings: list[str] = field(default_factory=list)

    def get_function(self, func_id: str) -> IRFunction:
        return self.functions[func_id]

    def total_blocks(self) -> int:
        return sum(len(fn.blocks) for fn in self.functions.values())

    def total_instructions(self) -> int:
        return sum(fn.instruction_count() for fn in self.functions.values())
