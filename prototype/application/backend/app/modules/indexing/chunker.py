import ast
import re
from dataclasses import dataclass
from uuid import UUID

from app.ai.interfaces import estimate_tokens
from app.ai.token_budget import bounded, truncate
from app.modules.analysis.models import CodeSymbol
from app.modules.git_import.models import SourceFile


@dataclass(frozen=True)
class Piece:
    file_id: UUID
    symbol_id: UUID | None
    start: int
    end: int
    content: str
    search_text: str


def _parts(lines: list[str], start: int, end: int, header: str) -> list[tuple[int, int, str]]:
    soft_limit = 800 - estimate_tokens(header)
    hard_limit = 1500 - estimate_tokens(header)
    result = []
    stack: list[str] = []
    chunk_start = start
    size = 0
    for pos in range(start, end + 1):
        line = lines[pos - 1]
        n = estimate_tokens(line) + 1
        if stack and size + n > soft_limit:
            result.append((chunk_start, pos - 1, header + "\n".join(stack)))
            stack, size = [], 0
        if n > hard_limit:
            result.extend((pos, pos, header + part) for part in bounded(line, hard_limit))
            continue
        if not stack:
            chunk_start = pos
        stack.append(line)
        size += n
    if stack:
        result.append((chunk_start, end, header + "\n".join(stack)))
    return result


def _ast_blocks(file: SourceFile) -> dict[int, list[int]]:
    try:
        root = ast.parse(file.source_text)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    return {
        min([node.lineno, *(d.lineno for d in node.decorator_list)]):
        sorted({child.lineno for child in node.body})
        for node in ast.walk(root) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def chunks(file: SourceFile, symbols: list[CodeSymbol]) -> list[Piece]:
    lines = file.source_text.split("\n")
    output = []
    if file.language == "markdown":
        borders = sorted({1, len(lines) + 1, *(
            i for i, line in enumerate(lines, 1) if re.match(r"^#{1,6}\s", line)
        )})
        for start, stop in zip(borders, borders[1:]):
            heading = truncate(lines[start - 1], 180) if lines[start - 1].startswith("#") else ""
            for a, b, text in _parts(lines, start, stop - 1, heading + "\n"):
                output.append(Piece(file.id, None, a, b, text, file.relative_path + " " + text))
        return output
    if not symbols:
        return []
    symbols_by_id = {symbol.id: symbol for symbol in symbols}
    blocks = _ast_blocks(file)
    for symbol in symbols:
        end = min(len(lines), symbol.end_line)
        if end < symbol.start_line:
            continue
        parent = symbols_by_id.get(symbol.parent_id) if symbol.parent_id else None
        parent_sig = parent.signature + "\n" if parent is not None and parent.kind == "class" else ""
        header = truncate(parent_sig, 120) + truncate(symbol.signature, 220) + "\n"
        excerpt = "\n".join(lines[symbol.start_line - 1:end])
        if estimate_tokens(header + excerpt) <= 800:
            intervals = [(symbol.start_line, end, header + excerpt)]
        else:
            starts = blocks.get(symbol.start_line, [])
            if symbol.kind == "module":
                starts = [s.start_line for s in symbols if s.parent_id == symbol.id]
            boundaries = sorted({symbol.start_line, end + 1, *(
                start for start in starts if symbol.start_line <= start <= end
            )})
            intervals = [
                part for start, stop in zip(boundaries, boundaries[1:])
                for part in _parts(lines, start, stop - 1, header)
            ]
        for start, stop, piece in intervals:
            output.append(Piece(
                file.id, symbol.id, start, stop, piece,
                f"{symbol.name} {symbol.qualified_name} {file.relative_path} {piece}",
            ))
    return output
