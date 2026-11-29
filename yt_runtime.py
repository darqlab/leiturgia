"""JS runtime detection for yt-dlp (stdlib only; no yt_dlp/flask imports).

yt-dlp enables only deno by default; node and bun need an explicit option, so
only deno counts as "enabled" here.
"""
import shutil

ENABLED_RUNTIME = 'deno'
OTHER_RUNTIMES = ('node', 'bun')


def detect_js_runtime(which=shutil.which):
    """Return 'deno' if yt-dlp can use it by default, else None."""
    return ENABLED_RUNTIME if which(ENABLED_RUNTIME) else None


def detect_other_runtimes(which=shutil.which):
    """Return the names of node/bun found on PATH (not enabled by default)."""
    return [name for name in OTHER_RUNTIMES if which(name)]


def runtime_log_message(name, others=()):
    """Build the one-line startup log message."""
    if name:
        return f"yt-dlp JS runtime: {name}"
    if others:
        return (f"yt-dlp JS runtime: none enabled (found {', '.join(others)}; "
                "install deno on the service PATH, e.g. /usr/local/bin)")
    return "yt-dlp JS runtime: none found (YouTube downloads may be limited; install deno)"
