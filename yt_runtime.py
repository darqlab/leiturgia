"""JS runtime detection for yt-dlp (stdlib only; no yt_dlp/flask imports)."""
import shutil

RUNTIMES = ('deno', 'node', 'bun')


def detect_js_runtime(which=shutil.which):
    """Return the first available JS runtime name (deno, node, bun) or None."""
    for name in RUNTIMES:
        if which(name):
            return name
    return None


def runtime_log_message(name):
    """Build the one-line startup log message for a detected runtime (or None)."""
    if name:
        return f"yt-dlp JS runtime: {name}"
    return "yt-dlp JS runtime: none found (YouTube downloads may be limited; install deno)"
