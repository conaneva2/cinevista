"""Observe the stock 4.01 kernel resuming on the pinned community Cortex-A5 board."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time

from check_a6000_wbi import WBI_SHA
from native_window import digest
from probe_warm_resume import loader_rom, PM_STACK
from warm_resume import DDR_START, DDR_END

ROOT = Path(__file__).resolve().parents[1]
VECTOR, AFTER_MMU, CALLER, SYSCORE = 0x80052d1c, 0x40052e00, 0x40052b6c, 0x401c72bc
STAGES = {VECTOR: 'cxd90014_cpu_resume_ssboot', AFTER_MMU: 'resume_after_mmu',
          CALLER: 'cxd90014_pm_enter+20', SYSCORE: 'syscore_resume'}
EXCEPTIONS = {0xffff000c: 'prefetch_abort', 0xffff0010: 'data_abort'}


def word(memory, physical):
    if not DDR_START <= physical <= DDR_END - 4:
        raise ValueError('保存的地址超出 DDR。')
    return struct.unpack('<I', os.pread(memory.fileno(), 4, physical - DDR_START))[0]


def restore(memory, sections, header):
    count = total = 0
    ranges = []
    # fwtool sections can be streaming views. Consume each exactly once.
    for part in sections:
        address, size = part.physicalAddr, part.size
        if address < DDR_START or size <= 0 or address + size > DDR_END:
            raise ValueError('快照地址超出 DDR。')
        data = part.contents.read()
        offset = address - DDR_START
        if len(data) != size or os.pwrite(memory.fileno(), data, offset) != size:
            raise ValueError('写入临时 DDR 的区段长度不符。')
        if os.pread(memory.fileno(), size, offset) != data:
            raise ValueError('临时 DDR 与原厂快照不符。')
        count += 1
        total += size
        ranges.append((address, address + size))
    ranges.sort()
    if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
        raise ValueError('快照区段重叠。')
    if (count, total) != (header.numSections, header.oDataSize) or header.resumeVector != VECTOR:
        raise ValueError('快照头和恢复区段不符。')
    return {'sections': count, 'saved_bytes': total, 'entry': hex(VECTOR)}


def ring(memory):
    size = word(memory, 0x803ed8c0)
    base = word(memory, 0x803ed8c4)
    if size != 8192 or base != 0x4041ff9d:
        raise ValueError('4.01 内核日志缓冲区不符。')
    return word(memory, 0x8041fad0), os.pread(memory.fileno(), size, base - 0x40000000)


def fresh_log(before, after):
    start, end = before[0], after[0]
    data = after[1]
    count = (end - start) & 0xffffffff
    if len(before[1]) != len(data) or count > len(data):
        raise ValueError('两次采样超出日志缓冲区。')
    return bytes(data[(start + i) % len(data)] for i in range(count))


class DebugReader:
    """Local QEMU RSP. Only reads registers and sets execution breakpoints."""
    def __init__(self, connection):
        self.stream = connection.makefile('rwb', buffering=0)

    def command(self, text):
        msg = text.encode('ascii')
        self.stream.write(b'$' + msg + b'#' + ('%02x' % (sum(msg) & 255)).encode())
        while True:
            byte = self.stream.read(1)
            if byte == b'$':
                break
            if byte != b'+':
                raise EOFError('QEMU 调试连接提前结束。')
        packet = bytearray()
        while len(packet) < 65536:
            byte = self.stream.read(1)
            if not byte:
                raise EOFError('QEMU 调试数据不完整。')
            if byte == b'#':
                break
            packet.extend(byte)
        checksum = self.stream.read(1) + self.stream.read(1)
        if len(packet) == 65536 or len(checksum) != 2 or int(checksum, 16) != sum(packet) & 255:
            raise ValueError('QEMU 调试校验失败。')
        self.stream.write(b'+')
        return packet.decode('ascii')

    def register(self, index):
        value = bytes.fromhex(self.command('p%x' % index))
        if len(value) != 4:
            raise ValueError('ARM 寄存器读数不完整。')
        return int.from_bytes(value, 'little')

    def breakpoint(self, addr, enable):
        if self.command(('%s1,%x,4' % ('Z' if enable else 'z', addr))) != 'OK':
            raise ValueError('QEMU 无法设置观测点。')


def returned_on_saved_stack(stops, saved_sp, saved_pc):
    return ([item['pc'] for item in stops] == [hex(pc) for pc in STAGES]
            and saved_pc == CALLER and stops[1]['sp'] == hex(saved_sp)
            and stops[2]['sp'] == hex(saved_sp + 40))


def connect(path, stack):
    sock = stack.enter_context(socket.socket(socket.AF_UNIX))
    sock.settimeout(5)
    sock.connect(str(path))
    return sock


def observe(process, work, memory, wbi, read_wbi, header, report, entry_bytes):
    with ExitStack() as cleanup:
        rsp = DebugReader(connect(work / 'cpu', cleanup))
        cleanup.callback(rsp.stream.close)
        qmp = connect(work / 'events', cleanup)
        monitor = cleanup.enter_context(qmp.makefile('rwb'))
        if 'QMP' not in json.loads(monitor.readline()):
            raise ValueError('无法读取 QMP 事件。')
        monitor.write(b'{"execute":"qmp_capabilities"}\n')
        monitor.flush()
        if 'return' not in json.loads(monitor.readline()):
            raise ValueError('无法订阅 QMP 事件。')
        rsp.command('?')
        rsp.command('qXfer:features:read:target.xml:0,fff')
        if rsp.register(15) != PM_STACK or rsp.command('mc0020000,10') != loader_rom(VECTOR).hex():
            raise ValueError('复位入口与本机加载器不符。')
        report['image'] = restore(memory, read_wbi(wbi), header)
        frame = word(memory, 0x80052dfc)
        saved_sp = word(memory, frame + 52)
        saved_pc = word(memory, saved_sp + 0x40000000 + 36)
        descriptor_addr = (word(memory, frame + 16) & ~0x3fff) + (VECTOR >> 20) * 4
        descriptor = word(memory, descriptor_addr)
        if descriptor != 0x80011452 or rsp.command('m80052d1c,8') != entry_bytes.hex():
            raise ValueError('4.01 恢复入口或描述符不符。')
        before = ring(memory)
        for addr in (*STAGES, *EXCEPTIONS):
            rsp.breakpoint(addr, True)
        stops = report['stops']
        for expected in STAGES:
            sig = rsp.command('c')
            pc, sp = rsp.register(15), rsp.register(13)
            stops.append({'pc': hex(pc), 'sp': hex(sp), 'name': STAGES.get(pc, EXCEPTIONS.get(pc, 'unknown'))})
            if pc != expected or not sig.startswith('T05'):
                report.update(state='unexpected_stop')
                return
            rsp.breakpoint(pc, False)
        if not returned_on_saved_stack(stops, saved_sp, saved_pc) or word(memory, descriptor_addr) != descriptor:
            raise ValueError('返回链、栈或页表项核对失败。')
        report.update(state='kernel_resumed', saved_sp=hex(saved_sp), saved_caller=hex(saved_pc),
                      descriptor=hex(descriptor), stop_reason='observation_limit')
        try:
            sig = rsp.command('c')
        except (EOFError, ConnectionResetError, BrokenPipeError):
            process.wait(timeout=3)
            for line in monitor:
                event = json.loads(line)
                if event.get('event') == 'SHUTDOWN':
                    report['stop_reason'] = event.get('data', {}).get('reason', 'unknown')
                    break
        except socket.timeout:
            # Stop QEMU before inspecting shared RAM again.
            process.terminate()
            process.wait(timeout=3)
        else:
            pc = rsp.register(15)
            report['stop_reason'] = EXCEPTIONS.get(pc, 'debug_stop')
            report['last_stop'] = {'pc': hex(pc), 'signal': sig}
        after = ring(memory)
        report['new_log_bytes'] = (after[0] - before[0]) & 0xffffffff
        report['new_warmboot'] = any(line.endswith(b'] WARMBOOT') for line in fresh_log(before, after).splitlines())
        report['descriptor_after'] = hex(word(memory, descriptor_addr))


def board_args(qemu, kern, work):
    return [str(qemu), '-machine', 'sony-a6000,wifi=off,memory-backend=a6k.ddr', '-object',
            'memory-backend-file,id=a6k.ddr,size=1G,mem-path=' + str(work / 'ddr') + ',share=on',
            '-smp', '4', '-kernel', str(kern), '-nodefaults', '-display', 'none', '-nic', 'none',
            '-monitor', 'none', '-serial', 'none', '-no-reboot', '-S', '-d', 'guest_errors',
            '-device', 'loader,file=' + str(work / 'entry') + ',addr=0xc0020000,force-raw=on,cpu-num=0',
            '-gdb', 'unix:' + str(work / 'cpu') + ',server=on,wait=off',
            '-qmp', 'unix:' + str(work / 'events') + ',server=on,wait=off']


def probe(root=ROOT):
    lock = json.loads((root / 'config/community-warm.lock.json').read_text())
    kernel = json.loads((root / 'config/native-window.lock.json').read_text())['kernel']
    base = root / '.local/recovery-research'
    wbi = base / 'unpacked-4.01/firmware.tar_unpacked/0700_part_image/dev/nflasha5'
    timer_build = lock.get('timer_build')
    engine = timer_build if timer_build and (root / timer_build['path']).is_file() else lock
    qemu, kern = root / engine['path'], root / kernel['path']
    for path, expected in [(qemu, engine['sha256']), (kern, kernel['sha256']), (wbi, WBI_SHA)]:
        if digest(path) != expected:
            raise ValueError('输入哈希与已验证的构建不匹配：' + path.name)
    sys.path.insert(0, str(base / 'source/fwtool.py-master'))
    from fwtool.sony.wbi import readWbi, WbiHeader
    report = {'engine': lock['upstream'], 'commit': lock['upstream_commit'], 'state': 'incomplete',
              'configured_cpus': 4, 'stops': [], 'qemu_sha256': engine['sha256'],
              'timer_profile': 'sony_401' if engine is timer_build else 'community'}
    with tempfile.TemporaryDirectory(prefix='cv-wbi-', dir='/tmp') as name, wbi.open('rb') as source:
        work = Path(name)
        header = WbiHeader.unpack(source)
        with kern.open('rb') as executable:
            executable.seek(VECTOR - 0x80038000)
            entry_bytes = executable.read(8)
        (work / 'entry').write_bytes(loader_rom(header.resumeVector))
        with (work / 'ddr').open('x+b', buffering=0) as memory, (work / 'board.log').open('w+b') as log:
            memory.truncate(DDR_END - DDR_START)
            args = board_args(qemu, kern, work)
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
            try:
                limit = time.monotonic() + 8
                while not (work / 'cpu').exists() or not (work / 'events').exists():
                    if proc.poll() is not None or time.monotonic() >= limit:
                        raise ValueError('社区 QEMU 板级初始化失败。')
                    time.sleep(0.02)
                observe(proc, work, memory, source, readWbi, header, report, entry_bytes)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            log.seek(0)
            if (report.get('stop_reason') == 'guest-reset' and
                    any(b'cxd4115-wdt: watchdog expired, resetting system' in line for line in log)):
                report['stop_reason'] = 'guest_watchdog_reset'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='在社区四核模型上观测 4.01 原内核暖启动')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.report:
        args.report.mkdir(exist_ok=False)
    try:
        result = probe()
    except (OSError, EOFError, ValueError, ImportError, subprocess.TimeoutExpired) as error:
        result = {'state': 'host_error', 'error': str(error)}
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        pending = args.report / 'result.pending'
        pending.write_text(body + '\n')
        pending.replace(args.report / 'result.json')
    print(body)
    raise SystemExit(0 if result['state'] == 'kernel_resumed' else 1)
