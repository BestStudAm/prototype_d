import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree
from uuid import UUID, uuid4

from app.modules.git_import.validator import ImportRejected


def _directory(path: Path) -> None:
    path.mkdir(exist_ok=True, mode=0o700)
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise ImportRejected("Небезопасный путь хранилища.")


@contextmanager
def workspace(root: Path, project_id: UUID, attempt_id: UUID) -> Iterator[Path]:
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    _directory(root)
    project = root / project_id.hex
    _directory(project)
    if project.resolve().parent != root.resolve():
        raise ImportRejected("Недопустимая область хранилища.")
    temp = project / f".tmp-{uuid4().hex}"
    temp.mkdir(mode=0o700)
    final = project / attempt_id.hex
    try:
        if final.exists() or final.is_symlink():
            raise ImportRejected("Область попытки уже существует.")
        os.rename(temp, final)
    except BaseException:
        temp.rmdir()
        raise
    try:
        yield final
    finally:
        rmtree(final)


def disk_bytes(root: Path, limit: int) -> int:
    total = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        if any((Path(folder) / name).is_junction() or (Path(folder) / name).is_symlink()
               for name in dirs):
            raise ImportRejected("Недопустимый путь во временной области Git.")
        for name in files:
            path = Path(folder) / name
            try:
                total += path.lstat().st_size
            except FileNotFoundError:
                continue  # Git atomically renames temporary pack files.
            if total > limit:
                raise ImportRejected("Репозиторий превышает допустимый размер.")
    return total
