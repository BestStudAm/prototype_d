import re
from urllib.parse import quote

from app.modules.generation.schemas import Section
from app.modules.retrieval.search import Hit


def escape_markdown(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+.!|<>])", r"\\\1", text)


def source_url(repository: str, commit_sha: str, hit: Hit) -> str:
    base = repository.removesuffix(".git").rstrip("/")
    prefix = "/-/blob/" if base.startswith("https://gitlab.com/") else "/blob/"
    return f"{base}{prefix}{commit_sha}/{quote(hit.path)}#L{hit.start_line}-L{hit.end_line}"


def render(
    title: str, repository: str, commit_sha: str, sections: list[Section],
    hits: dict[object, Hit], signature: str | None, *, limited: bool, fake: bool,
    facts: dict[int, str],
) -> str:
    lines = [f"# {escape_markdown(' '.join(title.splitlines()))}", "", f"Снимок: `{commit_sha}`", ""]
    if fake:
        lines += ["> Режим Fake: нейросеть не вызывалась.", ""]
    if limited:
        lines += ["> Обзор охватывает выбранные фрагменты, а не весь репозиторий.", ""]
    if signature:
        fence = "~" * max(3, max((len(s) for s in re.findall(r"~+", signature)), default=0) + 1)
        lines += [f"{fence}python", signature, fence, ""]
    for i, section in enumerate(sections):
        lines += [
            "## " + escape_markdown(" ".join(section.title.splitlines())), "",
            escape_markdown(section.body), "",
        ]
        if i in facts:
            lines += [facts[i], ""]
        for ref in dict.fromkeys(section.source_ids):
            hit = hits[ref]
            where = escape_markdown(f"{hit.path}:{hit.start_line}–{hit.end_line}")
            lines.append(f"- [{where}]({source_url(repository, commit_sha, hit)})")
        lines.append("")
    return "\n".join(lines)
