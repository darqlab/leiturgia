import os
from pathlib import Path
import subprocess
import sys
from html.parser import HTMLParser


def test_real_flask_eventlet_routes_in_isolated_runtime(tmp_path):
    # Optional interpreter selection for an existing application venv; never skips.
    python = os.environ.get('LEITURGIA_APP_TEST_PYTHON', sys.executable)
    result = subprocess.run([python, str(Path(__file__).with_name('preparation_http_probe.py')), str(tmp_path)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'HTTP/eventlet smoke: all assertions passed' in result.stdout

    class Scripts(HTMLParser):
        def __init__(self):
            super().__init__()
            self.inside = False
            self.blocks = []
        def handle_starttag(self, tag, attributes):
            attributes = dict(attributes)
            if tag == 'script':
                self.inside = 'src' not in attributes and attributes.get('type', '') != 'application/json'
                if self.inside: self.blocks.append('')
        def handle_endtag(self, tag):
            if tag == 'script': self.inside = False
        def handle_data(self, data):
            if self.inside: self.blocks[-1] += data
    scripts = Scripts()
    scripts.feed((tmp_path / 'operator.html').read_text())
    scripts.feed((tmp_path / 'settings.html').read_text())
    assert scripts.blocks
    for index, block in enumerate(scripts.blocks):
        javascript = tmp_path / f'operator-{index}.js'
        javascript.write_text(block)
        checked = subprocess.run(['node', '--check', str(javascript)], capture_output=True, text=True)
        assert checked.returncode == 0, checked.stderr
