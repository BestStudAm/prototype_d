import re
from dataclasses import dataclass
from urllib.parse import urlsplit


class ImportRejected(ValueError):
    """A safe, user-facing import error."""


@dataclass(frozen=True)
class Repository:
    url: str
    branch: str


def validate_repository(url: str, branch: str) -> Repository:
    if not url.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ImportRejected("Недопустимый адрес репозитория.")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ImportRejected("Недопустимый адрес репозитория.") from None
    if (
        parts.scheme != "https"
        or parts.netloc.lower() not in {"github.com", "gitlab.com"}
        or parts.query or parts.fragment or "?" in url or "#" in url
    ):
        raise ImportRejected("Разрешены только публичные HTTPS-адреса GitHub и GitLab без порта.")
    pieces = parts.path.removeprefix("/").split("/")
    if (
        len(pieces) < 2 or (parts.netloc.lower() == "github.com" and len(pieces) != 2)
        or any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", p) for p in pieces)
        or pieces[-1].endswith(".")
    ):
        raise ImportRejected("Недопустимый путь репозитория.")
    name = pieces[-1].removesuffix(".git")
    if not name or name.endswith("."):
        raise ImportRejected("Недопустимое имя репозитория.")
    if (
        len(branch) > 255 or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*", branch)
        or ".." in branch or branch.endswith(".")
        or any(not part or part.startswith(".") or part.endswith(".lock")
               for part in branch.split("/"))
    ):
        raise ImportRejected("Недопустимое имя ветки.")
    pieces[-1] = name
    return Repository(f"https://{parts.netloc.lower()}/{'/'.join(pieces)}.git", branch)
