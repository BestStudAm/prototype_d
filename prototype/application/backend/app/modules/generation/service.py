import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.interfaces import ProviderFailure, estimate_tokens
from app.ai.jobs import raise_provider_failure
from app.ai.service import AIService
from app.ai.templates import SYSTEM, TASKS, TEMPLATE_VERSION
from app.modules.analysis.models import CodeSymbol, UnresolvedReference
from app.modules.documents.models import (
    Document,
    DocumentSource,
    DocumentVersion,
    GenerationSummary,
)
from app.modules.documents.proposals import job_base, publish_proposal
from app.modules.generation.render import escape_markdown, render
from app.modules.generation.schemas import GeneratedSections, GenerateRequest, Section
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.git_import.validator import validate_repository
from app.modules.indexing.models import CodeChunk
from app.modules.jobs.models import Job
from app.modules.projects.models import Project
from app.modules.retrieval.search import Hit, build_context, retrieve
from app.worker import Handler, JobContext, JobRejected, Publication


@dataclass(frozen=True)
class Group:
    names: dict[UUID, str]
    hits: list[Hit]
    facts: str = ""


def _chunks(
    db: Session, snapshot: ProjectSnapshot, *, file_id: UUID | None = None,
    symbol_ids: list[UUID] | None = None, limit: int = 12,
) -> list[Hit]:
    query = select(CodeChunk, SourceFile.relative_path).join(
        SourceFile, CodeChunk.file_id == SourceFile.id
    ).where(CodeChunk.project_id == snapshot.project_id, CodeChunk.snapshot_id == snapshot.id)
    if file_id is not None:
        query = query.where(CodeChunk.file_id == file_id)
    if symbol_ids is not None:
        query = query.where(CodeChunk.symbol_id.in_(symbol_ids))
    return [
        Hit(chunk_id=chunk.id, symbol_id=chunk.symbol_id, path=path, start_line=chunk.start_line,
            end_line=chunk.end_line, content=chunk.content, score=0, reasons=["structure"])
        for chunk, path in db.execute(query.order_by(
            SourceFile.relative_path, CodeChunk.start_line, CodeChunk.id
        ).limit(limit))
    ]


def validate_sources(answer: GeneratedSections, group: Group) -> None:
    allowed_sources = {hit.chunk_id for hit in group.hits}
    for section in answer.sections:
        if not set(section.source_ids) <= allowed_sources or not set(section.symbol_ids) <= group.names.keys():
            raise ProviderFailure("unknown_source_or_symbol")
        if re.search(r"https?://|www\.|!?\[[^\]\n]*\]\s*[\[(]|^\s*(?:```|~~~)|<[^>\n]+>",
                     section.title + "\n" + section.body, re.IGNORECASE | re.MULTILINE):
            raise ProviderFailure("invalid_model_markup")


def _prepare(
    db: Session, ai: AIService, snapshot: ProjectSnapshot, project: Project, target: GenerateRequest,
    context: JobContext,
) -> tuple[str, str | None, str | None, list[Group]]:
    if target.target_kind == "project":
        modules = list(db.scalars(select(CodeSymbol).where(
            CodeSymbol.snapshot_id == snapshot.id, CodeSymbol.kind == "module",
        ).order_by(CodeSymbol.qualified_name).limit(8)))
        groups = []
        size = 2 if target.document_type == "technical" else 4
        for i in range(0, len(modules), size):
            selected = modules[i:i + size]
            hits = [
                hit for module in selected for hit in _chunks(db, snapshot, file_id=module.file_id, limit=2)
            ]
            if hits:
                groups.append(Group(
                    {m.id: m.qualified_name for m in selected}, build_context(hits, 5100)
                ))
        return project.name, None, None, groups
    if target.target_kind == "file":
        file = db.get(SourceFile, target.target_key)
        if file is None or file.snapshot_id != snapshot.id:
            raise JobRejected("Файл не найден в выбранном снимке.")
        return (
            file.relative_path, None, file.relative_path,
            [Group({}, build_context(_chunks(db, snapshot, file_id=file.id), 5100))],
        )
    symbol = db.get(CodeSymbol, target.target_key)
    if symbol is None or symbol.snapshot_id != snapshot.id or not (
        symbol.kind == target.target_kind or (symbol.kind == "property" and target.target_kind == "method")
    ):
        raise JobRejected("Сущность нужного типа не найдена в выбранном снимке.")
    db.commit()  # No read transaction while generating the query embedding.
    child_rows = list(db.scalars(select(CodeSymbol).where(
        CodeSymbol.parent_id == symbol.id, CodeSymbol.snapshot_id == snapshot.id
    ).order_by(CodeSymbol.start_line, CodeSymbol.id).limit(25)))
    primary = retrieve(db, ai, snapshot, symbol.qualified_name[:400], 10, symbol.id,
                       context.attempt.job_id, wait=context.wait_for_provider)
    if symbol.kind in {"class", "module"}:
        unresolved = list(db.scalars(select(UnresolvedReference.expression).where(
            UnresolvedReference.source_id == symbol.id, UnresolvedReference.kind == "IMPORTS",
        ).order_by(UnresolvedReference.line, UnresolvedReference.expression).limit(8)))
        displayed = child_rows[:24]
        groups = []
        for i in range(0, max(1, len(displayed)), 6):
            group = displayed[i:i + 6]
            facts = []
            if i == 0:
                bases = symbol.detail.get("bases", [])
                if bases:
                    facts.append("Базы из AST: " + escape_markdown(", ".join(bases)))
                if unresolved:
                    facts.append("Неразрешённые импорты: " + escape_markdown(", ".join(unresolved)))
                if not displayed:
                    facts.append("Вложенных объявлений не найдено.")
                if len(child_rows) > len(displayed):
                    facts.append("Список объявлений не полный.")
            if group:
                facts += ["", "| Объявление | Тип | Строка |", "|---|---|---|"]
                facts += [
                    f"| {escape_markdown(node.name)} | {node.kind} | {node.start_line} |"
                    for node in group
                ]
            evidence = [hit for node in group
                        for hit in _chunks(db, snapshot, symbol_ids=[node.id], limit=1)]
            groups.append(Group(
                {node.id: node.qualified_name for node in [symbol, *group]},
                build_context([*primary[:1], *evidence, *primary[1:]], 3600),
                "\n".join(facts),
            ))
        return symbol.qualified_name, symbol.signature, symbol.qualified_name, groups
    names = {symbol.id: symbol.qualified_name}
    return symbol.qualified_name, symbol.signature, symbol.qualified_name, [
        Group(names, build_context(primary, 4600))
    ]


def generation_handler(ai: AIService) -> Handler:
    def handle(context: JobContext, payload: dict[str, Any]) -> Publication:
        target = GenerateRequest.model_validate(payload["request"])
        instruction = payload.get("instruction_snapshot", target.instruction)
        proposal = payload.get("proposal")
        snapshot_id = target.snapshot_id
        with context.read_session() as db:
            snapshot = db.get(ProjectSnapshot, snapshot_id) if snapshot_id else None
            project = db.get(Project, UUID(payload["project_id"]))
            if (
                snapshot is None or project is None or snapshot.project_id != project.id
                or snapshot.status != "ready"
            ):
                raise JobRejected("Индекс выбранного снимка не готов.")
            if proposal:
                job_base(db, UUID(proposal["document_id"]), UUID(proposal["base_version_id"]), project.id)
            try:
                label, signature, target_key, groups = _prepare(
                    db, ai, snapshot, project, target, context
                )
            except ProviderFailure as error:
                raise_provider_failure(error)
            except ValueError:
                raise JobRejected("Индекс не соответствует текущему профилю или бюджету.") from None
            commit_sha = snapshot.commit_sha
            repository = validate_repository(payload["repository_url"], snapshot.branch).url
        if not any(group.hits for group in groups):
            raise JobRejected("Для выбранной цели не найдено подтверждающих фрагментов.")

        assert snapshot_id is not None
        rendered_sections: list[Section] = []
        fact_sections: dict[int, str] = {}
        all_hits: dict[object, Hit] = {}
        summaries: dict[str, dict[str, object]] = {}
        for i, group in enumerate(groups):
            if not group.hits:
                continue
            user_data = {
                "target": label, "document_type": target.document_type, "instruction": instruction,
                "symbols": {str(k): v for k, v in group.names.items()},
                "sources": [
                    {"id": str(hit.chunk_id), "path": hit.path, "lines": [hit.start_line, hit.end_line],
                     "text": hit.content} for hit in group.hits
                ],
            }
            prompt = json.dumps(user_data, ensure_ascii=False)
            system = SYSTEM + "\n" + TASKS[target.target_kind]
            schema = json.dumps(GeneratedSections.model_json_schema(), ensure_ascii=False)
            if estimate_tokens(system + prompt) + estimate_tokens(schema) + 64 > 7500:
                raise JobRejected("Контекст выбранной цели превышает 7500 токенов по оценке.")
            fingerprint = hashlib.sha256(
                "\0".join((TEMPLATE_VERSION, ai.llm.provider, ai.llm.model, system, prompt)).encode()
            ).hexdigest()
            try:
                with context.read_session() as db:
                    saved = db.scalar(select(GenerationSummary.data).where(
                        GenerationSummary.snapshot_id == snapshot_id,
                        GenerationSummary.fingerprint == fingerprint,
                    ))
                if saved is not None:
                    answer = GeneratedSections.model_validate(saved)
                else:
                    answer = ai.generate(
                        system, prompt, 2000, GeneratedSections, context.attempt.job_id,
                        wait=context.wait_for_provider,
                    )
                validate_sources(answer, group)
            except ProviderFailure as error:
                raise_provider_failure(error)
            summaries[fingerprint] = answer.model_dump(mode="json")
            if group.facts:
                fact_sections[len(rendered_sections)] = group.facts
                first = answer.sections[0]
                first = first.model_copy(update={"source_ids": list(dict.fromkeys(
                    [*first.source_ids, *(hit.chunk_id for hit in group.hits
                                          if "structure" in hit.reasons or "target" in hit.reasons)]
                ))})
                answer = answer.model_copy(update={"sections": [first, *answer.sections[1:]]})
            rendered_sections.extend(answer.sections)
            all_hits.update({hit.chunk_id: hit for hit in group.hits})
            context.progress(20 + (i + 1) * 70 // len(groups))
        title = target.title or label[:160]
        content = render(
            title, repository, commit_sha, rendered_sections, all_hits, signature,
            limited=target.target_kind == "project", fake=ai.llm.provider == "fake", facts=fact_sections,
        )

        def publish(db: Session) -> dict[str, Any]:
            job = db.get(Job, context.attempt.job_id)
            assert job is not None
            citations = [
                {"chunk_id": str(source_id), "section_key": f"section-{i}",
                 "relevance_score": all_hits[source_id].score, "evidence_role": "cited"}
                for i, section in enumerate(rendered_sections, 1)
                for source_id in dict.fromkeys(section.source_ids)
            ]
            settings = {"template": TEMPLATE_VERSION, "provider": ai.llm.provider, "repository_url": repository}
            for key, data in summaries.items():
                db.execute(insert(GenerationSummary).values(
                    snapshot_id=snapshot_id, fingerprint=key, data=data,
                ).on_conflict_do_nothing(constraint="uq_generation_summary"))
            if proposal:
                return publish_proposal(
                    db, job, UUID(proposal["document_id"]), UUID(proposal["base_version_id"]),
                    snapshot_id, content, None,
                    {"instruction": instruction, "model": ai.llm.model, "settings": settings, "sources": citations},
                )
            doc = Document(
                title=title, project_id=job.project_id, target_kind=target.target_kind,
                target_key=target_key, document_type=target.document_type,
            )
            db.add(doc)
            db.flush()
            version = DocumentVersion(
                document_id=doc.id, project_id=doc.project_id, snapshot_id=snapshot_id,
                version_number=1, generation_job_id=job.id, content=content, change_type="generate",
                author_id=job.user_id, prompt_snapshot=instruction or None, model_name=ai.llm.model,
                generation_settings=settings,
            )
            db.add(version)
            db.flush()
            doc.current_version_id = version.id
            for i, section in enumerate(rendered_sections, 1):
                db.add_all([
                    DocumentSource(
                        snapshot_id=snapshot_id, version_id=version.id, chunk_id=source_id,
                        section_key=f"section-{i}", relevance_score=all_hits[source_id].score,
                        evidence_role="cited",
                    ) for source_id in dict.fromkeys(section.source_ids)
                ])
            return {"document_id": str(doc.id), "version_id": str(version.id)}

        return Publication(publish)

    return handle
