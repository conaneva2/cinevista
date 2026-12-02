"""Report new public upstream heads without fetching repositories or updating the lock."""
import json
from pathlib import Path
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def main():
    failed = False
    for source in json.loads((ROOT / 'config/emulator-upstreams.json').read_text()):
        repo, pinned = source['repo'], source['reviewed']
        request = Request('https://api.github.com/repos/' + repo + '/commits?per_page=1',
                          headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'CineVista-source-check'})
        try:
            with urlopen(request, timeout=10) as response:
                data = response.read(131073)
            if len(data) > 131072:
                raise ValueError('单项索引超过 128 KiB')
            head = json.loads(data)[0]['sha']
            if head == pinned:
                print(repo, head[:12], '已核对', source['scope'])
            else:
                print(repo, '有新提交', 'https://github.com/' + repo + '/compare/' + pinned + '...' + head)
        except (URLError, OSError, ValueError, KeyError, IndexError) as exc:
            print(repo, '查询失败', str(exc), file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
