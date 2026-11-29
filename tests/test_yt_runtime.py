from yt_runtime import detect_js_runtime, runtime_log_message


def _which_for(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_deno_present():
    assert detect_js_runtime(_which_for('deno')) == 'deno'


def test_absent():
    assert detect_js_runtime(_which_for()) is None


def test_prefers_deno_over_node():
    assert detect_js_runtime(_which_for('node', 'deno', 'bun')) == 'deno'


def test_node_only():
    assert detect_js_runtime(_which_for('node')) == 'node'


def test_log_messages():
    assert runtime_log_message('deno') == "yt-dlp JS runtime: deno"
    assert runtime_log_message(None) == (
        "yt-dlp JS runtime: none found (YouTube downloads may be limited; install deno)")
