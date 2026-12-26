from alembic import context

from app.core.config import Settings, load_settings
from app.db.base import Base
from app.db.models import __all__ as _model_exports  # noqa: F401 — load all table definitions
from app.db.session import build_engine, database_url

override = context.config.attributes.get("settings")
settings = override if isinstance(override, Settings) else load_settings()

if context.is_offline_mode():
    context.configure(
        url=database_url(settings),
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = build_engine(settings)
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection, target_metadata=Base.metadata, compare_server_default=True
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
