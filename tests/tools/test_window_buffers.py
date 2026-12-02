from io import BytesIO
from types import SimpleNamespace
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from check_window_snapshot import SnapshotMemory
from window_buffers import decode_manager, inspect_live


def sample(name, base, size):
    return f'[Memspace info]\n    ptr:  0x11112220\n    name: {name}\n    phys: 0x{base:08x}\n    size: 0x{size:08x}\n'


def serial(*records, code=0):
    return 'CV_MA_BEGIN\n' + ''.join(records) + f'CV_MA_STATUS={code}\n'


class WindowBuffers(unittest.TestCase):
    def setUp(self):
        self.pool = (0xb0000000, 0x1000000)
        self.manager = bytearray(2064)
        self.slot = 3
        struct.pack_into('<I', self.manager, 4, 1 << self.slot)
        self.a = self.pool[0] + 0x4000
        self.start = 16 + 64 * self.slot
        struct.pack_into('<IIIIIHHIII', self.manager, self.start+16, 10, 0x131080, 1, self.a,
                         2560, 640, 480, 0x933, 1, 0x5080)

    def test_active_slot_from_bitmap_not_first_record(self):
        rows = decode_manager(self.manager, self.pool)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['slot'], self.slot)
        self.assertEqual((rows[0]['format'], rows[0]['usage']), (1, 0x933))
        self.assertEqual(rows[0]['pixel_address'], self.a + 0x5080)

    def test_live_reader_uses_reported_ranges_and_collapses_aliases(self):
        r = sample('BufferManager', self.pool[0]+256, 2064)
        data = serial(sample('ws_image_space', *self.pool), r, r)
        seen = []
        def read(addr, size):
            seen.append((addr, size))
            return self.manager
        result = inspect_live(data, read)
        self.assertEqual(seen, [(self.pool[0]+256, 2064)])
        self.assertEqual(result['slots'][0]['slot'], 3)

    def test_unavailable_or_conflicting_data_does_not_read_memory(self):
        def no_read(*args):
            self.fail('unexpected guest read')
        one = sample('BufferManager', self.pool[0]+256, 2064)
        for text in (serial(one), serial(one, code=1), '/ # echo CV_MA_BEGIN\n', serial(one)[:-2],
                     serial(sample('ws_image_space', *self.pool), one, sample('BufferManager', self.pool[0]+512, 2064))):
            self.assertNotEqual(inspect_live(text, no_read)['state'], 'observed')
        self.assertEqual(inspect_live(serial(sample('gl_common', *self.pool)), no_read)['state'], 'not_listed')

    def test_out_of_pool_or_truncated_record_is_rejected(self):
        with self.assertRaises(ValueError):
            decode_manager(self.manager[:-1], self.pool)
        struct.pack_into('<I', self.manager, self.start+28, self.pool[0]+self.pool[1]-4)
        with self.assertRaises(ValueError):
            decode_manager(self.manager, self.pool)

    def test_one_header_for_multiple_allocation_records(self):
        record = sample('BufferManager', self.pool[0] + 256, 2064).split('\n', 1)[1]
        data = serial(sample('ws_image_space', *self.pool), record)
        self.assertEqual(inspect_live(data, lambda *_: self.manager)['slots'][0]['slot'], 3)

    def test_snapshot_reads_adjacent_sections_and_rejects_gaps(self):
        def section(start, data):
            return SimpleNamespace(physicalAddr=start, size=len(data), contents=BytesIO(data))
        memory = SnapshotMemory([section(10, b'ab'), section(12, b'cd'), section(15, b'f')])
        self.assertEqual(memory.read(11, 3), b'bcd')
        with self.assertRaises(ValueError):
            memory.read(13, 3)
