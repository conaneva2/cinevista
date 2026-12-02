"""Check the bank-zero reset IRQ on the community board using only synthetic inputs."""
from contextlib import ExitStack
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import time

from community_warm_resume import Monitor, ROOT, bank_args, connect, digest

STATUS, ENABLE, GLOBAL, COMPLETE = 0x410, 0x420, 0xf0, 0x2000


def exercise(engine, present):
    with tempfile.TemporaryDirectory(prefix='cv-reset-', dir='/tmp') as tmp, ExitStack() as stack:
        work = Path(tmp)
        kernel, bank = work / 'idle.arm', work / 'bank.raw'
        kernel.write_bytes(struct.pack('<I', 0xeafffffe))
        bank.write_bytes(b'\xff' * 4096)
        before = digest(bank)
        args = [str(engine), '-machine', 'sony-a6000,wifi=off,nand-hle=off', '-accel', 'qtest',
                '-smp', '4', '-kernel', str(kernel), '-nodefaults', '-display', 'none',
                '-nic', 'none', '-monitor', 'none', '-serial', 'none', '-S', '-qtest-log', '/dev/null',
                '-qtest', 'unix:' + str(work / 'fixture') + ',server=on,wait=off',
                '-qmp', 'unix:' + str(work / 'monitor') + ',server=on,wait=off']
        if present:
            args.extend(bank_args(bank))
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as process:
            try:
                limit = time.monotonic() + 5
                while not all((work / p).exists() for p in ('fixture', 'monitor')):
                    if process.poll() is not None or time.monotonic() >= limit:
                        raise RuntimeError('QTest 未能打开设备。')
                    time.sleep(.02)
                qmp = Monitor(stack.enter_context(connect(work / 'monitor', stack).makefile('rwb')))
                fixture = stack.enter_context(connect(work / 'fixture', stack).makefile('rwb'))
                events = []

                def command(message):
                    fixture.write((message + '\n').encode())
                    fixture.flush()
                    while True:
                        reply = fixture.readline().decode().strip()
                        if reply == 'OK' or reply.startswith('OK '):
                            return reply
                        if not reply.startswith('IRQ '):
                            raise RuntimeError('QTest 读取设备失败。')
                        events.append(reply)

                def write(reg, value):
                    command(f'writel {0x20000 + reg:#x} {value:#x}')

                def check(reg, expected, edges=()):
                    actual = int(command(f'readl {0x20000 + reg:#x}').split()[1], 16)
                    if actual != expected or events != list(edges):
                        raise ValueError(f'{reg:#x}: {actual:#x}, IRQ events {events} (expected {expected:#x}, {edges})')
                    events.clear()

                command('irq_intercept_out /machine/nand-reset sysbus-irq')
                qmp.call('cont')
                check(STATUS, 0)
                write(GLOBAL, 1)
                write(ENABLE, 8)
                write(0, 2)  # No bank 1.
                command('clock_step 1000')
                check(STATUS, 0)
                write(0, 1)
                command('clock_step 1000')
                expected = COMPLETE if present else 0
                check(STATUS, expected)
                write(GLOBAL, 0)
                write(ENABLE, COMPLETE)
                check(STATUS, expected)
                write(GLOBAL, 1)
                check(STATUS, expected, ['IRQ raise 0'] if present else [])
                write(STATUS, 8)
                check(STATUS, expected)
                write(ENABLE, 8)
                check(STATUS, expected, ['IRQ lower 0'] if present else [])
                write(ENABLE, COMPLETE)
                check(STATUS, expected, ['IRQ raise 0'] if present else [])
                write(STATUS, COMPLETE)
                check(STATUS, 0, ['IRQ lower 0'] if present else [])
                write(0, 1)
                command('clock_step 1000')
                check(STATUS, expected, ['IRQ raise 0'] if present else [])
                qmp.call('system_reset')
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    qmp.call('query-status')
                    if any(ev.get('event') == 'RESET' for ev in qmp.events):
                        break
                else:
                    raise ValueError('未观测到 QEMU 全机复位。')
                check(STATUS, 0, ['IRQ lower 0'] if present else [])
                check(ENABLE, 0)
                check(GLOBAL, 0)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(2)
                    except subprocess.TimeoutExpired:
                        process.kill()
        if digest(bank) != before:
            raise ValueError('QTest 介质发生变化。')
        return {'bank0_present': present, 'latched': expected, 'irq_gate_and_w1c_verified': True}


if __name__ == '__main__':
    build = json.loads((ROOT / 'config/community-warm.lock.json').read_text())['storage_reset_build']
    engine = ROOT / build['path']
    if digest(engine) != build['sha256']:
        raise SystemExit('QEMU 构建指纹不符。')
    print(json.dumps([exercise(engine, present) for present in (True, False)], indent=2))
