from pathlib import Path
from uuid import uuid4

import pytest

from app.modules.git_import.client import GitClient
from app.modules.git_import.scanner import scan
from app.modules.git_import.storage import disk_bytes, workspace
from app.modules.git_import.validator import ImportRejected, validate_repository


@pytest.mark.parametrize("url", [
    "https://anything@example.com/a/b", "https://github.com.evil.example/a/b",
    "https://github.com:443/a/b", "http://github.com/a/b", "https://github.com/a/%2e%2e",
    "file:///tmp/x", "https://github.com/a/b?value=1", "C:/code",
])
def test_unsupported_git_sources(url: str) -> None:
    with pytest.raises(ImportRejected):
        validate_repository(url, "main")


@pytest.mark.parametrize("branch", ["--help", "../main", "main//test", "x.lock", "main:other"])
def test_invalid_branch(branch: str) -> None:
    with pytest.raises(ImportRejected):
        validate_repository("https://github.com/owner/project.git", branch)


def test_allowed_gitlab_project() -> None:
    result = validate_repository("https://gitlab.com/group/subgroup/project", "feature/readme")
    assert result.url == "https://gitlab.com/group/subgroup/project.git"


def test_storage_quota_and_cleanup(tmp_path: Path) -> None:
    with workspace(tmp_path, uuid4(), uuid4()) as arena:
        (arena / "object").write_bytes(b"012345")
        with pytest.raises(ImportRejected):
            disk_bytes(arena, 5)
        assert arena.is_dir()
    assert not arena.exists()


def test_tree_filters_and_rejects_empty_or_oversized_input() -> None:
    contents = {
        "1": b"def f():\n    return 3\n", "2": b"x\0x",
        "3": b'API_KEY = "abcdefghijklmno"',
    }

    def entry(key: str, path: str) -> bytes:
        return f"100644 blob {key} {len(contents[key])}\t{path}\0".encode()

    tree = b"".join([
        entry("1", "src/a.py"), entry("1", "vendor/a.py"), entry("2", "b.py"),
        entry("3", "c.py"), entry("1", "../x.py"),
        b"120000 blob 4 3\tlink.py\0",
    ])
    files, skipped = scan(tree, lambda oid, _: contents[oid], 10, 100, 1000)
    assert [row.path for row in files] == ["src/a.py"]
    assert skipped == {"excluded": 1, "binary": 1, "secrets": 1, "path": 1, "special": 1}
    for limits in [(1, 100, 1000), (10, 3, 1000), (10, 100, 10)]:
        with pytest.raises(ImportRejected):
            scan(tree, lambda oid, _: contents[oid], *limits)


def test_git_timeout_and_nonexistent_object(tmp_path: Path) -> None:
    with pytest.raises(ImportRejected, match="время"):
        GitClient(tmp_path, 10000, 0).tree("a" * 40)
    client = GitClient(tmp_path, 10000, 10)
    client._run("init", "--bare", "--template=")
    with pytest.raises(ImportRejected, match="не смог"):
        client.blob("a" * 40, 100)
