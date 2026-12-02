import sys
import struct
import unittest
import json
import tempfile
from unittest.mock import Mock, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from virtual_camera import Console, boot_status, safe_asset
from native_window import command, first_submission
from gpu_observation import compare_batch


class VirtualCameraContracts(unittest.TestCase):
    def test_echoed_command_is_not_success(self):
        s = boot_status('/ # echo DMM_INSMOD_STATUS=0\n', True)
        self.assertFalse(s['dmm'])

    def test_driver_success_does_not_claim_android_or_apk(self):
        s = boot_status('ULOGIO_INSMOD_STATUS=0\nDMM_INSMOD_STATUS=0\n', False)
        self.assertTrue(s['ulogio'])
        self.assertTrue(s['dmm'])
        self.assertFalse(s['android'])
        self.assertFalse(s['apk'])

    def test_failure_survives_normal_host_exit(self):
        s = boot_status('DMM_INSMOD_STATUS=0\nEntering exception monitor.\n', False)
        self.assertEqual(s['state'], 'stopped_at_error')

    def test_assets_cannot_expose_firmware_or_workspace(self):
        self.assertEqual(safe_asset('/'), 'index.html')
        for path in ('/../config.json', '/.local/firmware', '/%2e%2e/a', '/server.py'):
            self.assertIsNone(safe_asset(path))

    def test_native_probe_keeps_unknown_irq_separate_from_zero(self):
        sample = boot_status('/ # echo GRM_GLES_INSMOD_STATUS=0', True)
        self.assertFalse(sample['gles'])
        self.assertIsNone(sample['gpu_interrupts'])
        sample = boot_status('GRM_GLES_INSMOD_STATUS=0\n 76: 0 GIC dmpgles2\n', False)
        self.assertTrue(sample['gles'])
        self.assertEqual(sample['gpu_interrupts'], 0)
        self.assertFalse(sample['android'])

    def test_first_batch_never_borrows_a_later_completion(self):
        trace = ('sugi-fetch: submit addr=0x1000 units=1 bytes=8\n'
                 'sugi-fetch: unit=0 id=0x0116 value=0x1234\n'
                 'sugi-fetch: submit addr=0x2000 units=1 bytes=8\n'
                 'sugi-fetch: blocked reason=other\n')
        first = first_submission(trace)
        self.assertEqual((first['units'], first['size'], len(first['commands'])), (1, 8, 1))
        self.assertIsNone(first['stop'])

    def test_native_completed_probe_keeps_gpu_block_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            c = self.console_fixture(root)
            c.mode, c.output = 'native', root
            c.process = Mock()
            c.process.poll.return_value = 0
            (root / 'result.json').write_text(json.dumps({
                'state': 'probe_finished', 'nand_base_unchanged': True}))
            (root / 'serial.log').write_text('CV_LAB_DONE\n 76: 0 GIC dmpgles2\n')
            (root / 'mmio.log').write_text('sugi-fetch: submit addr=0x100 units=4 bytes=32\n'
                'sugi-fetch: blocked reason=execution-unimplemented decoded=4 dma-writes=0 irq=0\n')
            status = c.status()
            self.assertEqual(status['state'], 'gpu_blocked')
            self.assertTrue(status['nand_base_unchanged'])
            self.assertFalse(status['android'])
            self.assertFalse(status['apk'])

    def test_upstream_marker_is_data_and_keeps_guest_result_separate(self):
        submission = {'units': 1, 'commands': [
            {'index': 0, 'register': '0x0010', 'value': '0x12345678'}]}
        raw = struct.pack('<II', 0x0010f000, 0x12345678)
        self.assertEqual(compare_batch(raw[:-1], submission)['state'], 'incomplete')
        parsed = compare_batch(raw, submission)
        self.assertEqual(parsed['state'], 'agrees')
        self.assertTrue(parsed['marker_seen'])
        self.assertFalse({'irq', 'android', 'completed'} & parsed.keys())
        # Equal decoded registers alone would miss a changed header or row order.
        self.assertEqual(compare_batch(raw[:4] + bytes(4), submission)['state'], 'differs')

    def test_native_launch_uses_disposable_medium_and_strict_ecc(self):
        files = {k: Path(k) for k in ('qemu', 'kernel', 'initrd', 'nand', 'kemco', 'rootfs', 'bootparams')}
        args = command(files, Path('session'))
        self.assertIn('snapshot=on', args[args.index('-drive') + 1])
        self.assertIn('bionz_nand.strict-ecc=on', args)
        self.assertEqual(args[args.index('-nic') + 1], 'none')

    def console_fixture(self, root):
        (root / 'config').mkdir()
        (root / 'config/virtual-camera.lock.json').write_text(json.dumps({
            'profile': {}, 'inputs': {'input.bin': '0' * 64}}))
        (root / '.local').mkdir()
        (root / '.local/CAMERA_WRITE_HOLD').touch()
        return Console(root)

    def test_input_drift_never_launches_a_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            c = self.console_fixture(root)
            (root / 'input.bin').write_bytes(b'changed')
            with patch('virtual_camera.subprocess.Popen') as launch:
                with self.assertRaises(ValueError):
                    c.start()
                launch.assert_not_called()

    def test_manual_stop_preserves_an_existing_firmware_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            c = self.console_fixture(root)
            c.process = Mock()
            c.process.poll.return_value = -2
            c.user_stopped = True
            self.assertEqual(c.status()['state'], 'stopped_by_user')
            c.output = root
            (root / 'serial.log').write_text('Entering exception monitor.\n')
            self.assertEqual(c.status()['state'], 'stopped_at_error')

    def test_clean_host_exit_without_guest_completion_is_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            c = self.console_fixture(Path(directory))
            c.process = Mock()
            c.process.poll.return_value = 0
            self.assertEqual(c.status()['state'], 'probe_incomplete')


if __name__ == '__main__':
    unittest.main()
