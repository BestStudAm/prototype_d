import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from app.ai.interfaces import EmbeddingBatch, ProviderFailure
from app.ai.providers import FakeEmbedding, FakeLLM
from app.ai.service import AIService
from app.core.config import Settings
from app.db.session import build_session_factory
from app.modules.analysis.service import analysis_handler
from app.modules.documents.proposals import rewrite_handler
from app.modules.generation.service import generation_handler
from app.modules.git_import.client import GitClient
from app.modules.git_import.service import import_handler
from app.modules.git_import.validator import ImportRejected, validate_repository
from app.modules.indexing.service import index_handler
from app.worker import Worker


def test_import_job_and_tree(
    api_app: FastAPI, postgres_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (
        b"def value():\n    return helper()\n\ndef helper():\n    return value()\n"
        b"\nclass Example:\n    def run(self):\n        return value()\n"
    )
    bad_source = b"def invalid("
    monkeypatch.setattr(GitClient, "fetch", lambda *_: "1" * 40)
    monkeypatch.setattr(GitClient, "tree", lambda *_: (
        f"100644 blob {'a' * 40} {len(source)}\tsrc/demo.py\0"
        f"100644 blob {'b' * 40} {len(bad_source)}\tsrc/z_bad.py\0".encode()
    ))
    monkeypatch.setattr(GitClient, "blob", lambda _, oid, size: source if oid.startswith("a") else bad_source)
    settings = Settings(storage_dir=tmp_path)
    sessions = build_session_factory(postgres_engine)
    embedding = FakeEmbedding()
    llm = FakeLLM()
    ai = AIService(sessions, settings, llm, embedding)
    worker = Worker(sessions, {
        "import_repository": import_handler(settings), "analyze_project": analysis_handler(),
        "index_project": index_handler(ai), "generate_document": generation_handler(ai),
        "regenerate_document": generation_handler(ai), "rewrite_selection": rewrite_handler(ai),
    })

    async def scenario() -> None:
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as client,
        ):
            base = "/api/v1"
            creds = {"email": "import@example.com", "password": "local-smoke-password"}
            registered = await client.post(f"{base}/auth/register", json={
                **creds, "display_name": "Importer",
            })
            assert registered.status_code == 201
            logged_in = await client.post(f"{base}/auth/login", json=creds)
            headers = {"X-CSRF-Token": logged_in.headers["X-CSRF-Token"]}
            project = await client.post(f"{base}/projects", headers=headers, json={
                "name": "Demo", "repository_url": "https://github.com/x/y.git",
            })
            assert project.status_code == 201
            path = f"{base}/projects/{project.json()['id']}"
            snapshots = []
            for key in ("first", "second"):
                accepted = await client.post(
                    f"{path}/import", headers={**headers, "Idempotency-Key": key}
                )
                assert accepted.status_code == 202
                assert worker.run_once()
                job = await client.get(f"{base}/jobs/{accepted.json()['job_id']}")
                assert job.json()["status"] == "completed", job.text
                snapshots.append(job.json()["result"]["snapshot_id"])
                if key == "first":
                    imported = await client.get(f"{path}/tree")
                    assert imported.json()["status"] == "imported"
                    assert worker.run_once()
                    assert (await client.get(f"{path}/tree")).json()["status"] == "analyzed"
                    assert worker.run_once()
            assert snapshots[0] == snapshots[1]
            tree = await client.get(f"{path}/tree")
            assert tree.json()["status"] == "ready"
            assert tree.json()["commit_sha"] == "1" * 40
            assert tree.json()["files"][0]["relative_path"] == "src/demo.py"
            symbols = (await client.get(f"{path}/symbols")).json()
            assert symbols["total"] == 5
            value = next(s for s in symbols["items"] if s["name"] == "value")
            fragment = (await client.get(f"{base}/symbols/{value['id']}/fragment")).json()
            assert fragment["text"].endswith("return helper()")
            for direction in ("in", "out"):
                graph = await client.get(
                    f"{base}/symbols/{value['id']}/relations", params={"depth": 2, "direction": direction}
                )
                assert graph.status_code == 200 and graph.json()["items"]
                assert all(item["id"] != value["id"] for item in graph.json()["items"])
            stats = (await client.get(f"{path}/statistics")).json()
            assert stats["files_by_status"] == {"parsed": 1, "failed": 1}
            found = await client.post(f"{path}/search", json={
                "query": "value", "target_id": value["id"], "top_k": 3,
            })
            assert found.status_code == 200, found.text
            assert found.json()[0]["symbol_id"] == value["id"]
            assert "target" in found.json()[0]["reasons"]
            assert any("graph" in hit["reasons"] for hit in found.json())
            gen_path = f"{path}/documents/generate"
            example = next(s for s in symbols["items"] if s["name"] == "Example")
            module = next(s for s in symbols["items"] if s["kind"] == "module")
            docs: list[str] = []
            for kind, target, type_ in (
                ("function", value["id"], "symbol"),
                ("class", example["id"], "symbol"),
                ("module", module["id"], "symbol"),
                ("project", None, "technical"),
                ("project", None, "technical"),
            ):
                accepted = await client.post(gen_path, headers={
                    **headers, "Idempotency-Key": f"generate-{len(docs)}",
                }, json={"target_kind": kind, "target_key": target, "document_type": type_})
                assert accepted.status_code == 202, accepted.text
                assert worker.run_once()
                job = await client.get(f"{base}/jobs/{accepted.json()['job_id']}")
                assert job.json()["status"] == "completed", job.text
                doc = job.json()["result"]["document_id"]
                docs.append(doc)
                loaded = await client.get(f"{base}/documents/{doc}")
                assert loaded.json()["version"]["version_number"] == 1
                assert "Fake Provider" in loaded.json()["version"]["content"]
                if kind == "class":
                    assert "| run | method |" in loaded.json()["version"]["content"]
                sources = (await client.get(f"{base}/documents/{doc}/sources")).json()
                assert sources and all(row["commit_sha"] == "1" * 40 for row in sources)
                assert sources[0]["url"].startswith(f"https://github.com/x/y/blob/{'1' * 40}/")
            assert len(llm.calls) == 4  # The identical second project overview reused its cached group.
            with pytest.raises(IntegrityError, match="fk_document_current_version"), sessions.begin() as db:
                db.execute(text("""
                    UPDATE documents SET current_version_id =
                        (SELECT current_version_id FROM documents WHERE id = :other)
                    WHERE id = :doc
                """), {"doc": UUID(docs[0]), "other": UUID(docs[1])})
            with pytest.raises(IntegrityError, match="uq_document_version_number"), sessions.begin() as db:
                db.execute(text("""
                    INSERT INTO document_versions
                        (id, project_id, document_id, snapshot_id, version_number, content,
                         change_type, author_id, generation_settings)
                    SELECT :new, project_id, document_id, snapshot_id, version_number, content,
                           change_type, author_id, generation_settings
                    FROM document_versions WHERE document_id = :doc
                """), {"new": uuid4(), "doc": UUID(docs[0])})
            repeated = await client.post(gen_path, headers={
                **headers, "Idempotency-Key": "generate-0",
            }, json={"target_kind": "function", "target_key": value["id"], "document_type": "symbol"})
            assert repeated.status_code == 202 and repeated.json()["status"] == "completed"
            assert not worker.run_once()
            bad_ai = AIService(sessions, settings, FakeLLM(lambda *_: json.dumps({
                "sections": [{"title": "Bad", "body": "Unknown", "source_ids": [str(uuid4())]}],
            })), embedding)
            invalid = await client.post(gen_path, headers={
                **headers, "Idempotency-Key": "invented-evidence",
            }, json={"target_kind": "function", "target_key": value["id"], "instruction": "new context"})
            assert invalid.status_code == 202
            assert Worker(sessions, {"generate_document": generation_handler(bad_ai)}).run_once()
            invalid_job = await client.get(f"{base}/jobs/{invalid.json()['job_id']}")
            assert invalid_job.json()["status"] == "failed"
            assert (await client.get(f"{path}/documents")).json()["total"] == 5
            doc_path = f"{base}/documents/{docs[0]}"
            original = (await client.get(doc_path)).json()["version"]
            original_sources = (await client.get(f"{doc_path}/sources")).json()
            one, two = await asyncio.gather(*[
                client.patch(doc_path, headers=headers, json={"base_version_id": original["id"], "content": value})
                for value in ("# Правка А 🧪", "# Правка Б")
            ])
            assert sorted([one.status_code, two.status_code]) == [200, 409]
            edited = (one if one.status_code == 200 else two).json()
            restored = await client.post(f"{doc_path}/versions/{original['id']}/restore",
                                         headers=headers, json={"base_version_id": edited["id"]})
            assert restored.status_code == 201
            assert restored.json()["version_number"] == 3 and restored.json()["content"] == original["content"]
            assert (await client.get(f"{doc_path}/sources")).json() == original_sources
            history = (await client.get(f"{doc_path}/versions")).json()
            assert [version["version_number"] for version in history["items"]] == [3, 2, 1]
            assert history["items"][0]["commit_sha"] == "1" * 40
            assert (await client.get(f"{doc_path}/versions/{edited['id']}")).json()["content"] == edited["content"]
            prompts = await asyncio.gather(*[
                client.post(f"{base}/prompts", headers=headers, json={"title": f"Слот {n}", "content": f"Only {n}"})
                for n in range(4)
            ])
            assert sorted(result.status_code for result in prompts) == [201, 201, 201, 409]
            slots = (await client.get(f"{base}/prompts")).json()
            assert [prompt["slot"] for prompt in slots] == [1, 2, 3]
            assert (await client.delete(f"{base}/prompts/{slots[2]['id']}", headers=headers)).status_code == 204
            reused = await client.post(f"{base}/prompts", headers=headers, json={"title": "New", "content": "New"})
            assert reused.json()["slot"] == 3
            saved = (await client.patch(doc_path, headers=headers, json={
                "base_version_id": restored.json()["id"], "content": "🧪 слово слово",
            })).json()
            request = {
                "base_version_id": saved["id"], "prompt_id": slots[0]["id"], "instruction": "Кратко",
                "start_utf16": 9, "end_utf16": 14, "selected_text": "слово",
                "selection_hash": hashlib.sha256("слово".encode()).hexdigest(),
            }
            write_headers = {**headers, "Idempotency-Key": "rewrite"}
            invalid_selection = await client.post(
                f"{doc_path}/rewrite-selection", headers=write_headers, json={**request, "start_utf16": 1}
            )
            assert invalid_selection.status_code == 422
            proposed = await client.post(f"{doc_path}/rewrite-selection", headers=write_headers, json=request)
            assert proposed.status_code == 202, proposed.text
            edited_prompt = await client.patch(f"{base}/prompts/{slots[0]['id']}", headers=headers,
                                               json={"title": "Edited", "content": "Changed after queue"})
            assert edited_prompt.status_code == 200
            assert worker.run_once()
            done = (await client.get(f"{base}/jobs/{proposed.json()['job_id']}")).json()
            assert done["status"] == "completed", done
            prompt_input = json.loads(llm.calls[-1][1])
            assert prompt_input["instruction"] == slots[0]["content"] + "\n\nУточнение:\nКратко"
            proposal_path = f"{doc_path}/proposals/{done['result']['proposal_id']}"
            assert (await client.get(proposal_path)).json()["replacement"] == "слово (Fake)"
            applied = await client.post(f"{proposal_path}/apply", headers=headers)
            assert applied.status_code == 200, applied.text
            assert applied.json()["content"] == "🧪 слово слово (Fake)"
            assert (await client.post(f"{proposal_path}/apply", headers=headers)).json()["id"] == applied.json()["id"]
            exported = await client.get(f"{doc_path}/export", params={"version_id": applied.json()["id"]})
            assert exported.content == "🧪 слово слово (Fake)".encode()
            assert "filename*=UTF-8''" in exported.headers["Content-Disposition"]
            queued = await client.post(f"{doc_path}/regenerate", headers={
                **headers, "Idempotency-Key": "regenerate",
            }, json={"base_version_id": applied.json()["id"]})
            assert queued.status_code == 202 and worker.run_once()
            regenerated = (await client.get(f"{base}/jobs/{queued.json()['job_id']}")).json()
            assert regenerated["status"] == "completed", regenerated
            assert (await client.get(doc_path)).json()["version"]["id"] == applied.json()["id"]
            regeneration = f"{doc_path}/proposals/{regenerated['result']['proposal_id']}"
            assert (await client.post(f"{regeneration}/reject", headers=headers)).json()["status"] == "rejected"
            assert (await client.post(f"{regeneration}/apply", headers=headers)).status_code == 409
            regen_again = await client.post(f"{doc_path}/regenerate", headers={
                **headers, "Idempotency-Key": "regenerate-again",
            }, json={"base_version_id": applied.json()["id"]})
            assert regen_again.status_code == 202 and worker.run_once()
            candidate = (await client.get(f"{base}/jobs/{regen_again.json()['job_id']}")).json()
            assert candidate["status"] == "completed", candidate
            applied_regen = await client.post(
                f"{doc_path}/proposals/{candidate['result']['proposal_id']}/apply", headers=headers,
            )
            assert applied_regen.status_code == 200 and applied_regen.json()["content"] == original["content"]
            assert (await client.get(f"{doc_path}/sources")).json() == original_sources
            async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as outsider:
                other = {"email": "other-editor@example.com", "password": "other-local-password"}
                assert (await outsider.post(f"{base}/auth/register", json={
                    **other, "display_name": "Other editor",
                })).status_code == 201
                assert (await outsider.post(f"{base}/auth/login", json=other)).status_code == 200
                for resource in ("versions", f"versions/{original['id']}", "export", "sources"):
                    assert (await outsider.get(f"{doc_path}/{resource}")).status_code == 404
            assert (await client.delete(f"{base}/documents/{docs[0]}", headers=headers)).status_code == 204
            assert (await client.get(f"{base}/documents/{docs[0]}")).status_code == 404

            cached_calls = len(embedding.calls)
            embed = embedding.embed_documents
            monkeypatch.setattr(GitClient, "fetch", lambda *_: "2" * 40)
            second = await client.post(
                f"{path}/import", headers={**headers, "Idempotency-Key": "cached"}
            )
            assert second.status_code == 202
            for _ in range(3):
                assert worker.run_once()
            assert len(embedding.calls) == cached_calls
            assert (await client.get(f"{path}/tree")).json()["commit_sha"] == "2" * 40

            def unavailable(*_args: object) -> None:
                raise ProviderFailure("invalid_embeddings")

            monkeypatch.setattr(embedding, "embed_documents", unavailable)
            monkeypatch.setattr(GitClient, "fetch", lambda *_: "3" * 40)
            changed = b"def different(): return 'new source'\n"
            monkeypatch.setattr(GitClient, "tree", lambda *_: (
                f"100644 blob {'a' * 40} {len(changed)}\tsrc/demo.py\0".encode()
            ))
            monkeypatch.setattr(GitClient, "blob", lambda *_: changed)
            accepted = await client.post(f"{path}/import", headers={**headers, "Idempotency-Key": "fail-vector"})
            assert accepted.status_code == 202
            for _ in range(3):
                assert worker.run_once()
            assert (await client.get(f"{path}/tree")).json()["status"] == "analyzed"
            safe = await client.post(f"{path}/search", json={"query": "value"})
            assert safe.status_code == 200
            assert any(hit["symbol_id"] for hit in safe.json())

            monkeypatch.setattr(GitClient, "fetch", lambda *_: "4" * 40)
            changed = "\n".join(f"def resume_{i}(): return {i}" for i in range(14)).encode()
            sent: list[list[str]] = []

            def rate_limit_second_batch(documents: list[str]) -> EmbeddingBatch:
                sent.append(documents)
                if len(sent) == 2:
                    raise ProviderFailure("provider_rate_limit", retryable=True)
                return embed(documents)

            monkeypatch.setattr(embedding, "embed_documents", rate_limit_second_batch)
            accepted = await client.post(f"{path}/import", headers={**headers, "Idempotency-Key": "resume-batch"})
            assert accepted.status_code == 202 and worker.run_once()
            imported = (await client.get(f"{base}/jobs/{accepted.json()['job_id']}")).json()
            assert worker.run_once()
            analyzed = (await client.get(f"{base}/jobs/{imported['result']['analysis_job_id']}")).json()
            index_job_id = analyzed["result"]["index_job_id"]
            assert worker.run_once()
            pending = (await client.get(f"{base}/jobs/{index_job_id}")).json()
            assert pending["status"] == "retry_wait" and "HTTP 429" in pending["error"]
            assert len(sent[0]) == 12 and len(sent) == 2
            assert (await client.get(f"{path}/tree")).json()["status"] == "analyzed"
            assert not worker.run_once()
            with sessions.begin() as db:
                delay = db.scalar(text(
                    "SELECT extract(epoch FROM next_run_at - clock_timestamp()) FROM jobs WHERE id = :id"
                ), {"id": UUID(index_job_id)})
                assert delay is not None and 50 < delay <= 60
                db.execute(text("UPDATE jobs SET next_run_at = clock_timestamp() WHERE id = :id"),
                           {"id": UUID(index_job_id)})
            assert worker.run_once()
            ready = (await client.get(f"{base}/jobs/{index_job_id}")).json()
            assert ready["status"] == "completed" and ready["result"]["reused_embeddings"] == 12
            assert len(sent) == 3 and set(sent[1]) == set(sent[2]) and not set(sent[0]) & set(sent[2])
            assert (await client.get(f"{path}/tree")).json()["status"] == "ready"

            monkeypatch.setattr(GitClient, "tree", lambda *_: b"")
            empty = await client.post(
                f"{path}/import", headers={**headers, "Idempotency-Key": "empty"}
            )
            assert worker.run_once()
            failed = await client.get(f"{base}/jobs/{empty.json()['job_id']}")
            assert failed.json()["status"] == "failed"
            assert "Python" in failed.json()["error"]

    asyncio.run(scenario())


@pytest.mark.skipif(os.getenv("CODEATLAS_LIVE_GIT") != "1", reason="Public Git network probe")
def test_public_repository_fetch_and_missing_branch(tmp_path: Path) -> None:
    client = GitClient(tmp_path, 100_000_000, 30)
    repo = "https://github.com/un33k/python-slugify"
    sha = client.fetch(validate_repository(repo, "master"))
    assert b"slugify/slugify.py" in client.tree(sha)
    with pytest.raises(ImportRejected, match="нет указанной ветки"):
        client.fetch(validate_repository(repo, "codeatlas-fixture-not-a-real-branch"))
