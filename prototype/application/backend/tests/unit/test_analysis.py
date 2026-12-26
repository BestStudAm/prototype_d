from app.modules.analysis.python.parser import PythonAnalyzer
from app.modules.analysis.resolver import resolve


def test_ast_preserves_signature_decorators_scope_and_parameters() -> None:
    source = """class Outer:
    class Inner:
        @classmethod
        async def make(cls, a: int, /, b=2, *args, c: str='x', **kw) -> int:
            \"\"\"Description.\"\"\"
            def helper(): return 1
            return helper()
        @property
        def result(self): return 3
"""
    result = PythonAnalyzer().analyze("src/demo/core.py", source)
    assert result.diagnostic is None
    _, outer, inner, make, helper, prop = result.symbols
    assert (make.kind, make.start_line, make.end_line) == ("method", 3, 7)
    assert make.qualified_name == "demo.core.Outer.Inner.make"
    assert make.is_async and make.returns == "int" and make.docstring == "Description."
    assert make.signature.endswith("**kw) -> int")
    assert [p.kind for p in make.parameters] == [
        "positional_only", "positional_only", "positional_or_keyword", "vararg",
        "keyword_only", "kwarg",
    ]
    assert make.parameters[2].default == "2"
    assert helper.kind == "function" and helper.parent == make.key
    assert prop.kind == "property" and inner.parent == outer.key


def test_resolution_of_relative_alias_and_shadowing_without_false_edges() -> None:
    analyzer = PythonAnalyzer()
    support = analyzer.analyze("src/pkg/base.py", "def target(): return 1\nclass Base: pass\n")
    source = analyzer.analyze("src/pkg/users.py", """from .base import target as aliased, Base
def ok(): return aliased()
def shadow(aliased): return aliased()
def dynamic(factory): return factory()()
class User(Base):
    def first(self): return self.second()
    def second(self): return self.first()
""")
    edges, unresolved = resolve([source, support])
    assert {(e.kind, e.line) for e in edges} >= {
        ("CALLS", 2), ("INHERITS", 5), ("CALLS", 6), ("CALLS", 7),
    }
    assert not any(e.kind == "CALLS" and e.line in {3, 4} for e in edges)
    assert {(u.line, u.reason) for u in unresolved} >= {(3, "shadowed"), (4, "dynamic")}
    assert any(e.line == 6 and e.confidence == "inferred" for e in edges)
    assert analyzer.analyze("bad.py", "def f(").diagnostic is not None
    assert analyzer.analyze("latin.py", b"# coding: latin-1\nname = '\\xe9'\n").diagnostic is None
