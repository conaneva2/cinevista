"""Read the saved NAND driver's two IRQ accumulators in the stock 4.01 WBI."""
import argparse
import json
from pathlib import Path
import struct
import sys

from check_a6000_wbi import WBI_SHA
from check_window_snapshot import SnapshotMemory, virtual_read
from native_window import digest

ROOT = Path(__file__).resolve().parents[1]
MODULE_BASE, TEXT_OFFSET = 0x3f011000, 52
# Each hardware status word is ORed into a separate word in the same object.
ACCESS_SLICES = ((0x78dc, 24), (0x790c, 8), (0x795c, 28), (0x8a3c, 16))
OBJECT_LITERALS = (0x7a1c, 0x8c24, 0x8d90)


def accumulator_object(read_virtual, driver):
    for offset, length in ACCESS_SLICES:
        expected = driver[TEXT_OFFSET + offset:TEXT_OFFSET + offset + length]
        if len(expected) != length or read_virtual(MODULE_BASE + offset, length) != expected:
            raise ValueError('当前内存中的 NAND 中断处理函数与 4.01 模块不符。')
    addresses = [struct.unpack('<I', read_virtual(MODULE_BASE + literal, 4))[0] for literal in OBJECT_LITERALS]
    if addresses != [0x3f01e258] * len(OBJECT_LITERALS):
        raise ValueError('4.01 NAND 累计状态对象的重定位地址不符。')
    return addresses[0]


def driver_irq_state(read_virtual, address):
    bank, dma, wake = struct.unpack('<III', read_virtual(address, 12))
    return {'bank_accumulator': bank, 'dma_accumulator': dma, 'wake_flag': wake}


def inspect(wbi, driver_path, fwtool_root):
    lock = json.loads((ROOT / 'config/community-warm.lock.json').read_text())['storage_reset_build']
    if digest(wbi) != WBI_SHA or digest(driver_path) != lock['lld_sha256']:
        raise ValueError('WBI 或驱动与原版 4.01 输入指纹不符。')
    sys.path.insert(0, str(fwtool_root.resolve()))
    from fwtool.sony.wbi import readWbi
    with wbi.open('rb') as stream:
        memory = SnapshotMemory(readWbi(stream))
        frame, = struct.unpack('<I', memory.read(0x80052dfc, 4))
        ttbr, = struct.unpack('<I', memory.read(frame + 16, 4))

        def read(address, length):
            return virtual_read(memory, ttbr & ~0x3fff, address, length)

        address = accumulator_object(read, driver_path.read_bytes())
        return {'source': 'stock_4.01_wbi', 'driver_irq_state': driver_irq_state(read, address)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='从 4.01 原厂快照和原驱动核对 NAND 软件累计状态')
    parser.add_argument('--wbi', required=True, type=Path)
    parser.add_argument('--driver', required=True, type=Path)
    parser.add_argument('--fwtool-root', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect(args.wbi, args.driver, args.fwtool_root), indent=2))
