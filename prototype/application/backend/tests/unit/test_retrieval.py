from uuid import uuid4

import pytest

from app.ai.interfaces import estimate_tokens
from app.modules.analysis.models import CodeSymbol
from app.modules.git_import.models import SourceFile
from app.modules.indexing.chunker import chunks
from app.modules.retrieval.search import Hit, build_context, fuse


def test_ast_chunks_preserve_short_methods_and_unicode_limit() -> None:
    file_id = uuid4()
    parent = CodeSymbol(id=uuid4(), kind="class", signature="class Demo", name="Demo",
                        qualified_name="Demo", start_line=1, end_line=3)
    method = CodeSymbol(id=uuid4(), parent_id=parent.id, kind="method", signature="def work(self)",
                        name="work", qualified_name="Demo.work", start_line=2, end_line=3)
    source = SourceFile(id=file_id, language="python", relative_path="demo.py",
                        source_text="class Demo:\n    def work(self):\n        return '" + "🧪" * 1200 + "'")
    values = chunks(source, [parent, method])
    assert values and all(estimate_tokens(p.content) <= 1500 for p in values)
    assert all("class Demo" in p.content and "def work" in p.content
               for p in values if p.symbol_id == method.id)
    source.source_text = "class Demo:\n    def work(self):\n        return 2"
    small = [p for p in chunks(source, [parent, method]) if p.symbol_id == method.id]
    assert len(small) == 1 and (small[0].start, small[0].end) == (2, 3)


def test_markdown_boundaries_rrf_and_mandatory_context() -> None:
    file = SourceFile(id=uuid4(), language="markdown", relative_path="README.md",
                      source_text="# One\nIntro\n## Two\nInstructions")
    parts = chunks(file, [])
    assert [(p.start, p.end) for p in parts] == [(1, 2), (3, 4)]
    x, y = uuid4(), uuid4()
    ranks = fuse({"graph": [x, x, y], "lexical": [y]})
    assert ranks[0][0] == y and ranks[0][1] == pytest.approx(1/62 + 1/61)
    hit = Hit(chunk_id=x, symbol_id=None, path="README.md", start_line=1, end_line=2,
              content="example", score=1.0, reasons=["target"])
    assert build_context([hit, hit], 1000) == [hit]
    with pytest.raises(ValueError):
        build_context([hit], 10)
