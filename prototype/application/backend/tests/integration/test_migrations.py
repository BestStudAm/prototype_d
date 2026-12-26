from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text


def test_migrations_round_trip_matches_models(
    postgres_engine: Engine, migration_config: Config
) -> None:
    tables = {
        "users", "sessions", "projects", "jobs", "project_snapshots", "source_files",
        "code_symbols", "code_relations", "ai_requests", "code_chunks",
        "documents", "document_versions", "document_sources", "document_proposals",
    }
    assert tables.isdisjoint(inspect(postgres_engine).get_table_names())
    try:
        for _ in range(2):
            command.upgrade(migration_config, "head")
            assert tables.issubset(inspect(postgres_engine).get_table_names())
            command.check(migration_config)
            command.downgrade(migration_config, "base")
            assert tables.isdisjoint(inspect(postgres_engine).get_table_names())
            with postgres_engine.connect() as conn:
                assert conn.scalar(
                    text("SELECT extversion FROM pg_extension WHERE extname='vector'")
                )
    finally:
        command.downgrade(migration_config, "base")
