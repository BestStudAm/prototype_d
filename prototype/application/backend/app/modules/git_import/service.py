import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Job
from app.modules.git_import.client import GitClient
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.git_import.scanner import scan
from app.modules.git_import.storage import workspace
from app.modules.git_import.validator import ImportRejected, validate_repository
from app.modules.jobs.service import enqueue
from app.worker import Handler, JobContext, JobRejected, Publication

ANALYZER_VERSION = "python-ast-v1"


def import_fingerprint(settings: Settings) -> str:
    material = (
        "import-v1", settings.import_max_bytes, settings.import_max_files,
        settings.import_max_file_bytes, settings.embedding_provider, settings.embedding_model,
        settings.embedding_dimensions, "gemini-code-v1",
    )
    return hashlib.sha256(json.dumps(material).encode()).hexdigest()


def import_handler(settings: Settings) -> Handler:
    def handle(context: JobContext, payload: dict[str, Any]) -> Publication:
        project_id = UUID(payload["project_id"])
        try:
            repository = validate_repository(payload["url"], payload["branch"])
            with workspace(settings.storage_dir, project_id, context.attempt.token) as path:
                client = GitClient(path, settings.import_max_bytes, settings.import_timeout_seconds)
                sha = client.fetch(repository)
                context.progress(45)
                files, skipped = scan(
                    client.tree(sha), client.blob, settings.import_max_files,
                    settings.import_max_file_bytes, settings.import_max_bytes,
                )
                context.progress(90)
        except ImportRejected as exc:
            raise JobRejected(str(exc)) from exc

        def publish(db: Session) -> dict[str, Any]:
            identity = {
                "project_id": project_id, "commit_sha": sha, "branch": repository.branch,
                "analyzer_version": ANALYZER_VERSION, "index_config_hash": hashlib.sha256(
                    (import_fingerprint(settings) + repository.url).encode()
                ).hexdigest(),
            }
            snapshot_id = db.scalar(
                insert(ProjectSnapshot).values(**identity, status="imported", skipped=skipped,
                                               origin_url=repository.url)
                .on_conflict_do_nothing(constraint="uq_snapshot_revision").returning(ProjectSnapshot.id)
            )
            if snapshot_id is None:
                snapshot_id = db.execute(select(ProjectSnapshot.id).filter_by(**identity)).scalar_one()
            else:
                db.add_all([
                    SourceFile(
                        snapshot_id=snapshot_id, relative_path=f.path, language=f.language,
                        content_hash=f.content_hash, source_text=f.text, size_bytes=f.size_bytes,
                        line_count=len(f.text.splitlines()),
                        parse_status="pending" if f.language == "python" else "not_applicable",
                    ) for f in files
                ])
            current_job = db.get(Job, context.attempt.job_id)
            assert current_job is not None
            analysis_job = enqueue(
                db, user_id=current_job.user_id, project_id=project_id, job_type="analyze_project",
                payload={"snapshot_id": str(snapshot_id)}, idempotency_key=str(snapshot_id),
            )
            return {"snapshot_id": str(snapshot_id), "commit_sha": sha,
                    "analysis_job_id": str(analysis_job.id)}

        return Publication(publish)

    return handle
