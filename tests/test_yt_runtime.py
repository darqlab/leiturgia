from yt_runtime import detect_js_runtime, detect_other_runtimes, runtime_log_message


def _which_for(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_deno_present():
    assert detect_js_runtime(_which_for('deno')) == 'deno'


def test_absent():
    assert detect_js_runtime(_which_for()) is None
    assert detect_other_runtimes(_which_for()) == []


def test_deno_wins_when_others_present():
    assert detect_js_runtime(_which_for('node', 'deno', 'bun')) == 'deno'


def test_node_only_is_not_enabled():
    assert detect_js_runtime(_which_for('node')) is None
    assert detect_other_runtimes(_which_for('node')) == ['node']


def test_bun_and_node_listed():
    assert detect_other_runtimes(_which_for('bun', 'node')) == ['node', 'bun']


def test_log_messages():
    assert runtime_log_message('deno') == "yt-dlp JS runtime: deno"
    assert runtime_log_message(None) == (
        "yt-dlp JS runtime: none found (YouTube downloads may be limited; install deno)")
    assert runtime_log_message(None, ['node']) == (
        "yt-dlp JS runtime: none enabled (found node; "
        "install deno on the service PATH, e.g. /usr/local/bin)")
