from collections import defaultdict
from dataclasses import dataclass

from app.modules.analysis.base import AnalysisResult, Reference, Symbol

SymbolId = tuple[str, str]  # path, file-local key


@dataclass(frozen=True)
class Relation:
    source: SymbolId
    target: SymbolId
    kind: str
    line: int
    confidence: str


@dataclass(frozen=True)
class Unresolved:
    source: SymbolId
    expression: str
    kind: str
    line: int
    reason: str


def resolve(results: list[AnalysisResult]) -> tuple[list[Relation], list[Unresolved]]:
    names: dict[str, list[SymbolId]] = defaultdict(list)
    declared: dict[SymbolId, Symbol] = {}
    imports: dict[SymbolId, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for result in results:
        for symbol in result.symbols:
            sid = (result.path, symbol.key)
            declared[sid] = symbol
            names[symbol.qualified_name].append(sid)
        for ref in result.references:
            if ref.kind == "IMPORTS" and ref.alias:
                imports[(result.path, ref.source)][ref.alias].append(ref.expression)

    def candidates(result: AnalysisResult, ref: Reference) -> tuple[list[SymbolId], str]:
        if ref.kind == "IMPORTS":
            return names[ref.expression], "resolved"
        origin = declared[result.path, ref.source]
        head, _, tail = ref.expression.partition(".")
        if (
            ref.kind == "CALLS" and head in {"self", "cls"} and "." not in tail
            and origin.kind in {"method", "property"} and origin.parent is not None
            and origin.parameters and origin.parameters[0].name == head
        ):
            parent = declared[result.path, origin.parent]
            return names[f"{parent.qualified_name}.{tail}"], "inferred"
        if not head.isidentifier():
            return [], "dynamic"
        current: Symbol | None = origin
        if ref.kind == "INHERITS":
            current = declared.get((result.path, origin.parent or ""))
        while current is not None:
            if head in result.bindings.get(current.key, set()) or "*" in imports[result.path, current.key]:
                return [], "shadowed"
            direct = names[f"{current.qualified_name}.{ref.expression}"]
            matching_aliases = imports[result.path, current.key].get(head, [])
            if matching_aliases:
                if len(matching_aliases) != 1 or direct:
                    return [], "ambiguous"
                alias = matching_aliases[0]
                if tail:
                    if alias.startswith(f"{head}.") and tail.startswith(alias[len(head) + 1:]):
                        return names[ref.expression], "resolved"
                    alias = f"{alias}.{tail}"
                return names[alias], "resolved"
            if direct:
                return direct, "resolved"
            parent_key = current.parent
            current = declared.get((result.path, parent_key)) if parent_key else None
            if current is not None and current.kind == "class" and ref.kind == "CALLS":
                current = declared.get((result.path, current.parent or ""))
        return [], "unresolved"

    edges = set()
    unresolved = set()
    for result in results:
        for ref in result.references:
            src = (result.path, ref.source)
            targets, mode = candidates(result, ref)
            if len(targets) == 1:
                edges.add(Relation(src, targets[0], ref.kind, ref.line, mode))
            else:
                reason = "ambiguous" if len(targets) > 1 else (
                    "unresolved" if mode == "resolved" else mode
                )
                unresolved.add(Unresolved(src, ref.expression, ref.kind, ref.line, reason))
    return (
        sorted(edges, key=lambda e: (e.source, e.line, e.kind, e.target)),
        sorted(unresolved, key=lambda e: (e.source, e.line, e.kind, e.expression)),
    )
