"""Run the 4.01 timer control-word checks on the pinned QEMU virtual board."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
import time

from community_warm_resume import ROOT, connect, digest
from warm_checkpoint import Monitor


def timer_path(monitor, parent='/machine'):
    matches = []
    for row in monitor.call('qom-list', path=parent):
        if row['type'].startswith('child<'):
            child = parent + '/' + row['name']
            if row['type'] == 'child<cxd4115-timer>':
                if not monitor.call('qom-get', path=child, property='watchdog'):
                    matches.append(child)
            else:
                matches.extend(timer_path(monitor, child))
    return matches


def check():
    config = json.loads((ROOT / 'config/community-warm.lock.json').read_text())['timer_build']
    kernel = json.loads((ROOT / 'config/native-window.lock.json').read_text())['kernel']
    for item in (config, kernel):
        if digest(ROOT / item['path']) != item['sha256']:
            raise ValueError('定时器实验输入校验失败。')
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='cv-timer-') as tmp, ExitStack() as stack:
        work = Path(tmp)
        args = [str(ROOT / config['path']), '-machine', 'sony-a6000,wifi=off', '-accel', 'qtest',
                '-smp', '4', '-kernel', str(ROOT / kernel['path']), '-nodefaults', '-display', 'none',
                '-nic', 'none', '-serial', 'none', '-monitor', 'none', '-S', '-qtest-log', '/dev/null',
                '-qtest', 'unix:' + str(work / 'fixture') + ',server=on,wait=off',
                '-qmp', 'unix:' + str(work / 'monitor') + ',server=on,wait=off']
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            limit = time.monotonic() + 5
            while not all((work / path).exists() for path in ('fixture', 'monitor')):
                if process.poll() is not None or time.monotonic() >= limit:
                    raise ValueError('QTest 初始化失败。')
                time.sleep(.02)
            qmp = Monitor(stack.enter_context(connect(work / 'monitor', stack).makefile('rwb')))
            fixture = stack.enter_context(connect(work / 'fixture', stack).makefile('rwb'))
            events = []

            def command(message):
                fixture.write((message + '\n').encode())
                fixture.flush()
                while True:
                    line = fixture.readline().decode().strip()
                    if line.startswith('OK'):
                        return line
                    if not line.startswith('IRQ '):
                        raise ValueError('QTest 返回异常。')
                    events.append(line)

            def write(reg, value):
                command(f'writel {0xf2403300 + reg:#x} {value:#x}')

            def read(reg):
                return int(command(f'readl {0xf2403300 + reg:#x}').split()[1], 16)

            paths = timer_path(qmp)
            if len(paths) != 1:
                raise ValueError('找不到唯一的通用定时器。')
            command('irq_intercept_out ' + paths[0] + ' sysbus-irq')
            qmp.call('cont')
            counts = []
            for field in range(8):
                write(0, 0)
                write(4, 0x11)
                write(8, 1000)
                write(0, 0x1030 | field)
                command('clock_step 32000')
                counts.append(read(12))
            if counts != [128 >> k for k in range(8)]:
                raise ValueError('4 MHz 输入时钟的 8 档分频不符。')
            interrupt_cases = []
            for control, expected in ((0x1012, False), (0x1110, True)):
                write(0, 0)
                write(4, 0x11)
                write(8, 10)
                events.clear()
                write(0, control)
                command('clock_step 20000')
                pending = read(4)
                fired = 'IRQ raise 3' in events
                write(4, 1)
                cleared = read(4) == 0
                if pending != 1 or fired != expected or not cleared:
                    raise ValueError('比较匹配、中断使能或清除条件不符。')
                interrupt_cases.append({'control': hex(control), 'irq': fired, 'pending_cleared': cleared})
            return {'ticks_per_32_us': counts, 'matches': interrupt_cases}
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    print(json.dumps(check(), indent=2))
