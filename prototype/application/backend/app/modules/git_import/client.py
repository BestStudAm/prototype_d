import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.modules.git_import.storage import disk_bytes
from app.modules.git_import.validator import ImportRejected, Repository, validate_repository

OBJECT_ID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")


class GitClient:
    def __init__(self, path: Path, byte_limit: int, timeout: int) -> None:
        self.path = path
        self.byte_limit = byte_limit
        self.deadline = time.monotonic() + timeout

    def _run(self, *args: str, output_limit: int = 1024 * 1024, fetch: bool = False) -> bytes:
        env = {
            k: v for k, v in os.environ.items()
            if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "SYSTEMDRIVE"}
        }
        env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
            GIT_LFS_SKIP_SMUDGE="1", LC_ALL="C", GIT_PROTOCOL_FROM_USER="0",
        )
        command = [
            "git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
            "-c", "http.followRedirects=false", "-c", "credential.helper=",
            "-c", f"core.hooksPath={os.devnull}", "-c", "fetch.recurseSubmodules=false",
            "-c", "gc.auto=0", *args,
        ]
        if self.deadline <= time.monotonic():
            raise ImportRejected("Истекло время импорта Git.")
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
            try:
                process = subprocess.Popen(
                    command, cwd=self.path, env=env, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=error, start_new_session=os.name != "nt",
                )
            except OSError as exc:
                raise ImportRejected("Не удалось запустить Git.") from exc
            try:
                while True:
                    if time.monotonic() >= self.deadline:
                        raise ImportRejected("Истекло время импорта Git.")
                    if (
                        os.fstat(output.fileno()).st_size > output_limit
                        or os.fstat(error.fileno()).st_size > 128 * 1024
                    ):
                        raise ImportRejected("Превышен лимит вывода Git.")
                    if fetch:
                        disk_bytes(self.path, self.byte_limit)
                    try:
                        process.wait(timeout=0.1)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                        )
                    else:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    process.wait(timeout=5)
            if fetch:
                disk_bytes(self.path, self.byte_limit)
            if process.returncode:
                error.seek(0)
                if fetch and b"couldn't find remote ref" in error.read(128 * 1024):
                    raise ImportRejected("В репозитории нет указанной ветки.")
                raise ImportRejected("Git не смог прочитать публичный репозиторий или объект.")
            output.seek(0)
            result = output.read(output_limit + 1)
            if len(result) > output_limit:
                raise ImportRejected("Превышен лимит вывода Git.")
            return result

    def fetch(self, repository: Repository) -> str:
        repository = validate_repository(repository.url, repository.branch)
        self._run("init", "--bare", "--template=")
        self._run(
            "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "--no-auto-maintenance",
            "--", repository.url, f"refs/heads/{repository.branch}", fetch=True,
        )
        return self._run("rev-parse", "--verify", "FETCH_HEAD^{commit}").decode("ascii").strip()

    def tree(self, sha: str) -> bytes:
        if not OBJECT_ID.fullmatch(sha):
            raise ImportRejected("Недопустимый идентификатор коммита.")
        return self._run("ls-tree", "-rlz", sha, output_limit=4 * 1024 * 1024)

    def blob(self, oid: str, size: int) -> bytes:
        if not OBJECT_ID.fullmatch(oid):
            raise ImportRejected("Недопустимый объект Git.")
        data = self._run("cat-file", "blob", oid, output_limit=size)
        if len(data) != size:
            raise ImportRejected("Не удалось прочитать полный объект Git.")
        return data
