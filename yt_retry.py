"""Stdlib-only helper: retry a download once on HTTP 403 (issue #114).

Kept free of yt_dlp/flask imports so it can be unit-tested in CI without them.
"""
import re

_HTTP_403_RE = re.compile(r'HTTP Error 403(?!\d)')


def is_http_403(exc):
    """True if exc, or anything in its cause/context/exc_info chain, is an HTTP 403."""
    seen = set()
    stack = [exc]
    while stack:
        e = stack.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if getattr(e, 'status', None) == 403 or getattr(e, 'code', None) == 403:
            return True
        try:
            if _HTTP_403_RE.search(str(e)):
                return True
        except Exception:
            pass
        stack.append(getattr(e, '__cause__', None))
        stack.append(getattr(e, '__context__', None))
        ei = getattr(e, 'exc_info', None)
        if isinstance(ei, tuple) and len(ei) > 1:
            stack.append(ei[1])
    return False


def run_with_one_403_retry(attempt, on_retry=None):
    """Call attempt(); on an HTTP 403 call on_retry(exc) and attempt() once more.

    Any other exception propagates immediately. At most two attempt() calls.
    """
    try:
        return attempt()
    except Exception as exc:
        if not is_http_403(exc):
            raise
        if on_retry is not None:
            on_retry(exc)
    return attempt()
