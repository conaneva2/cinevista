"""Inspect window allocations in Sony's exact A7R II 4.01 factory warm-boot image."""
import argparse
from bisect import bisect_right
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

from check_a6000_wbi import WBI_SHA
from window_buffers import MANAGER_SIZE, decode_manager


class SnapshotMemory:
    def __init__(self, sections):
        self.sections = sorted(sections, key=lambda section: section.physicalAddr)
        self.starts = [section.physicalAddr for section in self.sections]
        self.cache = {}
        if any(a.physicalAddr + a.size > b.physicalAddr for a, b in zip(self.sections, self.sections[1:])):
            raise ValueError('快照含重叠物理区段。')

    def read(self, address, size):
        data = bytearray()
        while len(data) < size:
            current = address + len(data)
            index = bisect_right(self.starts, current) - 1
            if index < 0 or current >= self.starts[index] + self.sections[index].size:
                raise ValueError('请求的物理页没有保存在快照中。')
            section = self.sections[index]
            if index not in self.cache:
                chunk = section.contents.read()
                if len(chunk) != section.size:
                    raise ValueError('快照区段不完整。')
                self.cache[index] = chunk
            offset = current - self.starts[index]
            data.extend(self.cache[index][offset:offset + size - len(data)])
        return bytes(data)


def allocation(memory, node, name):
    obj = memory.read(node, 48)
    if obj[28:44].split(b'\0', 1)[0] != name:
        raise ValueError('MA 对象名称不匹配。')
    return struct.unpack_from('<II', obj, 8)


def virtual_read(memory, pgd, address, size):
    """Read via the saved ARM coarse table and small-page descriptors."""
    out = bytearray()
    while len(out) < size:
        at = address + len(out)
        l1, = struct.unpack('<I', memory.read(pgd + (at >> 20) * 4, 4))
        if l1 & 3 != 1:
            raise ValueError('客体一级页表条目不匹配。')
        pte, = struct.unpack('<I', memory.read((l1 & ~1023) + ((at >> 12) & 255) * 4, 4))
        if not pte & 2:
            raise ValueError('客体二级页表条目不匹配。')
        pos = (pte & ~4095) | (at & 4095)
        out.extend(memory.read(pos, min(size - len(out), 4096 - (at & 4095))))
    return bytes(out)


def android_layer(memory, rows, gralloc):
    elf = gralloc.read_bytes()
    if hashlib.sha256(elf).hexdigest() != '99836b251addd5c98907622ae04a22d0b19dba20f10696fbc4b07d890d6e9403':
        raise ValueError('窗口模块没有匹配 4.01 原件。')
    pgd = 0x8d33f000
    # HMI and the initialized singleton share the same saved .data page.
    module = memory.read(0x88a8d000, 0x174)
    slide = struct.unpack_from('<I', module, 8)[0] - 0xc7e1

    def read(address, length):
        return virtual_read(memory, pgd, address, length)

    if read(slide + 0xf000, len(module)) != module or any(
            read(slide + k, 64) != elf[k:k + 64] for k in (0x6000, 0x6290)):
        raise ValueError('窗口模块加载映射不一致。')
    if struct.unpack_from('<I', module, 0x134)[0] != 1:
        raise ValueError('窗口客户端尚未初始化。')
    obj = module[0x138:]
    count, _, window = struct.unpack_from('<III', obj, 44)
    if count != 2:
        raise ValueError('没有读到原窗口的两个已登记句柄。')
    vptr, params = struct.unpack('<II', read(window, 8))
    if vptr != slide + 0xec60:
        raise ValueError('窗口对象类型不匹配。')
    state = read(params, 0x5a)
    name = state[44:76].split(b'\0', 1)[0]
    index = state[89]
    if name != b'DI_ANDROID_APP' or index >= count:
        raise ValueError('窗口名称或前台索引不一致。')
    handles = [struct.unpack_from('<5I', obj, 4 + 20 * i) for i in range(count)]
    slots = {row['slot']: row for row in rows}
    for width, height, fmt, _, slot in handles:
        record = slots.get(slot)
        if record is None or (width, height, fmt) != (record['width'], record['height'], record['format']):
            raise ValueError('窗口句柄与管理区记录不一致。')
    selected = slots[handles[index][4]]
    if struct.unpack_from('<4h', state, 12) != (0, 0, selected['width'], selected['height']):
        raise ValueError('窗口矩形与所选缓冲不匹配。')
    return {'name': name.decode(), 'registered_slots': [h[4] for h in handles],
            'front_index': index, 'selected_slot': selected['slot']}


def export_saved_layer(memory, row, output):
    # Only this digest-pinned capture is supported. Its constant pixels allow
    # exact reconstruction without assumptions about tiling, flipping or blending.
    pixels = memory.read(row['pixel_address'], row['pixel_bytes'])
    if row['format'] != 1 or row.get('uniform_word') != '0xff000000':
        raise ValueError('此图层的像素布局尚未核实。')
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    pitch = row['pitch']
    scanlines = b''.join(b'\0' + pixels[i:i + pitch] for i in range(0, len(pixels), pitch))
    ihdr = struct.pack('>IIBBBBB', row['width'], row['height'], 8, 6, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(scanlines)) + chunk(b'IEND', b'')
    with output.open('xb') as dest:
        dest.write(png)


def inspect_snapshot(path, fwtool_root, gralloc, export=None):
    if hashlib.sha256(path.read_bytes()).hexdigest() != WBI_SHA:
        raise ValueError('仅支持已核验的 4.01 原厂休眠快照。')
    sys.path.insert(0, str(fwtool_root.resolve()))
    from fwtool.sony.wbi import readWbi
    with path.open('rb') as source:
        memory = SnapshotMemory(readWbi(source))
        # These are MA list nodes in this exact saved image, never live-board addresses.
        pool = allocation(memory, 0x8db8d820, b'ws_image_space')
        manager = allocation(memory, 0x8dd0fd20, b'BufferManager')
        alias = allocation(memory, 0x8b50b6e0, b'BufferManager')
        if manager != alias or manager[1] != MANAGER_SIZE or not (
                pool[0] <= manager[0] and manager[0] + manager[1] <= pool[0] + pool[1]):
            raise ValueError('快照的窗口管理区映射不一致。')
        rows = decode_manager(memory.read(*manager), pool)
        for row in rows:
            if 'pixel_address' not in row:
                continue
            pixels = memory.read(row['pixel_address'], row['pixel_bytes'])
            row['sha256'] = hashlib.sha256(pixels).hexdigest()
            first = pixels[:4]
            row['uniform_word'] = (hex(int.from_bytes(first, 'little'))
                                   if pixels == first * (len(pixels) // 4) else None)
        layer = android_layer(memory, rows, gralloc)
        if export is not None:
            selected = next(row for row in rows if row['slot'] == layer['selected_slot'])
            export_saved_layer(memory, selected, export)
    return {'android_layer': layer, 'source': 'stock_4.01_wbi', 'pool': pool[0], 'manager': manager[0],
            'slots': rows, 'panel_scanout_verified': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='读取原厂 4.01 快照中的窗口缓冲记录')
    parser.add_argument('--wbi', required=True, type=Path)
    parser.add_argument('--fwtool-root', required=True, type=Path)
    parser.add_argument('--gralloc', required=True, type=Path)
    parser.add_argument('--export-layer', type=Path, help='另存快照中的 Android 应用图层 PNG')
    args = parser.parse_args()
    try:
        print(json.dumps(inspect_snapshot(args.wbi, args.fwtool_root, args.gralloc, args.export_layer), indent=2))
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(1, str(exc) + '\n')
