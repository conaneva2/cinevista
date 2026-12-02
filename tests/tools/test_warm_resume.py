import io
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from probe_warm_resume import first_fault, loader_rom, PM_STACK
from warm_resume import ELF_HEADER, PROGRAM_HEADER, write_elf
from virtual_camera import Console


def section(address, data):
    return SimpleNamespace(physicalAddr=address, size=len(data), contents=io.BytesIO(data))


class WarmResumeTests(unittest.TestCase):
    def test_only_saved_bytes_are_loaded_and_entry_is_physical(self):
        start = 0x80038000
        high = 0x88c00000
        out = io.BytesIO()
        write_elf(out, [section(high, b'12345678'), section(start, b'abcd')], high + 4)
        data = out.getvalue()
        header = ELF_HEADER.unpack_from(data)
        self.assertEqual((header[4], header[10]), (high + 4, 2))
        for i, (address, payload) in enumerate([(start, b'abcd'), (high, b'12345678')]):
            kind, pos, va, pa, size, mem, _, _ = PROGRAM_HEADER.unpack_from(data, 52 + 32 * i)
            self.assertEqual((kind, va, pa, size, mem), (1, address, address, len(payload), len(payload)))
            self.assertEqual(data[pos:pos + size], payload)

    def test_uncovered_or_overlapping_entries_are_rejected(self):
        base = 0x80004000
        for rows, entry in [([section(base, b'abcd')], base + 2),
                            ([section(base, b'abcd'), section(base + 1, b'efgh')], base)]:
            with self.assertRaises(ValueError):
                write_elf(io.BytesIO(), rows, entry)

    def test_loader_uses_two_literals_without_changing_saved_code(self):
        self.assertEqual(struct.unpack('<4I', loader_rom(0x80052d1c)),
                         (0xe59fd000, 0xe59ff000, PM_STACK, 0x80052d1c))

    def test_first_fault_matches_its_own_record(self):
        entry = 'Taking exception 3 [Prefetch Abort]\n'
        self.assertIsNone(first_fault(entry + 'Taking exception 4 [Data Abort]\nwith DFSR 0x1 DFAR 0xff\n'))
        self.assertEqual(first_fault(entry + 'with IFSR 0x2d IFAR 0x80052de4\n'),
                         {'kind':'Prefetch Abort', 'status':45, 'address':0x80052de4})

    def test_ui_reports_cpu_fault_without_promoting_to_desktop(self):
        with tempfile.TemporaryDirectory() as name:
            c = Console()
            c.mode, c.output = 'warm', Path(name)
            (c.output / 'result.json').write_text(json.dumps({'state':'guest_fault','fault':{'kind':'Prefetch Abort'}}))
            state = c.status()
            self.assertEqual(state['state'], 'warm_fault')
            self.assertFalse(state['android'])
            self.assertFalse(state['apk'])


class CommunityWarmTests(unittest.TestCase):
    def test_nand_accumulators_come_from_the_relocated_driver_object(self):
        from check_stock_nand_state import ACCESS_SLICES, MODULE_BASE, OBJECT_LITERALS, TEXT_OFFSET
        from check_stock_nand_state import accumulator_object, driver_irq_state
        driver = bytes(range(256)) * 160
        memory = {MODULE_BASE + off: driver[TEXT_OFFSET + off:TEXT_OFFSET + off + length]
                  for off, length in ACCESS_SLICES}
        address = 0x3f01e258
        memory.update({MODULE_BASE + off: struct.pack('<I', address) for off in OBJECT_LITERALS})
        memory[address] = struct.pack('<III', 0x3000, 0x40, 1)

        def read(pos, size):
            return memory[pos][:size]

        self.assertEqual(driver_irq_state(read, accumulator_object(read, driver)),
                         dict(bank_accumulator=0x3000, dma_accumulator=0x40, wake_flag=1))
        memory[MODULE_BASE + OBJECT_LITERALS[1]] = struct.pack('<I', address + 4)
        with self.assertRaises(ValueError):
            accumulator_object(read, driver)

    def test_reset_wait_requires_matching_guest_observations(self):
        from community_warm_resume import waiting_for_masked_reset
        counts = [0, 4, 0, 0]
        command = dict(r3=1, r4=0xc2840000, status=0)
        wait = dict(r3=1, status=8192, enable=8, global_enable=1)
        samples = dict(command=command, irq_wait=wait)
        report = dict(stop_reason='guest_watchdog_reset', nand_base_unchanged=True, nand_samples=samples,
                      broadcast=dict(four_online=True, storage_resume_entered=True),
                      nand_irq172_before=counts, nand_irq172_after=counts)
        self.assertTrue(waiting_for_masked_reset(report))
        for change in (dict(stop_reason='data_abort'), dict(nand_irq172_after=[1, 4, 0, 0]),
                       dict(nand_samples=dict(samples, returned={})), dict(nand_base_unchanged=False),
                       dict(nand_samples=dict(samples, irq_wait=dict(wait, enable=8192)))):
            self.assertFalse(waiting_for_masked_reset(dict(report, **change)))

    def test_return_requires_saved_frame_and_syscore(self):
        from community_warm_resume import CALLER, STAGES, returned_on_saved_stack
        saved = 0x4d5dfe60
        rows = [{'pc': hex(pc), 'sp': hex(sp)} for pc, sp in zip(STAGES, [0, saved, saved + 40, 0])]
        self.assertTrue(returned_on_saved_stack(rows, saved, CALLER))
        self.assertFalse(returned_on_saved_stack(rows[:-1], saved, CALLER))
        self.assertFalse(returned_on_saved_stack(rows, saved + 4, CALLER))
        self.assertFalse(returned_on_saved_stack(rows, saved, CALLER + 4))

    def test_smp_requires_new_kernel_messages_and_online_mask_transition(self):
        from community_warm_resume import device_progress
        lines = [f'<6>[ 0.4000] CPU{i} is up'.encode() for i in (1, 2, 3)]
        lines.append(b'<6>[ 0.4200] UDIF: resume start: mumindrv')
        result = device_progress(lines, 1, 15)
        self.assertTrue(result['four_online'])
        self.assertTrue(result['storage_resume_entered'])
        self.assertFalse(result['storage_resume_returned'])
        for partial, before, after in [(lines[:2], 1, 15), (lines, 1, 3), (lines, 15, 15)]:
            self.assertFalse(device_progress(partial, before, after)['four_online'])

    def test_page_flush_requires_end_cursor_and_same_stack(self):
        from unittest.mock import Mock
        from community_warm_resume import FLUSH_RETURN, observe_resume_point
        rsp = Mock()
        rsp.command.return_value = 'OK'
        rsp.register.return_value = 0x4000
        frame = dict(start=0x1000, end=0x3000, end_cursor=0x3000, caller=FLUSH_RETURN, stack=0x4000)
        for field, value in [('stack', 8), ('end_cursor', 0x2000), ('caller', 0)]:
            invalid = dict(frame, **{field: value})
            observe_resume_point(rsp, FLUSH_RETURN, 'T05thread:01;', invalid)
            self.assertNotIn('returned_pages', invalid)
        observe_resume_point(rsp, FLUSH_RETURN, 'T05thread:02;', frame)
        self.assertNotIn('returned_pages', frame)
        observe_resume_point(rsp, FLUSH_RETURN, 'T05thread:01;', frame)
        self.assertEqual(frame['returned_pages'], 2)

    def test_ring_delta_ignores_old_text_and_handles_wrap(self):
        from community_warm_resume import fresh_log
        self.assertEqual(fresh_log((7, b'WARMBOOT'), (7, b'WARMBOOT')), b'')
        self.assertEqual(fresh_log((0xffffffff, b'12345678'), (1, b'b234567a')), b'ab')

    def test_ui_reports_watchdog_with_android_still_pending(self):
        with tempfile.TemporaryDirectory() as name:
            c = Console()
            c.mode, c.output = 'warm', Path(name)
            (c.output / 'result.json').write_text(json.dumps({'state': 'kernel_resumed', 'stop_reason': 'guest_watchdog_reset'}))
            status = c.status()
            self.assertEqual(status['state'], 'warm_watchdog')
            self.assertTrue(status['linux'])
            self.assertFalse(status['android'])
            self.assertFalse(status['apk'])


class CheckpointTests(unittest.TestCase):
    def test_replay_needs_equal_cpu_memory_and_device_readback(self):
        from warm_checkpoint import compare
        record = {'ram_sha256': 'a', 'cores': ['b'], 'devices': {
            'wdt_ctrl': 0x80001012, 'wdt_cmp': 500500, 'wdt_count': 200500}}
        self.assertEqual(compare(record, record), 300000)
        for key, val in [('ram_sha256', 'x'), ('cores', ['x']),
                         ('devices', dict(record['devices'], wdt_count=200501))]:
            with self.assertRaises(ValueError):
                compare(record, dict(record, **{key: val}))
        broken = dict(record, devices=dict(record['devices'], wdt_ctrl=0))
        with self.assertRaises(ValueError):
            compare(broken, broken)

    def test_checkpoint_status_keeps_android_and_install_gates_closed(self):
        with tempfile.TemporaryDirectory() as name:
            c = Console()
            c.mode, c.output = 'checkpoint', Path(name)
            (c.output / 'result.json').write_text(json.dumps({'state': 'checkpoint_replayed', 'verified_cpus': 4}))
            result = c.status()
            self.assertTrue(result['linux'])
            self.assertFalse(result['android'])
            self.assertFalse(result['apk'])
            self.assertEqual(result['state'], 'checkpoint_replayed')
