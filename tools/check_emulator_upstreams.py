"""Compare public upstream heads to reviewed commits, without updating the lock."""
import json
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
API = 'https://api.github.com/repos/'


def fetch_json(url):
    request = Request(url, headers={'Accept': 'application/vnd.github+json',
                                    'User-Agent': 'CineVista-source-check'})
    with urlopen(request, timeout=10) as response:
        data = response.read(131073)
    if len(data) > 131072:
        raise ValueError('单项索引超过 128 KiB')
    return json.loads(data)


def check_source(source, fetch=fetch_json):
    repo, pinned = source['repo'], source['reviewed']
    try:
        head = fetch(API + repo + '/commits?per_page=1')[0]['sha']
    except HTTPError as exc:
        fallback = source.get('fallback_repo')
        if exc.code != 404 or not fallback:
            raise
        commit = fetch(API + fallback + '/git/commits/' + pinned)
        if commit['sha'] != pinned:
            raise ValueError('备用地址返回的提交与已核对版本不符')
        return False, '原地址 404，无法检查新提交。已核对版本仍可访问 https://github.com/' + fallback + '/tree/' + pinned
    if head == pinned:
        return True, head[:12] + ' 已核对 ' + source['scope']
    return True, '有新提交 https://github.com/' + repo + '/compare/' + pinned + '...' + head


def main():
    all_heads_visible = True
    for source in json.loads((ROOT / 'config/emulator-upstreams.json').read_text()):
        try:
            visible, message = check_source(source)
            print(source['repo'], message)
            all_heads_visible = all_heads_visible and visible
        except (URLError, OSError, ValueError, KeyError, IndexError) as exc:
            print(source['repo'], '查询失败', str(exc), file=sys.stderr)
            all_heads_visible = False
    return int(not all_heads_visible)


if __name__ == '__main__':
    raise SystemExit(main())
