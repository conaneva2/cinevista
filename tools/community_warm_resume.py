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
from check_stock_nand_state import MODULE_BASE, TEXT_OFFSET, accumulator_object, driver_irq_state
from native_window import digest
from probe_warm_resume import loader_rom, PM_STACK
from warm_resume import DDR_START, DDR_END

ROOT = Path(__file__).resolve().parents[1]
VECTOR, AFTER_MMU, CALLER, SYSCORE = 0x80052d1c, 0x40052e00, 0x40052b6c, 0x401c72bc
STAGES = {VECTOR: 'cxd90014_cpu_resume_ssboot', AFTER_MMU: 'resume_after_mmu',
          CALLER: 'cxd90014_pm_enter+20', SYSCORE: 'syscore_resume'}
FLUSH_ENTRY, FLUSH_BARRIER, FLUSH_RETURN = 0x40049ecc, 0x40049ef0, 0x400438b4
ENABLE_CPUS, BOOT_SECONDARY, SECONDARY_START = 0x402d7330, 0x402df0d8, 0x402debf0
NAND_CONFIG = 0x14013b
NAND_RESET, NAND_IRQ_WAIT, NAND_POLL, NAND_WAIT_RETURN = 0x3f019d24, 0x3f019a04, 0x3f019b2c, 0x3f019d30
NAND_POINTS = {NAND_RESET: 'command', NAND_IRQ_WAIT: 'irq_wait', NAND_POLL: 'poll', NAND_WAIT_RETURN: 'returned',
               0x3f019a48: 'enter_timeout_wait'}
DPM_NOIRQ = 0x401cb810
RESUME_POINTS = (FLUSH_ENTRY, FLUSH_BARRIER, FLUSH_RETURN, ENABLE_CPUS, BOOT_SECONDARY, SECONDARY_START)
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


class Monitor:
    def __init__(self, stream):
        self.stream = stream
        self.events = []
        if 'QMP' not in self.receive():
            raise ValueError('缺少本机监控握手。')
        self.call('qmp_capabilities')

    def receive(self):
        line = self.stream.readline(65536)
        if not line or len(line) == 65536:
            raise ValueError('本机监控记录不完整。')
        return json.loads(line)

    def call(self, name, **args):
        self.stream.write(json.dumps({'execute': name, 'arguments': args}).encode() + b'\n')
        self.stream.flush()
        while True:
            msg = self.receive()
            if 'event' in msg:
                self.events.append(msg)
            elif 'return' in msg:
                return msg['return']
            else:
                raise ValueError('QEMU ' + name + '：' + str(msg.get('error', {})))

    def physical_word(self, address):
        result = self.call('human-monitor-command', **{'command-line': 'xp /1xw ' + hex(address)})
        return int(result.split(':', 1)[1].strip(), 16)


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

    def memory(self, address, size):
        data = bytes.fromhex(self.command(f'm{address:x},{size:x}'))
        if len(data) != size:
            raise ValueError('客体内存读数不完整。')
        return data

    def breakpoint(self, addr, enable):
        if self.command(('%s1,%x,4' % ('Z' if enable else 'z', addr))) != 'OK':
            raise ValueError('QEMU 无法设置观测点。')


def returned_on_saved_stack(stops, saved_sp, saved_pc):
    return ([item['pc'] for item in stops] == [hex(pc) for pc in STAGES]
            and saved_pc == CALLER and stops[1]['sp'] == hex(saved_sp)
            and stops[2]['sp'] == hex(saved_sp + 40))


def observe_resume_point(rsp, pc, signal, progress):
    # QEMU reports the core that actually took this breakpoint in its stop reply.
    thread = next((part[7:] for part in signal[3:].split(';') if part.startswith('thread:')), '')
    if not signal.startswith('T05') or not thread:
        return
    core = int(thread, 16) - 1
    if rsp.command('Hg' + thread) != 'OK':
        raise ValueError('无法读取命中观测点的处理器。')
    if pc == SECONDARY_START:
        if core == 1 and progress.get('requested_cpu') == 1:
            progress['cpu1_entered_kernel'] = True
        return
    if core != 0:
        return
    if pc == DPM_NOIRQ:
        progress['device_resume_noirq'] = True
    elif pc == FLUSH_ENTRY:
        progress.update(start=rsp.register(0), end=rsp.register(1),
                        caller=rsp.register(14), stack=rsp.register(13))
    elif pc == FLUSH_BARRIER:
        progress['end_cursor'] = rsp.register(0)
    elif pc == FLUSH_RETURN and 'end_cursor' in progress and 'start' in progress:
        start, end = progress['start'], progress['end']
        if (end > start and (start | end) % 4096 == 0 and progress['end_cursor'] == end
                and progress['caller'] == pc and progress['stack'] == rsp.register(13)):
            progress['returned_pages'] = (end - start) // 4096
    elif pc == ENABLE_CPUS and progress.get('returned_pages'):
        progress['enabling_cpus'] = True
    elif pc == BOOT_SECONDARY and progress.get('enabling_cpus'):
        progress['requested_cpu'] = rsp.register(0)


def online_mask(memory):
    if word(memory, 0x802e82bc) != 0x403db2ec:
        raise ValueError('4.01 在线核心掩码地址不符。')
    return word(memory, 0x803db2ec)


def device_progress(lines, before_mask, after_mask):
    up = [cpu for cpu in (1, 2, 3) if any(
        line.endswith(f'] CPU{cpu} is up'.encode()) for line in lines)]
    return {'online_mask_before': before_mask, 'online_mask_after': after_mask,
            'new_cpu_up_messages': up,
            'four_online': before_mask == 1 and after_mask == 15 and up == [1, 2, 3],
            'storage_resume_entered': any(line.endswith(b'] UDIF: resume start: mumindrv') for line in lines),
            'storage_resume_returned': any(line.endswith(b'] UDIF: resume end: mumindrv') for line in lines)}


def connect(path, stack):
    sock = stack.enter_context(socket.socket(socket.AF_UNIX))
    sock.settimeout(5)
    sock.connect(str(path))
    return sock


def sample_nand(rsp, monitor, pc, signal, samples, driver, address):
    if not signal.startswith('T05') or 'thread:01' not in signal[3:].split(';'):
        return
    offset = TEXT_OFFSET + pc - MODULE_BASE
    if rsp.command('Hg01') != 'OK' or rsp.memory(pc, 4) != driver[offset:offset + 4]:
        raise ValueError('存储观测点与 4.01 原驱动不符。')
    samples[NAND_POINTS[pc]] = dict(r3=rsp.register(3), r4=rsp.register(4), status=monitor.physical_word(0x20410),
                                    enable=monitor.physical_word(0x20420), global_enable=monitor.physical_word(0x200f0),
                                    driver_irq_state=driver_irq_state(rsp.memory, address))


def nand_irq_counts(memory):
    # irq_to_desc and kstat_irqs_cpu in the pinned kernel give the descriptor
    # stride, pointer member and per-CPU offsets. Read the original four slots.
    desc = 0x803d03e0 + 160 * 172
    if word(memory, desc) != 172:
        raise ValueError('4.01 的 NAND 中断描述符不符。')
    counter = word(memory, desc + 40)
    offsets = [word(memory, 0x803db4f0 + 4 * cpu) for cpu in range(4)]
    return [word(memory, ((counter + off) & 0xffffffff) + 0x40000000) for off in offsets]


def waiting_for_masked_reset(report):
    samples = report.get('nand_samples', {})
    command, wait = samples.get('command', {}), samples.get('irq_wait', {})
    progress = report.get('broadcast', {})
    return bool(report.get('stop_reason') == 'guest_watchdog_reset'
            and progress.get('four_online') and progress.get('storage_resume_entered')
            and not progress.get('storage_resume_returned') and report.get('nand_base_unchanged') is True
            and command.get('r3') == 1 and command.get('r4') == 0xc2840000 and command.get('status') == 0
            and wait.get('r3') == 1 and wait.get('status') == 0x2000
            and wait.get('enable') == 8 and wait.get('global_enable') == 1
            and report.get('nand_irq172_before') == report.get('nand_irq172_after') == [0, 4, 0, 0]
            and 'returned' not in samples and 'poll' not in samples)


def observe(process, work, memory, wbi, read_wbi, header, report, entry_bytes, driver=None):
    with ExitStack() as cleanup:
        rsp = DebugReader(connect(work / 'cpu', cleanup))
        cleanup.callback(rsp.stream.close)
        qmp = connect(work / 'events', cleanup)
        monitor = Monitor(cleanup.enter_context(qmp.makefile('rwb')))
        rsp.command('?')
        rsp.command('qXfer:features:read:target.xml:0,fff')
        if rsp.register(15) != PM_STACK or rsp.command('mc0020000,10') != loader_rom(VECTOR).hex():
            raise ValueError('复位入口与本机加载器不符。')
        report['image'] = restore(memory, read_wbi(wbi), header)
        strict = report.get('storage_profile') in ('config_word_only', 'direct_reset_bank0')
        if strict:
            if (word(memory, 0x8041f008) != NAND_CONFIG
                    or rsp.command('m202a0,4') != struct.pack('<I', NAND_CONFIG).hex()
                    or rsp.command('m3f40,4') != '00000000'):
                raise ValueError('控制器配置或空邮箱的启动读数不符。')
            before_mask = online_mask(memory)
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
        points = set(RESUME_POINTS) if report.get('broadcast_profile') else set()
        if strict:
            # The stock online mask and three new log lines cover all secondary cores.
            # Avoid halting every core in the middle of that scheduler handshake.
            points = {FLUSH_ENTRY, FLUSH_BARRIER, FLUSH_RETURN, DPM_NOIRQ}
        if report.get('storage_profile') == 'direct_reset_bank0':
            report['nand_irq172_before'] = nand_irq_counts(memory)
            accumulator_addr = accumulator_object(rsp.memory, driver)
            report['nand_driver_at_syscore'] = driver_irq_state(rsp.memory, accumulator_addr)
        for addr in points:
            rsp.breakpoint(addr, True)
        try:
            while True:
                sig = rsp.command('c')
                pc = rsp.register(15)
                if pc not in points:
                    report['stop_reason'] = EXCEPTIONS.get(pc, 'debug_stop')
                    report['last_stop'] = {'pc': hex(pc), 'signal': sig}
                    if strict and pc == 0xffff0010:
                        # ARM data-abort banked LR points eight bytes past the faulting instruction.
                        report['last_stop']['fault_pc'] = hex((rsp.register(14) - 8) & 0xffffffff)
                    break
                if pc in NAND_POINTS:
                    sample_nand(rsp, monitor, pc, sig, report['nand_samples'], driver, accumulator_addr)
                else:
                    observe_resume_point(rsp, pc, sig, report['broadcast'])
                if strict and pc in (FLUSH_ENTRY, FLUSH_RETURN, DPM_NOIRQ):
                    label = {FLUSH_ENTRY: 'flush_entry', FLUSH_RETURN: 'flush_return', DPM_NOIRQ: 'device_resume'}[pc]
                    report['broadcast'].setdefault('wdt_ticks', {})[label] = monitor.physical_word(0xf240200c)
                if pc == DPM_NOIRQ and driver and report['broadcast'].get('device_resume_noirq'):
                    # lld runs in the later device callback. Keep these breakpoints
                    # out of the preceding page flush and secondary-core handshake.
                    for address in NAND_POINTS:
                        rsp.breakpoint(address, True)
                    points.update(NAND_POINTS)
                rsp.breakpoint(pc, False)
                points.remove(pc)
        except (EOFError, ConnectionResetError, BrokenPipeError):
            process.wait(timeout=3)
            for line in monitor.stream:
                event = json.loads(line)
                if event.get('event') == 'SHUTDOWN':
                    report['stop_reason'] = event.get('data', {}).get('reason', 'unknown')
                    break
        except socket.timeout:
            # Stop QEMU before inspecting shared RAM again.
            process.terminate()
            process.wait(timeout=3)
        after = ring(memory)
        report['new_log_bytes'] = (after[0] - before[0]) & 0xffffffff
        new_lines = fresh_log(before, after).splitlines()
        report['new_warmboot'] = any(line.endswith(b'] WARMBOOT') for line in new_lines)
        if report.get('broadcast_profile'):
            report['broadcast']['cpu1_boot_message'] = any(
                line.endswith(b'] CPU1: Booted secondary processor') for line in new_lines)
        if strict:
            report['broadcast'].update(device_progress(new_lines, before_mask, online_mask(memory)))
        if report.get('storage_profile') == 'direct_reset_bank0':
            report['nand_irq172_after'] = nand_irq_counts(memory)
        report['descriptor_after'] = hex(word(memory, descriptor_addr))


def board_args(qemu, kern, work, *, strict=False):
    board = 'sony-a6000,wifi=off,memory-backend=a6k.ddr'
    if strict:
        board += ',nand-hle=off'
    args = [str(qemu), '-machine', board, '-object',
            'memory-backend-file,id=a6k.ddr,size=1G,mem-path=' + str(work / 'ddr') + ',share=on',
            '-smp', '4', '-kernel', str(kern), '-nodefaults', '-display', 'none', '-nic', 'none',
            '-monitor', 'none', '-serial', 'none', '-no-reboot', '-S', '-d', 'guest_errors',
            '-device', 'loader,file=' + str(work / 'entry') + ',addr=0xc0020000,force-raw=on,cpu-num=0',
            '-gdb', 'unix:' + str(work / 'cpu') + ',server=on,wait=off',
            '-qmp', 'unix:' + str(work / 'events') + ',server=on,wait=off']
    if strict:
        args.extend(['-device', f'loader,addr=0x202a0,data={NAND_CONFIG},data-len=4'])
    return args


def bank_args(bank):
    return ['-drive', 'if=none,id=cvbank,format=raw,readonly=on,file=' + str(bank).replace(',', ',,'),
            '-global', 'cxd90014-nand-reset.bank0=cvbank']


def probe(root=ROOT):
    lock = json.loads((root / 'config/community-warm.lock.json').read_text())
    inputs = json.loads((root / 'config/native-window.lock.json').read_text())
    kernel = inputs['kernel']
    base = root / '.local/recovery-research'
    wbi = base / 'unpacked-4.01/firmware.tar_unpacked/0700_part_image/dev/nflasha5'
    timer_build = lock.get('timer_build')
    broadcast_build = lock.get('broadcast_build')
    smp_build = lock.get('smp_build')
    reset_build = lock.get('storage_reset_build')
    engine = next((item for item in (reset_build, smp_build, broadcast_build, timer_build)
                   if item and (root / item['path']).is_file()), lock)
    qemu, kern = root / engine['path'], root / kernel['path']
    for path, expected in [(qemu, engine['sha256']), (kern, kernel['sha256']), (wbi, WBI_SHA)]:
        if digest(path) != expected:
            raise ValueError('输入哈希与已验证的构建不匹配：' + path.name)
    bank = None
    driver = None
    if engine is reset_build:
        module = wbi.parent / 'nflasha7_unpacked_unpacked/kmod/lld.ko'
        if digest(module) != reset_build['lld_sha256']:
            raise ValueError('NAND 观测点依赖匹配的 4.01 lld 模块。')
        driver = module.read_bytes()
        media = inputs['nand']
        bank = root / media['path']
        if digest(bank) != media['sha256']:
            raise ValueError('虚拟 NAND 基盘与已核实的介质不符。')
    sys.path.insert(0, str(base / 'source/fwtool.py-master'))
    from fwtool.sony.wbi import readWbi, WbiHeader
    report = {'engine': lock['upstream'], 'commit': lock['upstream_commit'], 'state': 'incomplete',
              'configured_cpus': 4, 'stops': [], 'qemu_sha256': engine['sha256'],
              'timer_profile': 'community' if engine is lock else 'sony_401'}
    if engine is smp_build:
        report.update(storage_profile='config_word_only', host_rr_interval_ms=1)
    if engine is reset_build:
        report.update(storage_profile='direct_reset_bank0', host_rr_interval_ms=1, nand_samples={})
    if engine in (reset_build, smp_build, broadcast_build):
        report.update(broadcast_profile='populated_tables_rr', broadcast={})
    with tempfile.TemporaryDirectory(prefix='cv-wbi-', dir='/tmp') as name, wbi.open('rb') as source:
        work = Path(name)
        header = WbiHeader.unpack(source)
        with kern.open('rb') as executable:
            executable.seek(VECTOR - 0x80038000)
            entry_bytes = executable.read(8)
        (work / 'entry').write_bytes(loader_rom(header.resumeVector))
        with (work / 'ddr').open('x+b', buffering=0) as memory, (work / 'board.log').open('w+b') as log:
            memory.truncate(DDR_END - DDR_START)
            args = board_args(qemu, kern, work, strict=engine in (reset_build, smp_build))
            if bank is not None:
                args.extend(bank_args(bank))
            if engine in (reset_build, smp_build, broadcast_build):
                args.extend(['-accel', 'tcg,thread=single'])
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
            try:
                limit = time.monotonic() + 8
                while not (work / 'cpu').exists() or not (work / 'events').exists():
                    if proc.poll() is not None or time.monotonic() >= limit:
                        raise ValueError('社区 QEMU 板级初始化失败。')
                    time.sleep(0.02)
                observe(proc, work, memory, source, readWbi, header, report, entry_bytes, driver)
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
    if bank is not None:
        report['nand_base_unchanged'] = digest(bank) == media['sha256']
        if not report['nand_base_unchanged']:
            raise ValueError('启动前后虚拟 NAND 基盘校验不符。')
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
