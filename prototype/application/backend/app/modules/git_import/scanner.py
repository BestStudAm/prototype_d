import hashlib
import io
import re
import tokenize
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.modules.git_import.validator import ImportRejected

SKIP = {".git", ".github", "__pycache__", "venv", ".venv", "vendor", "node_modules", "dist", "build"}
SECRET = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"(?:api[_-]?key|secret[_-]?key|access[_-]?token|password)\s*=\s*['\"][^'\"]{12,}",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FileData:
    path: str
    language: str
    content_hash: str
    size_bytes: int
    text: str


def scan(
    tree: bytes,
    blob: Callable[[str, int], bytes],
    max_files: int,
    max_file_bytes: int,
    max_repo_bytes: int,
) -> tuple[list[FileData], dict[str, int]]:
    entries = tree.rstrip(b"\0").split(b"\0") if tree else []
    if len(entries) > max_files:
        raise ImportRejected("В репозитории больше файлов, чем разрешено.")
    selected = []
    skipped: Counter[str] = Counter()
    total = 0
    for entry in entries:
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid, size_text = meta.split()
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            skipped["special"] += 1
            continue
        size = int(size_text)
        total += size
        if total > max_repo_bytes:
            raise ImportRejected("Объём файлов коммита превышает лимит.")
        try:
            path = raw_path.decode("utf-8")
        except UnicodeDecodeError:
            skipped["path"] += 1
            continue
        parts = path.split("/")
        if (
            "\\" in path or len(path) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in path)
            or any(part in {"", ".", ".."} for part in parts)
        ):
            skipped["path"] += 1
            continue
        if any(part.lower() in SKIP for part in parts[:-1]):
            skipped["excluded"] += 1
            continue
        name = parts[-1].lower()
        if (
            name.startswith((".env", "secret", "credential"))
            or PurePosixPath(name).suffix in {".pem", ".key", ".p12"}
        ):
            skipped["secrets"] += 1
            continue
        is_python = name.endswith(".py")
        if not is_python and name not in {"readme", "readme.md", "readme.rst"}:
            skipped["unsupported"] += 1
            continue
        if size > max_file_bytes:
            skipped["large"] += 1
            continue
        data = blob(oid.decode("ascii"), size)
        if b"\0" in data:
            skipped["binary"] += 1
            continue
        if SECRET.search(data):
            skipped["secrets"] += 1
            continue
        try:
            encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0] if is_python else "utf-8-sig"
            decoded = data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        except (UnicodeError, SyntaxError, LookupError):
            skipped["encoding"] += 1
            continue
        selected.append(FileData(
            path, "python" if is_python else "markdown", hashlib.sha256(data).hexdigest(),
            size, decoded,
        ))
    if not any(item.language == "python" for item in selected):
        raise ImportRejected("В репозитории нет подходящих файлов Python.")
    return sorted(selected, key=lambda item: item.path), dict(skipped)
