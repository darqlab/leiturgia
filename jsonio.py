import json
import os
import tempfile


def atomic_write_json(path, data, *, indent=2, durable=False):
    """Write JSON to `path` atomically: temp file in the same dir, fsync, then replace.

    Guarantees a concurrent reader sees either the old complete file or the new
    complete file — never a partially-written one. With durable=True, fsync the
    containing directory after replacement. An exception after replace means the
    new complete file may be visible; callers must reconcile instead of rollback.
    """
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":") if indent is None else None)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if durable:
            directory_fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
