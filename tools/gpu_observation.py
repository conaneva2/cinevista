"""Compare the guest's first simple P3D batch with the upstream host decoder."""
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'third_party/bionz_x_p3d'))
from dmp_p3d import P3dCommandListDecoder


def compare_batch(raw, submission):
    commands = submission['commands']
    count = submission['units']
    if not 0 < count <= 256 or len(raw) != count * 8 or len(commands) != count:
        return {'state': 'incomplete'}
    # The current guest observer emits one row only for a full single-register
    # write. Compare every row in order, even if the same register occurs twice.
    matches = all(
        cmd['index'] == index and header == (int(cmd['register'], 16) << 16 | 0xf000)
        and value == int(cmd['value'], 16)
        for index, (cmd, (header, value)) in enumerate(zip(commands, struct.iter_unpack('<II', raw)))
    )
    result = P3dCommandListDecoder(max_entries=count).decode_bytes(raw)
    expected = {int(cmd['register'], 16): int(cmd['value'], 16) for cmd in commands}
    matches = matches and result.stop_reason is None and result.entries_executed == count and result.registers == expected
    return {'state': 'agrees' if matches else 'differs', 'entries': result.entries_executed,
            'marker_seen': result.finalized, 'draws': len(result.draws),
            'sha256': hashlib.sha256(raw).hexdigest()}


def read_first_batch(socket_path, submission):
    if not submission or not (submission.get('stop') or '').startswith('execution-unimplemented '):
        return {'state': 'unobserved'}
    address, size = int(submission['address'], 16), submission['size']
    if not (0 < size == submission['units'] * 8 <= 2048 and
            0x80000000 <= address and address + size <= 0xc0000000):
        return {'state': 'outside_capture_range'}
    return compare_batch(read_frozen_ram(socket_path, address, size), submission)


def read_frozen_ram(socket_path, address, size):
    """Read a bounded DDR slice with all guest CPUs stopped at the end of this run."""
    if not (0 < size <= 2064 and 0x80000000 <= address and address + size <= 0xc0000000):
        raise ValueError('只允许读取已核对的客体内存范围。')
    scratch = socket_path.parent / 'ram-sample'
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(2)
        connection.connect(str(socket_path))
        with connection.makefile('rwb') as stream:
            if 'QMP' not in json.loads(stream.readline()):
                raise ValueError('缺少本机 QEMU 监控握手。')
            for cmd, args in [('qmp_capabilities', {}), ('stop', {}),
                              ('pmemsave', {'val': address, 'size': size, 'filename': str(scratch)})]:
                stream.write(json.dumps({'execute': cmd, 'arguments': args, 'id': cmd}).encode() + b'\n')
                stream.flush()
                while True:
                    line = stream.readline()
                    if not line:
                        raise ValueError('本机 QEMU 监控提前关闭。')
                    response = json.loads(line)
                    if response.get('id') == cmd:
                        if 'return' not in response:
                            raise ValueError('本机 QEMU 无法完成读取。')
                        break
    data = scratch.read_bytes()
    scratch.unlink()
    if len(data) != size:
        raise ValueError('客体内存采样不完整。')
    return data
