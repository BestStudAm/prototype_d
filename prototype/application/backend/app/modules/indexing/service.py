import hashlib
import json
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.interfaces import EmbeddingProfile, ProviderFailure, estimate_tokens
from app.ai.jobs import raise_provider_failure
from app.ai.service import AIService
from app.modules.analysis.models import CodeSymbol
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.indexing.chunker import chunks
from app.modules.indexing.models import ChunkEmbedding, CodeChunk
from app.modules.projects.models import Project
from app.worker import Handler, JobContext, JobRejected, Publication


def embedding_profile(profile: EmbeddingProfile) -> str:
    return json.dumps([profile.provider, profile.model, profile.dimensions, profile.preprocessing],
                      separators=(",", ":"))


def index_handler(ai: AIService) -> Handler:
    def handle(context: JobContext, payload: dict[str, Any]) -> Publication:
        snapshot_id = UUID(payload["snapshot_id"])
        profile = embedding_profile(ai.embedding.profile)
        with context.read_session() as db:
            snapshot = db.get(ProjectSnapshot, snapshot_id)
            if snapshot is None or snapshot.status not in {"analyzed", "ready"}:
                raise JobRejected("Для индекса нужен завершённый анализ снимка.")
            if snapshot.status == "ready":
                return Publication(lambda _: {"snapshot_id": str(snapshot_id), "status": "ready"})
            project_id = snapshot.project_id
            files = list(db.scalars(select(SourceFile).where(SourceFile.snapshot_id == snapshot_id)))
            symbols = list(db.scalars(select(CodeSymbol).where(CodeSymbol.snapshot_id == snapshot_id)))
        by_file: dict[UUID, list[CodeSymbol]] = defaultdict(list)
        for symbol in symbols:
            by_file[symbol.file_id].append(symbol)
        pieces = [piece for file in files for piece in chunks(file, by_file[file.id])]
        if not symbols or not pieces or len(pieces) > 5000:
            raise JobRejected("Индекс пуст или превышает лимит в 5000 фрагментов.")

        def key(text: str) -> str:
            return hashlib.sha256(ai.embedding.document_input(text).encode()).hexdigest()

        items = {key(p.content): p.content for p in pieces}
        with context.read_session() as db:
            cached = dict(db.execute(select(ChunkEmbedding.input_hash, ChunkEmbedding.id).where(
                ChunkEmbedding.project_id == project_id, ChunkEmbedding.profile == profile,
                ChunkEmbedding.input_hash.in_(items),
            )).tuples().all())
        missing = [digest for digest in items if digest not in cached]
        reused = len(cached)
        context.progress(5 + 80 * reused // len(items))
        try:
            for i in range(0, len(missing), 12):
                group = missing[i:i + 12]
                embeddings = ai.embed_documents(
                    [items[k] for k in group], context.attempt.job_id, wait=context.wait_for_provider,
                )
                if len(embeddings) != len(group):
                    raise ProviderFailure("invalid_embeddings")
                percent = 5 + 80 * (reused + i + len(group)) // len(items)
                with context.checkpoint(percent) as db:
                    for digest, vector in zip(group, embeddings, strict=True):
                        found = db.scalar(insert(ChunkEmbedding).values(
                            project_id=project_id, profile=profile, input_hash=digest, vector=vector,
                        ).on_conflict_do_nothing(constraint="uq_embedding_cache").returning(ChunkEmbedding.id))
                        cached[digest] = found or db.execute(select(ChunkEmbedding.id).where(
                            ChunkEmbedding.project_id == project_id, ChunkEmbedding.profile == profile,
                            ChunkEmbedding.input_hash == digest,
                        )).scalar_one()
        except ProviderFailure as error:
            raise_provider_failure(error)

        def publish(db: Session) -> dict[str, Any]:
            locked = db.get(ProjectSnapshot, snapshot_id, with_for_update=True)
            if locked is None:
                raise JobRejected("Снимок удалён.")
            if locked.status == "ready":
                return {"snapshot_id": str(snapshot_id), "status": "ready"}
            db.add_all([
                CodeChunk(
                    project_id=project_id, snapshot_id=snapshot_id, file_id=p.file_id,
                    symbol_id=p.symbol_id, embedding_id=cached[key(p.content)], start_line=p.start,
                    end_line=p.end, content=p.content, search_text=p.search_text,
                    size_estimate=estimate_tokens(p.content),
                ) for p in pieces
            ])
            project = db.get(Project, project_id, with_for_update=True)
            if project is None:
                raise JobRejected("Проект удалён.")
            current = db.get(ProjectSnapshot, project.active_snapshot_id) if project.active_snapshot_id else None
            if current is None or (locked.created_at, locked.id) >= (current.created_at, current.id):
                project.active_snapshot_id = snapshot_id
                project.status = "ready"
            locked.status = "ready"
            locked.indexed_at = db.execute(select(func.now())).scalar_one()
            locked.embedding_profile = profile
            return {"snapshot_id": str(snapshot_id), "status": "ready", "chunks": len(pieces),
                    "reused_embeddings": reused}

        return Publication(publish)

    return handle
