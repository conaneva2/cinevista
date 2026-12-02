"""Place the saved A7R II 4.01 DDR sections at their physical addresses for QEMU."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

from check_a6000_wbi import WBI_SHA

ELF_HEADER = struct.Struct('<16sHHIIIIIHHHHHH')
PROGRAM_HEADER = struct.Struct('<8I')
DDR_START, DDR_END = 0x80000000, 0xC0000000


def write_elf(stream, sections, entry):
    sections = sorted(sections, key=lambda item: item.physicalAddr)
    if not 0 < len(sections) < 65535:
        raise ValueError('无有效快照区段。')
    cursor = DDR_START
    covers_entry = False
    for item in sections:
        base, size = item.physicalAddr, item.size
        if base < cursor or size <= 0 or base + size > DDR_END:
            raise ValueError('快照区段重叠或超出 DDR。')
        covers_entry |= base <= entry and entry + 4 <= base + size
        cursor = base + size
    if not covers_entry:
        raise ValueError('恢复入口的指令没有保存在快照中。')
    ident = b'\x7fELF\x01\x01\x01' + bytes(9)
    stream.write(ELF_HEADER.pack(ident, 2, 40, 1, entry, 52, 0, 0x05000000,
                                 52, 32, len(sections), 0, 0, 0))
    offset = ELF_HEADER.size + PROGRAM_HEADER.size * len(sections)
    for item in sections:
        addr = item.physicalAddr
        stream.write(PROGRAM_HEADER.pack(1, offset, addr, addr, item.size, item.size, 7, 1))
        offset += item.size
    for item in sections:
        data = item.contents.read()
        if len(data) != item.size:
            raise ValueError('解压的快照区段长度不匹配。')
        stream.write(data)
    return {'sections': len(sections), 'saved_bytes': sum(item.size for item in sections),
            'entry': hex(entry), 'elf_bytes': offset}


def convert(path, fwtool_root, output):
    with path.open('rb') as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
        if digest.hexdigest() != WBI_SHA:
            raise ValueError('休眠快照与 A7R II 4.01 原件不匹配。')
        source.seek(0)
        sys.path.insert(0, str(fwtool_root.resolve()))
        from fwtool.sony.wbi import readWbi, WbiHeader
        header = WbiHeader.unpack(source)
        sections = list(readWbi(source))
        if header.numSections != len(sections) or header.oDataSize != sum(s.size for s in sections):
            raise ValueError('区段总量与原快照头不一致。')
        with output.open('xb') as dest:
            try:
                return write_elf(dest, sections, header.resumeVector)
            except BaseException:
                output.unlink()
                raise


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description='为 QEMU 生成只含原厂快照已保存内存的本地 ELF')
    cli.add_argument('--wbi', required=True, type=Path)
    cli.add_argument('--fwtool-root', required=True, type=Path)
    cli.add_argument('--output', required=True, type=Path)
    args = cli.parse_args()
    print(json.dumps(convert(args.wbi, args.fwtool_root, args.output), indent=2))
