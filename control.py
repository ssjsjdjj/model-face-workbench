"""Read health or stop only this folder's local background service."""
import argparse
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def health(port=8769, timeout=2):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=timeout) as response:
            value = json.load(response)
        return value if value.get('application') == 'face-workbench' else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def belongs_to(value, data):
    return bool(value and Path(value.get('data_directory', '')).resolve() == Path(data).resolve())


def stop(data=ROOT / 'data', port=8769):
    value = health(port)
    if not belongs_to(value, data):
        return False
    base = f'http://127.0.0.1:{port}'
    with urllib.request.urlopen(base, timeout=3) as response:
        html = response.read().decode('utf-8')
    token = re.search(r'name="workbench-token" content="([^"]+)"', html).group(1)
    request = urllib.request.Request(base + '/api/action', data=b'{"action":"shutdown"}',
        headers={'Content-Type':'application/json', 'X-Workbench-Token':token})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response).get('ok', False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', default=str(ROOT / 'data'))
    parser.add_argument('--port', type=int, default=8769)
    parser.add_argument('command', choices=['health', 'stop'])
    args = parser.parse_args()
    if args.command == 'stop':
        stop(args.data, args.port)
    else:
        print(json.dumps(health(args.port), ensure_ascii=False))
