"""UTF-8 JSON storage and command-line I/O shared by the scripts."""

import json
import math
import os
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
import time


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def data_home(home=None, *, resolve=True):
    if home is None:
        home = os.environ.get("SEPT_FIND_JOB_HOME") or Path.home() / ".job-skills"
    path = Path(home).expanduser()
    return path.resolve() if resolve else path.absolute()


def _parse_finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("JSON 不支持非有限浮点数")
    return value


def _reject_json_constant(constant):
    raise ValueError(f"JSON 不支持非有限常量 {constant}")


def parse_json(text):
    try:
        return json.loads(text, parse_constant=_reject_json_constant, parse_float=_parse_finite_float)
    except RecursionError:
        raise ValueError("JSON 嵌套过深") from None


def validate_outside_git(path):
    """Reject both a path inside a checkout and a link into one."""
    path = Path(path).absolute()
    lock_path = path.with_name(path.name + ".lock")
    candidates = {path.parent, path.resolve().parent, lock_path.parent}
    if lock_path.is_symlink():
        raise ValueError("锁文件不能是符号链接")
    candidates.add(lock_path.resolve().parent)
    for directory in candidates:
        for parent in (directory, *directory.parents):
            marker = parent / ".git"
            if parent == PROJECT_ROOT or marker.exists() or marker.is_symlink():
                raise ValueError("数据文件必须存放在 Git 仓库之外")


def read_json(path, default=None):
    try:
        return parse_json(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def read_object(path):
    value = read_json(path, {})
    if not isinstance(value, dict):
        raise ValueError("JSON 数据文件应包含一个对象")
    return value


def write_text(path, value):
    """Replace a file atomically, without exposing a partially written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(value)
            temporary.flush()
            os.fsync(temporary.fileno())
        except BaseException:
            temporary.close()
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(6):
            try:
                temporary_path.replace(path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 5:
                    raise
                time.sleep(0.05)
    finally:
        temporary_path.unlink(missing_ok=True)


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


@contextmanager
def file_lock(path):
    """Serialize read/modify/write transactions across local processes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    if lock_path.is_symlink():
        raise ValueError("锁文件不能是符号链接")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 10
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
        # Closing the handle releases either kind of lock, including on error.


def print_json(value):
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(payload.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:
        sys.stdout.write(payload)
