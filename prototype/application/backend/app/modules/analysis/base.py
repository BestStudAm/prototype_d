from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Parameter:
    name: str
    kind: str
    annotation: str | None
    default: str | None


@dataclass(frozen=True)
class Symbol:
    key: str
    name: str
    qualified_name: str
    kind: str
    parent: str | None
    start_line: int
    end_line: int
    signature: str
    docstring: str | None = None
    parameters: tuple[Parameter, ...] = ()
    returns: str | None = None
    bases: tuple[str, ...] = ()
    decorators: tuple[str, ...] = ()
    is_async: bool = False


@dataclass(frozen=True)
class Reference:
    source: str
    expression: str
    kind: str
    line: int
    alias: str | None = None


@dataclass(frozen=True)
class Diagnostic:
    code: str
    line: int | None


@dataclass
class AnalysisResult:
    path: str
    symbols: list[Symbol] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    bindings: dict[str, set[str]] = field(default_factory=dict)
    diagnostic: Diagnostic | None = None


class LanguageAnalyzer(Protocol):
    def analyze(self, path: str, source: str | bytes) -> AnalysisResult: ...
