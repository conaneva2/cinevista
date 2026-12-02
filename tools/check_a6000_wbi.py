"""Read one verified 4.01 batch with the pinned external A6000 WBI reader."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

WBI_SHA = 'be50ea0942f4db2931c763572ac3e275ac29bee2147d6db64596bcddf4174279'
READER_SHA = 'a91bae3ec85cf8f74d5ea77a9a3cec76fd556163b5554d07add9f8216ae2bd2d'
OBJECT_SHA = '4e7304d2eb82b60c60a38fef79fbc4161d126134bc0b5aa0576d7bf8e24d0056'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def export_sections(image, parser, directory, targets):
    """Keep whole original sections containing requested ranges. Never fill gaps."""
    rows, found = [], set()
    with image.open('rb') as source, (directory / 'ram.bin').open('wb') as raw:
        for section in parser(source):
            within = {name for name, (addr, size, _) in targets.items()
                      if section.physicalAddr <= addr and addr + size <= section.physicalAddr + section.size}
            if not within:
                continue
            if found & within:
                raise ValueError('快照区间重复。')
            data = section.contents.read()
            if len(data) != section.size:
                raise ValueError('快照区段不完整。')
            rows.append((raw.tell(), section.physicalAddr, section.virtualAddr, len(data)))
            raw.write(data)
            found.update(within)
    if found != set(targets):
        raise ValueError('所需物理区间没有完整原始区段。')
    (directory / 'map.tsv').write_text(''.join('%x\t%x\t%x\t%x\n' % row for row in rows))
    return sum(r[3] for r in rows)


def check(args):
    reader = args.reader.resolve()
    if sha(reader.read_bytes()) != READER_SHA or sha(args.wbi.read_bytes()) != WBI_SHA:
        raise ValueError('快照或上游工具的版本不匹配。')
    sys.path.insert(0, str(args.fwtool_root.resolve()))
    from fwtool.sony.wbi import readWbi
    result = json.loads(args.result.read_text())
    batch, decoder = result['first_submission'], result['community_decoder']
    if (decoder['state'] != 'agrees' or batch['size'] != 32 or len(batch['commands']) != 4
            or batch['commands'][0]['register'] != '0x0116'):
        raise ValueError('本轮没有可复核的首批命令。')
    targets = {'first_batch': (int(batch['address'], 16), 32, decoder['sha256']),
               'source_object': (int(batch['commands'][0]['value'], 16) << 4, 128, OBJECT_SHA)}
    matches = {}
    with tempfile.TemporaryDirectory(prefix='cinevista-wbi-') as tmp:
        count = export_sections(args.wbi, readWbi, Path(tmp), targets)
        for name, (addr, size, expected) in targets.items():
            output = subprocess.check_output(
                [sys.executable, '-I', str(reader), hex(addr), str(size // 4)],
                env={**os.environ, 'A6K_WBI': tmp}, text=True, timeout=10)
            words = output.strip().split()
            if len(words) != size // 4 or any(not re.fullmatch('[a-fA-F0-9]{8}', w) for w in words):
                raise ValueError('上游读取器没有返回完整字。')
            data = b''.join(struct.pack('<I', int(w, 16)) for w in words)
            matches[name] = sha(data) == expected
    return {'matches': matches, 'section_bytes_exported_locally': count, 'reader_sha256': READER_SHA}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='用 A6000 上游读取器交叉核对 4.01 休眠快照')
    for flag in ('reader', 'wbi', 'fwtool-root', 'result'):
        parser.add_argument('--'+flag, type=Path, required=True)
    try:
        report = check(parser.parse_args())
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        parser.exit(1, str(exc)+'\n')
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if all(report['matches'].values()) else 1)
