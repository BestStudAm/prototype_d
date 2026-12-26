import ast
from pathlib import PurePosixPath

from app.modules.analysis.base import AnalysisResult, Diagnostic, Parameter, Reference, Symbol

Function = ast.FunctionDef | ast.AsyncFunctionDef


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if len(parts) > 1 and parts[0] == "src":
        parts.pop(0)
    if len(parts) > 1 and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def dotted(expr: ast.AST) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        prefix = dotted(expr.value)
        return f"{prefix}.{expr.attr}" if prefix else None
    return None


class Collector(ast.NodeVisitor):
    def __init__(self, path: str, source: str, node: ast.Module) -> None:
        self.source = source
        self.module = module_name(path)
        self.package = self.module if path.endswith("/__init__.py") else self.module.rpartition(".")[0]
        self.result = AnalysisResult(path)
        module = Symbol(
            self.module, self.module.rsplit(".", 1)[-1], self.module, "module", None,
            1, max(1, len(source.splitlines())), self.module, ast.get_docstring(node),
        )
        self.result.symbols.append(module)
        self.scope = module

    def segment(self, node: ast.AST | None) -> str | None:
        return (ast.get_source_segment(self.source, node) or ast.unparse(node)) if node else None

    def name(self, node: ast.AST) -> str:
        return self.segment(node) or ""

    def parameters(self, args: ast.arguments) -> tuple[Parameter, ...]:
        params = []
        positional = [*args.posonlyargs, *args.args]
        defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults))
        defaults.extend(args.defaults)
        for i, (arg, default) in enumerate(zip(positional, defaults, strict=True)):
            kind = "positional_only" if i < len(args.posonlyargs) else "positional_or_keyword"
            params.append(Parameter(arg.arg, kind, self.segment(arg.annotation), self.segment(default)))
        if args.vararg:
            params.append(Parameter(args.vararg.arg, "vararg", self.segment(args.vararg.annotation), None))
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
            params.append(Parameter(arg.arg, "keyword_only", self.segment(arg.annotation),
                                    self.segment(default)))
        if args.kwarg:
            params.append(Parameter(args.kwarg.arg, "kwarg", self.segment(args.kwarg.annotation), None))
        return tuple(params)

    def signature(self, node: Function | ast.ClassDef) -> str:
        # Header comes from source up to the colon before the suite, including multiline declarations.
        lines = self.source.splitlines(keepends=True)
        body = node.body[0]
        start = lines[node.lineno - 1].encode("utf-8")[node.col_offset:].decode()
        if body.lineno == node.lineno:
            end = lines[node.lineno - 1].encode("utf-8")[node.col_offset:body.col_offset].decode()
        else:
            last = lines[body.lineno - 1].encode("utf-8")[:body.col_offset].decode()
            end = start + "".join(lines[node.lineno:body.lineno - 1]) + last
        # Top-level colon of the suite, not a colon in a type/default or an inline comment.
        import io
        import tokenize
        try:
            tokens = tokenize.generate_tokens(io.StringIO(end).readline)
            depth = 0
            for token in tokens:
                if token.type != tokenize.OP:
                    continue
                if token.string in "([{":
                    depth += 1
                elif token.string in ")]}":
                    depth -= 1
                elif token.string == ":" and depth == 0:
                    row, col = token.start
                    pieces = end.splitlines(keepends=True)
                    return ("".join(pieces[:row - 1]) + pieces[row - 1][:col]).strip()
        except tokenize.TokenError:
            pass
        return end.strip().removesuffix(":")

    def declare(self, node: Function | ast.ClassDef, kind: str) -> None:
        parent = self.scope
        qualified = f"{parent.qualified_name}.{node.name}"
        symbol = Symbol(
            f"{qualified}:{node.lineno}:{node.col_offset}", node.name, qualified, kind, parent.key,
            min([node.lineno, *(v.lineno for v in node.decorator_list)]),
            node.end_lineno or node.lineno,
            self.signature(node), ast.get_docstring(node),
            self.parameters(node.args) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else (),
            self.segment(node.returns) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None,
            tuple(self.name(b) for b in node.bases) if isinstance(node, ast.ClassDef) else (),
            tuple(self.name(d) for d in node.decorator_list), isinstance(node, ast.AsyncFunctionDef),
        )
        self.result.symbols.append(symbol)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                self.result.references.append(Reference(symbol.key, self.name(base), "INHERITS", base.lineno))
        self.scope = symbol
        self.result.bindings[symbol.key] = {p.name for p in symbol.parameters}
        for statement in node.body:
            self.visit(statement)
        self.scope = parent

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def _function(self, node: Function) -> None:
        kind = "function"
        if self.scope.kind == "class":
            kind = "method"
            if any(dotted(d) == "property" or (dotted(d) or "").endswith((".setter", ".getter"))
                   for d in node.decorator_list):
                kind = "property"
        self.declare(node, kind)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.declare(node, "class")

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.result.bindings.setdefault(self.scope.key, set()).add(node.id)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            self.result.references.append(Reference(self.scope.key, alias.name, "IMPORTS",
                                                   alias.lineno, bound))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        package = self.package.split(".") if self.package else []
        prefix = node.module or ""
        if node.level:
            if node.level > len(package):
                prefix = "." * node.level + prefix
            else:
                prefix = ".".join(filter(None, [*package[:len(package) - node.level + 1], prefix]))
        for alias in node.names:
            name = ".".join(filter(None, [prefix, alias.name]))
            self.result.references.append(Reference(self.scope.key, name, "IMPORTS", alias.lineno,
                                                   alias.asname or alias.name))

    def visit_Call(self, node: ast.Call) -> None:
        name = dotted(node.func)
        self.result.references.append(Reference(self.scope.key, name or "<dynamic>", "CALLS", node.lineno))
        self.generic_visit(node)


class PythonAnalyzer:
    def analyze(self, path: str, source: str | bytes) -> AnalysisResult:
        try:
            if isinstance(source, bytes):
                import io
                import tokenize
                source = source.decode(tokenize.detect_encoding(io.BytesIO(source).readline)[0])
            if len(source.encode("utf-8")) > 2_000_000:
                return AnalysisResult(path, diagnostic=Diagnostic("source_too_large", None))
            tree = ast.parse(source, filename=path)
            collector = Collector(path, source, tree)
            collector.visit(tree)
            return collector.result
        except SyntaxError as exc:
            return AnalysisResult(path, diagnostic=Diagnostic("syntax_error", exc.lineno))
        except UnicodeError:
            return AnalysisResult(path, diagnostic=Diagnostic("encoding_error", None))
        except (ValueError, RecursionError, MemoryError):
            return AnalysisResult(path, diagnostic=Diagnostic("parse_limit", None))
