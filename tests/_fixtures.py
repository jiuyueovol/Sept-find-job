"""Isolated test data homes with inherited Windows ACLs."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4


@contextmanager
def _temporary_directory():
    if os.name != "nt":
        with tempfile.TemporaryDirectory() as directory:
            yield directory
        return

    # Python 3.13+ uses a private Windows ACL for mode 0o700. A restricted
    # runner needs the temporary parent's inherited ACL for child processes.
    base = Path(tempfile.gettempdir()).resolve()
    directory = base / ("sept-find-job-test-" + uuid4().hex)
    directory.mkdir()
    try:
        yield str(directory)
    finally:
        shutil.rmtree(directory)


def temporary_directory(test):
    stack = ExitStack()
    test.addCleanup(stack.close)
    return stack.enter_context(_temporary_directory())
