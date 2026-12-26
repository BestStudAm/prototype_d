import re
from collections import defaultdict
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import case, func, literal_column, or_, select
from sqlalchemy.orm import Session

from app.ai.interfaces import estimate_tokens
from app.ai.service import AIService, ProviderWait
from app.modules.analysis.models import CodeSymbol
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.indexing.models import ChunkEmbedding, CodeChunk
from app.modules.indexing.service import embedding_profile
from app.modules.knowledge_graph.query import walk


class Hit(BaseModel):
    chunk_id: UUID
    symbol_id: UUID | None
    path: str
    start_line: int
    end_line: int
    content: str
    score: float
    reasons: list[str]


def fuse(channels: dict[str, list[UUID]]) -> list[tuple[UUID, float, list[str]]]:
    scores: dict[UUID, float] = defaultdict(float)
    reasons: dict[UUID, list[str]] = defaultdict(list)
    for channel, ids in channels.items():
        for rank, item in enumerate(dict.fromkeys(ids), 1):
            scores[item] += 1 / (60 + rank)
            reasons[item].append(channel)
    return sorted(((key, score, reasons[key]) for key, score in scores.items()),
                  key=lambda row: (-row[1], row[0]))


def retrieve(
    db: Session, ai: AIService, snapshot: ProjectSnapshot, query: str, top_k: int,
    target: UUID | None = None, job_id: UUID | None = None,
    *, wait: ProviderWait | None = None,
) -> list[Hit]:
    limit = min(60, top_k * 3)
    scope = (CodeChunk.snapshot_id == snapshot.id, CodeChunk.project_id == snapshot.project_id)
    profile = embedding_profile(ai.embedding.profile)
    if snapshot.embedding_profile != profile:
        raise ValueError("The snapshot must be indexed for the configured embedding profile")
    vector = ai.embed_query(query, job_id, wait=wait)
    semantic = list(db.scalars(select(CodeChunk.id).join(
        ChunkEmbedding, ChunkEmbedding.id == CodeChunk.embedding_id,
    ).where(*scope, ChunkEmbedding.project_id == snapshot.project_id, ChunkEmbedding.profile == profile)
        .order_by(ChunkEmbedding.vector.cosine_distance(vector), CodeChunk.id).limit(limit)))

    terms = re.sub(r"[._/]+", " ", query)
    normalized = func.regexp_replace(CodeChunk.search_text, "[._/]+", " ", "g")
    text_index = func.to_tsvector(literal_column("'simple'"), normalized)
    tsquery = func.websearch_to_tsquery(literal_column("'simple'"), terms)
    exact = or_(func.lower(CodeSymbol.name) == query.casefold(),
                func.lower(CodeSymbol.qualified_name) == query.casefold(),
                func.lower(SourceFile.relative_path) == query.casefold())
    lexical = list(db.scalars(select(CodeChunk.id).join(
        SourceFile, CodeChunk.file_id == SourceFile.id,
    ).outerjoin(CodeSymbol, CodeChunk.symbol_id == CodeSymbol.id).where(
        *scope, or_(exact, text_index.op("@@")(tsquery)),
    ).order_by(case((exact, 1), else_=0).desc(), func.ts_rank(text_index, tsquery).desc(),
               CodeChunk.start_line, CodeChunk.id).limit(limit)))
    mandatory: UUID | None = None
    graph: list[UUID] = []
    if target is not None:
        mandatory = db.scalar(select(CodeChunk.id).where(*scope, CodeChunk.symbol_id == target)
                              .order_by(CodeChunk.start_line, CodeChunk.id).limit(1))
        neighbors = dict.fromkeys(
            edge["id"] for direction in (False, True)
            for edge in walk(db, snapshot.id, target, 2, incoming=direction)
        )
        if neighbors:
            order = {sid: index for index, sid in enumerate(neighbors)}
            rows = db.execute(select(CodeChunk.symbol_id, CodeChunk.id).where(
                *scope, CodeChunk.symbol_id.in_(neighbors),
            ).distinct(CodeChunk.symbol_id).order_by(
                CodeChunk.symbol_id, CodeChunk.start_line, CodeChunk.id
            )).tuples()
            graph = [cid for _, cid in sorted(rows, key=lambda row: order[row[0]])]

    ranked = fuse({"semantic": semantic, "lexical": lexical, "graph": graph})
    if mandatory is not None:
        target_row = next((r for r in ranked if r[0] == mandatory), (mandatory, 0.0, []))
        ranked = [(mandatory, target_row[1], ["target", *target_row[2]]),
                  *(r for r in ranked if r[0] != mandatory)]
    ranked = ranked[:top_k]
    ids = [row[0] for row in ranked]
    chunks = {chunk.id: (chunk, path) for chunk, path in db.execute(
        select(CodeChunk, SourceFile.relative_path).join(SourceFile, SourceFile.id == CodeChunk.file_id)
        .where(*scope, CodeChunk.id.in_(ids))
    )}
    return [
        Hit(chunk_id=cid, symbol_id=chunks[cid][0].symbol_id, path=chunks[cid][1],
            start_line=chunks[cid][0].start_line, end_line=chunks[cid][0].end_line,
            content=chunks[cid][0].content, score=score, reasons=reasons)
        for cid, score, reasons in ranked
    ]


def build_context(hits: list[Hit], budget: int) -> list[Hit]:
    provided: list[Hit] = []
    seen = set()
    for hit in hits:
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        cost = estimate_tokens(hit.model_dump_json()) + 8
        if cost <= budget:
            provided.append(hit)
            budget -= cost
        elif "target" in hit.reasons:
            raise ValueError("The context budget cannot fit the requested target")
    return provided
