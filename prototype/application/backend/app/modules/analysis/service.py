from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Job
from app.modules.analysis.models import CodeRelation, CodeSymbol, UnresolvedReference
from app.modules.analysis.python.parser import PythonAnalyzer
from app.modules.analysis.resolver import resolve
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.jobs.service import enqueue
from app.worker import Handler, JobContext, JobRejected, Publication


def analysis_handler() -> Handler:
    def handle(context: JobContext, payload: dict[str, Any]) -> Publication:
        snapshot_id = UUID(payload["snapshot_id"])
        with context.read_session() as db:
            snapshot = db.get(ProjectSnapshot, snapshot_id)
            if snapshot is None:
                raise JobRejected("Снимок больше не доступен.")
            if snapshot.status != "imported":
                return Publication(lambda _: {"snapshot_id": str(snapshot_id)})
            files = list(db.scalars(select(SourceFile).where(
                SourceFile.snapshot_id == snapshot_id, SourceFile.language == "python"
            ).order_by(SourceFile.relative_path)))
        analyzer = PythonAnalyzer()
        analyses = []
        for i, file in enumerate(files):
            analyses.append(analyzer.analyze(file.relative_path, file.source_text))
            if i % 20 == 0:
                context.progress(5 + i * 75 // max(1, len(files)))
        relations, unresolved = resolve(analyses)
        context.progress(90)

        def publish(db: Session) -> dict[str, Any]:
            snapshot = db.get(ProjectSnapshot, snapshot_id, with_for_update=True)
            if snapshot is None:
                raise JobRejected("Снимок больше не доступен.")
            if snapshot.status != "imported":
                return {"snapshot_id": str(snapshot_id)}
            symbols: dict[tuple[str, str], UUID] = {}
            for file, result in zip(files, analyses, strict=True):
                row = db.get(SourceFile, file.id)
                assert row is not None
                row.parse_status = "failed" if result.diagnostic else "parsed"
                if result.diagnostic:
                    row.parse_error = f"{result.diagnostic.code}:{result.diagnostic.line or 0}"
                for symbol in result.symbols:
                    symbol_id = uuid4()
                    parent_id = symbols.get((file.relative_path, symbol.parent)) if symbol.parent else None
                    symbols[(file.relative_path, symbol.key)] = symbol_id
                    db.add(CodeSymbol(
                        id=symbol_id, snapshot_id=snapshot.id, file_id=file.id, parent_id=parent_id,
                        symbol_key=symbol.key, name=symbol.name, qualified_name=symbol.qualified_name,
                        kind=symbol.kind, signature=symbol.signature, docstring=symbol.docstring,
                        start_line=symbol.start_line, end_line=symbol.end_line, detail={
                            "parameters": [asdict(p) for p in symbol.parameters],
                            "returns": symbol.returns, "bases": list(symbol.bases),
                            "decorators": list(symbol.decorators), "async": symbol.is_async,
                        },
                    ))
            db.flush()
            db.add_all([
                CodeRelation(snapshot_id=snapshot.id, source_id=symbols[edge.source],
                             target_id=symbols[edge.target], kind=edge.kind,
                             line=edge.line, confidence=edge.confidence)
                for edge in relations
            ])
            db.add_all([
                UnresolvedReference(source_id=symbols[ref.source], expression=ref.expression,
                                    kind=ref.kind, line=ref.line, reason=ref.reason)
                for ref in unresolved
            ])
            snapshot.status = "analyzed"
            current_job = db.get(Job, context.attempt.job_id)
            assert current_job is not None
            indexing = enqueue(
                db, user_id=current_job.user_id, project_id=current_job.project_id,
                job_type="index_project", payload={"snapshot_id": str(snapshot_id)},
                idempotency_key=str(snapshot_id),
            )
            return {"snapshot_id": str(snapshot_id), "symbols": len(symbols),
                    "relations": len(relations), "unresolved": len(unresolved),
                    "index_job_id": str(indexing.id)}

        return Publication(publish)

    return handle
