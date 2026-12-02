"""Read the original 4.01 window manager's allocation records, independent of panel scan-out."""
import re
import struct

MANAGER_SIZE = 16 + 32 * 64


def decode_manager(raw, pool):
    if len(raw) != MANAGER_SIZE:
        raise ValueError('窗口管理区长度不匹配。')
    base, length = pool
    active = struct.unpack_from('<I', raw, 4)[0]
    rows = []
    for slot in range(32):
        if not active & (1 << slot):
            continue
        fields = struct.unpack_from('<IIIIIhhIII', raw, 16 + slot * 64 + 16)
        pid, size, fmt, address, pitch, width, height, usage, mapped, offset = fields
        if not (base <= address and size > 0 and address + size <= base + length):
            raise ValueError('活动窗口的分配区间超出窗口内存池。')
        row = dict(slot=slot, owner_pid=pid, allocation=address, size=size, format=fmt, pitch=pitch,
                   width=width, height=height, usage=usage, mapped=mapped, offset=offset)
        if fmt == 1 and width > 0 and height > 0 and pitch == width * 4 and offset % 4 == 0:
            if offset + pitch * height > size:
                raise ValueError('窗口像素区间超出分配。')
            row['pixel_address'] = address + offset
            row['pixel_bytes'] = pitch * height
        rows.append(row)
    return rows


def inspect_live(serial, read_ram):
    lines = serial.replace('\r', '').split('\n')
    if lines.count('CV_MA_BEGIN') != 1:
        return {'state': 'unsampled'}
    body = lines[lines.index('CV_MA_BEGIN') + 1:]
    end = next((i for i, line in enumerate(body) if re.fullmatch(r'CV_MA_STATUS=\d+', line)), None)
    if end is None or body[end] != 'CV_MA_STATUS=0':
        return {'state': 'unavailable'}
    report = '\n'.join(body[:end])
    header = re.search(r'(?m)^\[Memspace info\][ \t]*$', report)
    if not header:
        return {'state': 'unavailable'}
    parts = re.split(r'(?m)^\[Memspace info\][ \t]*$|(?=^[ \t]*ptr:[ \t]*0x)', report[header.end():])
    entries = [part for part in parts if part.strip()]
    spaces = {}
    for block in entries:
        name = re.search(r'^[ \t]*name:[ \t]*(.*?)[ \t]*$', block, re.M)
        addr = re.search(r'^[ \t]*phys:[ \t]*(0x[0-9A-Fa-f]+)[ \t]*$', block, re.M)
        size = re.search(r'^[ \t]*size:[ \t]*(0x[0-9A-Fa-f]+)[ \t]*$', block, re.M)
        if not addr or not size:
            return {'state': 'unavailable'}
        spaces.setdefault(name[1] if name else '', set()).add((int(addr[1], 16), int(size[1], 16)))
    if not entries:
        return {'state': 'unavailable'}
    spaces_report = sorted(name for name in spaces if name)
    pools, managers = spaces.get('ws_image_space', set()), spaces.get('BufferManager', set())
    if not managers:
        return {'state': 'not_listed', 'spaces': spaces_report}
    if len(pools) != 1 or len(managers) != 1:
        return {'state': 'ambiguous'}
    pool = next(iter(pools))
    addr, size = next(iter(managers))
    if not (0x80000000 <= pool[0] <= addr and size == MANAGER_SIZE
            and addr + size <= pool[0] + pool[1] <= 0xc0000000):
        return {'state': 'invalid_range'}
    return {'state': 'observed', 'manager': addr, 'pool': pool[0], 'pool_bytes': pool[1],
            'slots': decode_manager(read_ram(addr, size), pool)}
