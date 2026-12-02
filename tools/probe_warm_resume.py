"""Start the stock A7R II 4.01 warm image on the offline CXD90014 board."""
import argparse
import json
import os
from pathlib import Path
import re
import selectors
import struct
import subprocess
import tempfile
import time

from native_window import digest
from warm_resume import convert

ROOT = Path(__file__).resolve().parents[1]
PM_STACK = 0xC0020000  # Sony pm_stack_phys: ESRAM base plus SUSPEND_WORKAREA.


def loader_rom(entry):
    # Two ARM literal loads set the entry ABI. The original kernel later
    # restores its own SP from the warm image. No page-table setup is done here.
    return struct.pack('<4I', 0xE59FD000, 0xE59FF000, PM_STACK, entry)


def first_fault(log):
    head = re.search(r'Taking exception \d+ \[([^\]]+)\]', log)
    if not head:
        return None
    tail = log[head.end():].split('Taking exception ', 1)[0]
    details = re.search(r'with ([ID])FSR (0x[\da-fA-F]+) \1FAR (0x[\da-fA-F]+)\b', tail)
    if not details:
        return None
    return {'kind': head[1], 'status': int(details[2], 16), 'address': int(details[3], 16)}


def probe(wbi, fwtool, qemu, seconds=15):
    locked = json.loads((ROOT / 'config/native-window.lock.json').read_text())
    if digest(qemu) != locked['qemu']['sha256']:
        raise ValueError('QEMU 与已核验的 CXD90014 构建不匹配。')
    with tempfile.TemporaryDirectory(prefix='cinevista-wbi-') as name:
        tmp = Path(name)
        elf = tmp / 'warm.elf'
        rom = tmp / 'entry.rom'
        image = convert(wbi, fwtool, elf)
        entry = int(image['entry'], 16)
        rom.write_bytes(loader_rom(entry))
        command = [str(qemu.resolve()), '-machine', 'cxd90014', '-nic', 'none', '-display', 'none',
                   '-monitor', 'none', '-serial', 'none', '-no-reboot', '-icount', 'shift=2',
                   '-global', 'bionz_nand.strict-ecc=on', '-device', 'bionz_sugilite_ctrl',
                   '-device', 'bionz_sugilite_frontend', '-device', 'bionz_mb89083,id=power,bus=/sio3',
                   '-connect-gpio', 'odev=gpio5,onum=14,idev=power,iname=ssi-gpio-cs',
                   '-device', 'loader,file=' + str(elf).replace(',', ',,'), '-bios', str(rom), '-d', 'int']
        report = {'image': image, 'entry_stack': hex(PM_STACK), 'state': 'timeout', 'fault': None}
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stderr, selectors.EVENT_READ)
                    deadline = time.monotonic() + seconds
                    captured = bytearray()
                    while time.monotonic() < deadline and len(captured) < 131072:
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        block = os.read(process.stderr.fileno(), 4096)
                        if not block:
                            report['state'] = 'qemu_exit'
                            report['exit_code'] = process.wait()
                            if process.returncode:
                                report['error'] = captured[-512:].decode(errors='replace')
                            break
                        captured.extend(block)
                        # Parse complete lines; a truncated hexadecimal address is ambiguous.
                        log = captured[:captured.rfind(b'\n') + 1].decode(errors='replace')
                        fault = first_fault(log)
                        if fault is not None:
                            report.update(state='guest_fault', fault=fault)
                            break
                    if report['state'] == 'timeout' and len(captured) >= 131072:
                        report['state'] = 'trace_limit'
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='从 4.01 原厂休眠镜像启动并采样首个 ARM 异常')
    parser.add_argument('--wbi', type=Path, required=True)
    parser.add_argument('--fwtool-root', type=Path, required=True)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--report', type=Path, help='将报告保存在新目录中')
    args = parser.parse_args()
    if args.report:
        args.report.mkdir(exist_ok=False)
    try:
        result = probe(args.wbi, args.fwtool_root, args.qemu)
    except (OSError, ValueError, ImportError) as exc:
        result = {'state': 'host_error', 'error': str(exc)}
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        pending = args.report / 'result.pending'
        pending.write_text(body + '\n')
        pending.replace(args.report / 'result.json')
    print(body)
    raise SystemExit(2 if result['state'] == 'guest_fault' else 1)
