"""Read the saved Linux counters for the GPU line from the exact factory snapshot."""
import argparse
import json
from pathlib import Path
import struct
import sys

from check_a6000_wbi import WBI_SHA
from check_window_snapshot import SnapshotMemory, virtual_read
from native_window import digest

KERNEL_SHA = '7bd6240cc295c81f042e66f1d471916d4039cfed3e0435c706afbd88a0780c81'
DRIVER_SHA = 'bfd931f314a3fabfb83ee9e5e7bb2bc1b3324f26d8b3557acd4a23e22aa87ace'


def counters(wbi, fwtool, kernel, driver):
    for path, expected in [(wbi, WBI_SHA), (kernel, KERNEL_SHA), (driver, DRIVER_SHA)]:
        if digest(path) != expected:
            raise ValueError('文件与已核验的 4.01 原件不符。')
    sys.path.insert(0, str(fwtool.resolve()))
    from fwtool.sony.wbi import readWbi
    original = kernel.read_bytes()
    with wbi.open('rb') as src:
        mem = SnapshotMemory(readWbi(src))

        def word(address):
            return struct.unpack('<I', mem.read(address, 4))[0]

        def lowmem(va):
            if not 0x40000000 <= va < 0x50000000:
                raise ValueError('内核指针超出已验证的直接映射范围。')
            return va + 0x40000000

        # Match the saved code for irq_to_desc and kstat_irqs_cpu, including
        # their literal pools, to the unmodified executable in the updater.
        for va, size in [(0x400a1248, 40), (0x400a1598, 60)]:
            offset = va - 0x40038000
            if mem.read(lowmem(va), size) != original[offset:offset + size]:
                raise ValueError('快照中的中断记账代码不符。')
        irq = 76
        desc = lowmem(word(0x800a126c)) + irq * 160
        if word(desc) != irq or word(desc + 0x2c) != 0x400a3e6c:
            raise ValueError('中断描述符或流处理函数不符。')
        action = lowmem(word(desc + 0x30))
        if word(action + 0x10) != irq or word(action) != 0x400a1a48:
            raise ValueError('irqaction 与原处理程序不符。')
        # The stock resume frame holds TTBR1 as its fifth saved word.
        frame = word(0x80052dfc)
        pgd = word(frame + 16) & ~0x3fff
        name = virtual_read(mem, pgd, word(action + 0x24), 9)
        handler = virtual_read(mem, pgd, word(action + 0x14), 24)
        if name != b'dmpgles2\x00' or handler != driver.read_bytes()[1676:1700]:
            raise ValueError('中断处理函数的名称或原模块入口不符。')
        device = lowmem(word(action + 8))
        if word(device + 0xf8) != 0xf1000000:
            raise ValueError('设备寄存器窗口不符。')
        base = word(desc + 0x28)
        offsets = lowmem(word(0x800a15d0))
        counts = [word(lowmem(base + word(offsets + i * 4))) for i in range(4)]
        return {'source': 'factory_wbi', 'irq': irq, 'action': 'dmpgles2',
                'per_cpu_counts': counts, 'driver_pending_high_bits': word(device + 0xa8),
                'per_submission_events_available': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='读取原厂快照中 GPU 中断的累计计数')
    for arg in ('wbi', 'fwtool-root', 'kernel', 'driver'):
        parser.add_argument('--' + arg, required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(counters(args.wbi, args.fwtool_root, args.kernel, args.driver), indent=2))
