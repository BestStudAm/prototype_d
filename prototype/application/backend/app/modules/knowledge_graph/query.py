from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

_WALK = text("""
WITH RECURSIVE walk(id, depth, visited, source, target, kind, line, confidence) AS (
    SELECT CAST(:start AS uuid), 0, ARRAY[CAST(:start AS uuid)],
           NULL::uuid, NULL::uuid, NULL::text, NULL::integer, NULL::text
    UNION ALL
    SELECT edge.neighbor, walk.depth + 1, walk.visited || edge.neighbor,
           edge.source_id, edge.target_id, edge.kind::text, edge.line, edge.confidence::text
    FROM walk
    CROSS JOIN LATERAL (
        SELECT e.*, CASE WHEN :incoming THEN e.source_id ELSE e.target_id END AS neighbor
        FROM code_relations AS e
        WHERE e.snapshot_id = :snapshot
          AND ((:incoming AND e.target_id = walk.id) OR (NOT :incoming AND e.source_id = walk.id))
          AND NOT (CASE WHEN :incoming THEN e.source_id ELSE e.target_id END = ANY(walk.visited))
        ORDER BY (e.confidence = 'resolved') DESC, e.line, e.id
        LIMIT 20
    ) AS edge
    WHERE walk.depth < :depth
), shortest AS (
    SELECT DISTINCT ON (id) id, depth, source, target, kind, line, confidence
    FROM walk WHERE depth > 0
    ORDER BY id, depth, (confidence = 'resolved') DESC, line, source, target, kind
)
SELECT id, depth, source, target, kind, line, confidence
FROM shortest ORDER BY depth, (confidence = 'resolved') DESC, line, id LIMIT 20
""")


def walk(
    db: Session, snapshot_id: UUID, symbol_id: UUID, depth: int, *, incoming: bool = False
) -> list[dict[str, Any]]:
    if not 1 <= depth <= 2:
        raise ValueError("Graph depth out of range")
    return [dict(row) for row in db.execute(_WALK, {
        "snapshot": snapshot_id, "start": symbol_id, "depth": depth, "incoming": incoming,
    }).mappings()]
