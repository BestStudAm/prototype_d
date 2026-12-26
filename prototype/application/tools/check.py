"""Run the local quality checks and optionally a clean Compose smoke test."""

import argparse
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, OpenerDirector, ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def run(
    *command: str,
    directory: Path = ROOT,
    environment: dict[str, str] | None = None,
    capture: bool = False,
) -> str:
    if not capture:
        print("+", *command, flush=True)
    result = subprocess.run(
        command,
        cwd=directory,
        env=environment,
        capture_output=capture,
        text=True,
        encoding="utf-8" if capture else None,
        check=True,
        timeout=360,
    )
    return result.stdout.strip() if capture else ""


def clean_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("CODEATLAS_", "POSTGRES_", "COMPOSE_"))
        and key.upper() != "GEMINI_API_KEY"
    }


def smoke_stack(environment: dict[str, str], *, prototype: bool = False, web: bool = False) -> None:
    suffix = uuid4().hex[:12]
    project = f"codeatlas-smoke-{suffix}"
    test_database = f"codeatlas_test_{suffix}"
    environment = {
        **environment,
        "CODEATLAS_HTTP_PORT": "0",
        "POSTGRES_USER": "codeatlas_integration",
        "POSTGRES_PASSWORD": "local-integration-only",
    }

    def compose(*args: str, capture: bool = False) -> str:
        return run(
            "docker", "compose", "--env-file", ".env.example",
            "-f", "compose.yaml", "-f", "compose.test.yaml", "-p", project, *args,
            environment=environment, capture=capture,
        )

    def sql(query: str, db_name: str = "codeatlas") -> str:
        return compose(
            "exec", "-T", "db", "sh", "-c",
            'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"',
            "psql", db_name, query, capture=True,
        )

    try:
        compose("up", "--build", "--wait", "--wait-timeout", "90")
        version = sql("SELECT extversion FROM pg_extension WHERE extname='vector'")
        if not version or not sql("SHOW server_version").startswith("16."):
            raise RuntimeError("Expected PostgreSQL 16 with pgvector")
        if sql("SELECT version_num FROM alembic_version") != "0008":
            raise RuntimeError("The editor migration was not applied")
        sql(
            "CREATE TABLE stage1_smoke (id int PRIMARY KEY, value vector(3)); "
            "INSERT INTO stage1_smoke VALUES (1, '[1,2,3]');"
        )
        compose("restart", "db")
        compose("up", "--wait", "--wait-timeout", "60")
        if sql("SELECT value FROM stage1_smoke WHERE id=1") != "[1,2,3]":
            raise RuntimeError("Smoke record was not preserved")

        compose(
            "exec", "-T", "api", "/app/.venv/bin/python", "-c",
            "from app.core.config import load_settings; from os import W_OK, access; "
            "s=load_settings(); assert s.llm_provider == s.embedding_provider == 'fake'; "
            "assert not s.gemini_api_key or not s.gemini_api_key.get_secret_value(); "
            "assert s.db_host == 'db' and access(s.storage_dir, W_OK)",
        )
        address = compose("port", "frontend", "80", capture=True)
        if not re.fullmatch(r"127\.0\.0\.1:\d+", address):
            raise RuntimeError("Smoke port must be bound to loopback")
        origin = f"http://{address}"
        client = build_opener(ProxyHandler({}))

        def get(path: str) -> bytes:
            with client.open(origin + path, timeout=5) as response:
                if response.status != 200:
                    raise RuntimeError(f"Unexpected HTTP status for {path}")
                return response.read()

        home = get("/").decode("utf-8")
        asset = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', home)
        if "<title>CodeAtlas</title>" not in home or not asset or not get(asset[1]):
            raise RuntimeError("The UI or its JavaScript bundle is missing")
        if json.loads(get("/api/health")) != {"status": "ok"}:
            raise RuntimeError("API health check failed through Nginx")
        if "/health" not in json.loads(get("/openapi.json"))["paths"]:
            raise RuntimeError("OpenAPI path is missing")
        get("/docs")
        def enqueue_smoke(owner: str, project_id: str) -> str:
            return compose(
                "exec", "-T", "api", "/app/.venv/bin/python", "-c",
                "import sys; from uuid import UUID; from app.core.config import load_settings; "
                "from app.db.session import build_engine, build_session_factory; "
                "from app.modules.jobs.service import enqueue; "
                "sessions = build_session_factory(build_engine(load_settings())); "
                "\nwith sessions.begin() as db:\n"
                " print(enqueue(db, user_id=UUID(sys.argv[1]), project_id=UUID(sys.argv[2]), "
                "job_type='smoke', payload={}, idempotency_key='compose-smoke').id)",
                owner, project_id, capture=True,
            )

        smoke_projects(origin, enqueue_smoke, prototype=prototype)
        if web:
            npm = "npm.cmd" if os.name == "nt" else "npm"
            run(npm, "run", "test:e2e", directory=ROOT / "frontend",
                environment={**environment, "CODEATLAS_WEB_TEST_URL": origin})

        # Destructive migration tests use a second empty DB inside this throwaway instance.
        sql(f'CREATE DATABASE "{test_database}"')
        sql("CREATE EXTENSION vector", test_database)
        db_address = compose("port", "db", "5432", capture=True)
        db_port = re.fullmatch(r"127\.0\.0\.1:(\d+)", db_address)
        if not db_port:
            raise RuntimeError("Test database port must be bound to loopback")
        run(
            "uv", "run", "--locked", "pytest", "-q", "tests/integration",
            directory=ROOT / "backend",
            environment={
                **environment,
                "CODEATLAS_TEST_DB_NAME": test_database,
                "CODEATLAS_TEST_DB_PORT": db_port[1],
            },
        )
        print(f"Compose smoke passed: UI, API, Worker, pgvector {version} and persistence.")
    finally:
        # This project has a unique name. No developer volumes are removed.
        compose("down", "--volumes")


def smoke_projects(
    origin: str, enqueue_smoke: Callable[[str, str], str], *, prototype: bool = False
) -> None:
    def browser() -> OpenerDirector:
        return build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def api(
        client: OpenerDirector,
        method: str,
        path: str,
        expected: int,
        body: dict[str, str] | None = None,
        csrf: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[Any, str]:
        headers = {} if csrf is None else {"X-CSRF-Token": csrf}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode()
        request = Request(origin + "/api/v1" + path, payload, headers=headers, method=method)
        try:
            with client.open(request, timeout=8) as response:
                status = response.status
                data = response.read()
                csrf_response = response.headers.get("X-CSRF-Token", "")
        except HTTPError as error:
            status, data, csrf_response = error.code, b"", ""
            error.close()
        if status != expected:
            raise RuntimeError(f"{method} {path}: expected HTTP {expected}, got {status}")
        return json.loads(data) if data else {}, csrf_response

    owner, other = browser(), browser()
    tokens = []
    for client, name in ((owner, "owner"), (other, "other")):
        creds = {"email": f"{name}@example.com", "password": "local-smoke-password"}
        api(client, "POST", "/auth/register", 201, {**creds, "display_name": name})
        _, token = api(client, "POST", "/auth/login", 200, creds)
        if not token:
            raise RuntimeError("No CSRF token returned at login")
        tokens.append(token)

    data = {"name": "Compose smoke", "repository_url": "https://github.com/x/y.git"}
    api(owner, "POST", "/projects", 403, data)
    project, _ = api(owner, "POST", "/projects", 201, data, tokens[0])
    path = "/projects/" + project["id"]
    api(owner, "GET", path, 200)
    api(other, "GET", path, 404)
    api(other, "PATCH", path, 404, {"name": "Not allowed"}, tokens[1])
    api(other, "DELETE", path, 404, csrf=tokens[1])
    job = "/jobs/" + enqueue_smoke(project["owner_id"], project["id"])
    deadline = time.monotonic() + 10
    while True:
        status, _ = api(owner, "GET", job, 200)
        if status["status"] == "completed" and status["result"] == {"ok": True}:
            break
        if status["status"] in ("failed", "cancelled") or time.monotonic() >= deadline:
            raise RuntimeError("Worker did not complete the smoke job")
        time.sleep(0.2)
    api(other, "GET", job, 404)
    api(owner, "POST", job + "/cancel", 409, csrf=tokens[0])

    def wait_for_job(job_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            status, _ = api(owner, "GET", f"/jobs/{job_id}", 200)
            if status["status"] == "completed":
                return status["result"]
            if status["status"] in {"cancelled", "failed"}:
                raise RuntimeError(f"Prototype job {status['job_type']} failed: {status['error']}")
            time.sleep(0.3)
        raise RuntimeError("Prototype job did not finish in time")

    if prototype:
        live, _ = api(owner, "POST", "/projects", 201, {
            "name": "Public prototype smoke",
            "repository_url": "https://github.com/un33k/python-slugify.git", "default_branch": "master",
        }, csrf=tokens[0])
        live_path = f"/projects/{live['id']}"
        accepted, _ = api(owner, "POST", live_path + "/import", 202, csrf=tokens[0],
                          idempotency_key="smoke-real-public")
        imported = wait_for_job(accepted["job_id"])
        analysis = wait_for_job(imported["analysis_job_id"])
        indexed = wait_for_job(analysis["index_job_id"])
        tree, _ = api(owner, "GET", live_path + "/tree", 200)
        if indexed["status"] != "ready" or tree["commit_sha"] != imported["commit_sha"]:
            raise RuntimeError("Public Git smoke did not publish the same revision")
        found, _ = api(owner, "POST", live_path + "/search", 200, {"query": "smart_truncate"})
        if not found:
            raise RuntimeError("Public code search returned no fragments")
        queued, _ = api(owner, "POST", live_path + "/documents/generate", 202,
                        {"target_kind": "project"}, csrf=tokens[0],
                        idempotency_key="smoke-doc")
        generated = wait_for_job(queued["job_id"])
        document, _ = api(owner, "GET", f"/documents/{generated['document_id']}", 200)
        sources, _ = api(owner, "GET", f"/documents/{generated['document_id']}/sources", 200)
        api(other, "GET", f"/documents/{generated['document_id']}", 404)
        api(other, "GET", f"/documents/{generated['document_id']}/sources", 404)
        if not document["version"]["content"].startswith("# ") or not sources:
            raise RuntimeError("Generated Markdown or citations missing")
        if any(source["commit_sha"] != imported["commit_sha"] for source in sources):
            raise RuntimeError("Citation revision differs from imported commit")
        print(f"Prototype smoke: Git {imported['commit_sha']} -> AST -> pgvector -> Markdown (Fake).")

    api(owner, "DELETE", path, 204, csrf=tokens[0])
    api(owner, "POST", "/auth/logout", 204, csrf=tokens[0])
    api(owner, "GET", "/users/me", 401)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", action="store_true", help="Build and check an isolated Compose stack")
    parser.add_argument("--prototype", action="store_true",
                        help="Also import a real public Git project and produce Fake Markdown")
    parser.add_argument("--web", action="store_true",
                        help="Also verify the web prototype in Playwright (Chromium must be installed)")
    args = parser.parse_args()
    if (args.prototype or args.web) and not args.stack:
        parser.error("--prototype and --web require --stack")
    environment = clean_environment()
    backend = ROOT / "backend"
    frontend = ROOT / "frontend"
    npm = "npm.cmd" if os.name == "nt" else "npm"

    run("uv", "sync", "--locked", directory=backend, environment=environment)
    for tool, *options in (
        ("pytest", "-q", "tests/unit"),
        ("ruff", "check", "app", "tests", "migrations", "../tools"),
        ("mypy", "app", "tests", "migrations"),
    ):
        run("uv", "run", "--locked", tool, *options, directory=backend, environment=environment)
    for args_npm in (("ci",), ("test", "--", "--run"), ("run", "build")):
        run(npm, *args_npm, directory=frontend, environment=environment)
    run("docker", "compose", "--env-file", ".env.example", "config", "--quiet", environment=environment)
    if args.stack:
        smoke_stack(environment, prototype=args.prototype, web=args.web)


if __name__ == "__main__":
    main()
