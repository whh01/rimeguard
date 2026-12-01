"""Tree-sitter Lua frontend parser and AST inventory helpers."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_lua as tslua
from tree_sitter import Language, Node, Parser, Tree

LUA_LANGUAGE = Language(tslua.language())


@dataclass(frozen=True)
class SourceSpan:
    """1-based source location span."""

    file: str
    start_line: int
    start_col: int
    end_line: int
    end_col: int

    @classmethod
    def from_node(cls, file: str, node: Node) -> SourceSpan:
        return cls(
            file=file,
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1] + 1,
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1] + 1,
        )


@dataclass
class ParseResult:
    """Parsed Lua file with syntax error diagnostics and node statistics."""

    path: Path
    source_bytes: bytes
    tree: Tree
    syntax_errors: list[SourceSpan] = field(default_factory=list)
    node_counts: Counter[str] = field(default_factory=Counter)

    @property
    def ok(self) -> bool:
        return len(self.syntax_errors) == 0


def create_lua_parser() -> Parser:
    """Create a configured tree-sitter Lua parser."""
    return Parser(LUA_LANGUAGE)


def parse_lua_source(source: str | bytes, filename: str = "<memory>") -> ParseResult:
    """Parse Lua source text and collect syntax error spans and named AST node counts."""
    source_bytes = source.encode("utf-8") if isinstance(source, str) else source
    parser = create_lua_parser()
    tree = parser.parse(source_bytes)

    errors: list[SourceSpan] = []
    counts: Counter[str] = Counter()

    stack: list[Node] = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.is_named:
            counts[node.type] += 1
        if node.type == "ERROR" or node.is_missing:
            errors.append(SourceSpan.from_node(filename, node))
        # Preserve left-to-right traversal order
        stack.extend(reversed(node.children))

    return ParseResult(
        path=Path(filename),
        source_bytes=source_bytes,
        tree=tree,
        syntax_errors=errors,
        node_counts=counts,
    )


def parse_lua_file(path: Path) -> ParseResult:
    """Read and parse a `.lua` file from disk."""
    data = path.read_bytes()
    return parse_lua_source(data, filename=str(path))


def discover_lua_files(target: Path) -> list[Path]:
    """Return sorted `.lua` files from a single file or recursively from a directory."""
    if target.is_file():
        return [target] if target.suffix == ".lua" else []
    if target.is_dir():
        return sorted(p for p in target.rglob("*.lua") if p.is_file())
    return []
