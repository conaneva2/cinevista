"""Save one offline 4.01 device-resume checkpoint and verify each replay."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from community_warm_resume import (ROOT, VECTOR, STAGES, DebugReader,
                                   board_args, connect, digest, loader_rom, restore, returned_on_saved_stack,
                                   word, WBI_SHA)

RAM_SIZE = 1 << 30
REGS = {'wdt_ctrl': 0xf2402000, 'wdt_cmp': 0xf2402008, 'wdt_count': 0xf240200c,
        'timer1_ctrl': 0xf2403100, 'timer1_count': 0xf240310c, 'scu_ctrl': 0xf8000000,
        'reset_req': 0xf2915044}
SCHEMA = 1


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


@contextmanager
def machine(engine, kernel, incoming):
    with tempfile.TemporaryDirectory(prefix='cv-checkpoint-', dir='/tmp') as name, ExitStack() as stack:
        work = Path(name)
        (work / 'entry').write_bytes(loader_rom(VECTOR))
        memory = stack.enter_context((work / 'ddr').open('x+b', buffering=0))
        memory.truncate(RAM_SIZE)
        log = stack.enter_context((work / 'board.log').open('w+b'))
        args = board_args(engine, kernel, work)
        if incoming:
            args.extend(['-incoming', 'defer'])
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
        try:
            limit = time.monotonic() + 8
            while not all((work / p).exists() for p in ('events', 'cpu')):
                if process.poll() is not None or time.monotonic() >= limit:
                    raise ValueError('恢复实验的板型初始化失败。')
                time.sleep(.02)
            sock = connect(work / 'events', stack)
            sock.settimeout(15)
            monitor = Monitor(stack.enter_context(sock.makefile('rwb')))
            yield work, memory, monitor, stack, log
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def debugger(work, stack):
    reader = DebugReader(connect(work / 'cpu', stack))
    stack.callback(reader.stream.close)
    reader.command('?')
    reader.command('qXfer:features:read:target.xml:0,fff')
    return reader


def fingerprint(reader, memory, monitor):
    if monitor.call('query-status')['running'] or len(monitor.call('query-cpus-fast')) != 4:
        raise ValueError('本次四核采样要求客体已暂停。')
    cores = []
    for cpu in range(1, 5):
        if reader.command('Hg%x' % cpu) != 'OK':
            raise ValueError('缺少 ARM 核心。')
        registers = bytes.fromhex(reader.command('g'))
        if not registers:
            raise ValueError('缺少寄存器数据。')
        cores.append({'pc': hex(reader.register(15)), 'register_sha256': hashlib.sha256(registers).hexdigest()})
    if reader.command('Hg1') != 'OK':
        raise ValueError('无法选取主核。')
    ram = hashlib.sha256()
    for offset in range(0, RAM_SIZE, 1 << 20):
        data = os.pread(memory.fileno(), 1 << 20, offset)
        if len(data) != 1 << 20:
            raise ValueError('DDR 读取不完整。')
        ram.update(data)
    return {'ram_sha256': ram.hexdigest(), 'cores': cores, 'descriptor': hex(word(memory, 0x80036000)),
            'devices': {name: monitor.physical_word(addr) for name, addr in REGS.items()}}


def compare(saved, observed):
    if saved != observed:
        bad = [key for key in saved if saved.get(key) != observed.get(key)]
        raise ValueError('恢复前后状态不一致：' + '、'.join(bad or ['记录结构']))
    ctrl = observed['devices']['wdt_ctrl']
    compare_at = observed['devices']['wdt_cmp']
    elapsed = observed['devices']['wdt_count']
    if ctrl != 0x80001012 or compare_at != 500500 or not 0 < elapsed < compare_at:
        raise ValueError('恢复点缺少正在倒计时的原厂看门狗。')
    return compare_at - elapsed


def wait_migration(monitor):
    limit = time.monotonic() + 60
    while time.monotonic() < limit:
        outcome = monitor.call('query-migrate')
        state = outcome.get('status')
        if state == 'completed':
            return
        if state in ('failed', 'cancelled'):
            raise ValueError('QEMU 状态传输失败：' + outcome.get('error-desc', state))
        time.sleep(.05)
    raise TimeoutError('等待本机 QEMU 状态传输超时。')


def record(directory, engine, kernel, wbi, inputs, fwtool):
    sys.path.insert(0, str(fwtool))
    from fwtool.sony.wbi import WbiHeader, readWbi
    with machine(engine, kernel, False) as (work, memory, monitor, stack, log), wbi.open('rb') as source:
        reader = debugger(work, stack)
        header = WbiHeader.unpack(source)
        image = restore(memory, readWbi(source), header)
        frame = word(memory, 0x80052dfc)
        saved_sp = word(memory, frame + 52)
        saved_pc = word(memory, saved_sp + 0x40000000 + 36)
        stops = []
        for pc in STAGES:
            reader.breakpoint(pc, True)
        for pc in STAGES:
            if not reader.command('c').startswith('T05') or reader.register(15) != pc:
                raise ValueError('4.01 原内核没有到达预定恢复位置。')
            stops.append({'pc': hex(pc), 'sp': hex(reader.register(13))})
            reader.breakpoint(pc, False)
        if not returned_on_saved_stack(stops, saved_sp, saved_pc):
            raise ValueError('原内核恢复栈不匹配。')
        # Run long enough to take a checkpoint with a partly elapsed watchdog.
        # The saved guest counter below supplies the actual time for replay.
        monitor.call('cont')
        time.sleep(.20)
        monitor.call('stop')
        saved = fingerprint(reader, memory, monitor)
        compare(saved, saved)
        if int(saved['cores'][0]['pc'], 16) not in range(0x40049ee0, 0x40049ef0, 4):
            raise ValueError('暂停位置未落在原内核的逐页清理循环。')
        stream = directory / 'state.qemu'
        monitor.call('migrate', uri='file:' + str(stream))
        wait_migration(monitor)
        meta = {'schema': SCHEMA, 'inputs': inputs, 'image': image, 'stops': stops, 'saved': saved,
                'file_sha256': digest(stream), 'bytes': stream.stat().st_size}
        (directory / 'record.json').write_text(json.dumps(meta, indent=2) + '\n')


def replay(directory, engine, kernel, inputs):
    meta = json.loads((directory / 'record.json').read_text())
    stream = directory / 'state.qemu'
    if (meta.get('schema') != SCHEMA or meta.get('inputs') != inputs or
            stream.stat().st_size != meta['bytes'] or digest(stream) != meta['file_sha256']):
        raise ValueError('恢复点版本、来源或校验和不符。')
    with machine(engine, kernel, True) as (work, memory, monitor, stack, log):
        monitor.call('migrate-incoming', uri='file:' + str(stream))
        wait_migration(monitor)
        until = time.monotonic() + 5
        while monitor.call('query-status')['status'] == 'inmigrate':
            if time.monotonic() >= until:
                raise ValueError('恢复流结束后未进入暂停状态。')
            time.sleep(.02)
        observed = fingerprint(debugger(work, stack), memory, monitor)
        remaining = compare(meta['saved'], observed)
        monitor.events.clear()
        monitor.call('cont')
        while not any(e['event'] == 'SHUTDOWN' for e in monitor.events):
            monitor.events.append(monitor.receive())
        start = next((e['timestamp'] for e in monitor.events if e['event'] == 'RESUME'), None)
        end = next(e for e in monitor.events if e['event'] == 'SHUTDOWN')
        if start is None:
            raise ValueError('恢复执行事件缺失。')
        usecs = ((end['timestamp']['seconds'] - start['seconds']) * 1000000
                 + end['timestamp']['microseconds'] - start['microseconds'])
        log.seek(0)
        watchdog = end.get('data') == {'guest': True, 'reason': 'guest-reset'} and any(
            b'cxd4115-wdt: watchdog expired, resetting system' in line for line in log)
        return {'state': 'checkpoint_replayed' if watchdog else 'other_stop', 'saved_bytes': meta['bytes'],
                'checkpoint_sha256': meta['file_sha256'], 'ddr_verified_bytes': RAM_SIZE,
                'verified_cpus': len(observed['cores']), 'verified_registers': list(REGS),
                'wdt_remaining_us': remaining, 'qmp_elapsed_us': usecs, 'guest_watchdog': watchdog}


def run(action, root=ROOT):
    config = json.loads((root / 'config/community-warm.lock.json').read_text())
    build = config['checkpoint_build']
    kl = json.loads((root / 'config/native-window.lock.json').read_text())['kernel']
    base = root / '.local/recovery-research'
    wbi = base / 'unpacked-4.01/firmware.tar_unpacked/0700_part_image/dev/nflasha5'
    engine, kernel = root / build['path'], root / kl['path']
    inputs = {'qemu': build['sha256'], 'kernel': kl['sha256'], 'wbi': WBI_SHA}
    for name, path in [('qemu', engine), ('kernel', kernel), ('wbi', wbi)]:
        if digest(path) != inputs[name]:
            raise ValueError('实验输入不匹配：' + path.name)
    parent = root / '.local/virtual-camera/checkpoints'
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = parent / ('warm-v%d-' % SCHEMA + inputs['qemu'][:16])
    with (parent / '.record-lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        first_replay = None
        created = not directory.exists()
        if created:
            if action == 'replay':
                raise ValueError('还没有已保存的恢复点。')
            with tempfile.TemporaryDirectory(prefix='.record-', dir=parent) as tmp:
                staging = Path(tmp) / 'checkpoint'
                staging.mkdir(mode=0o700)
                record(staging, engine, kernel, wbi, inputs, base / 'source/fwtool.py-master')
                first_replay = replay(staging, engine, kernel, inputs)
                if first_replay['state'] != 'checkpoint_replayed':
                    raise ValueError('首次重放未观察到原看门狗复位，恢复点未发布。')
                staging.rename(directory)
    if action == 'record':
        return {'state': 'checkpoint_available', 'created': created}
    data = first_replay if first_replay is not None else replay(directory, engine, kernel, inputs)
    data['created'] = created
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='在电脑上保存和重放原内核设备恢复过程')
    parser.add_argument('--action', choices=['record', 'replay', 'record-and-replay'], default='record-and-replay')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.report:
        args.report.mkdir(exist_ok=False)
    try:
        result = run(args.action)
    except (OSError, EOFError, ValueError, ImportError, KeyError, subprocess.TimeoutExpired) as error:
        result = {'state': 'host_error', 'error': str(error)}
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        pending = args.report / 'result.pending'
        pending.write_text(body + '\n')
        pending.replace(args.report / 'result.json')
    print(body)
    raise SystemExit(0 if result['state'] in ('checkpoint_replayed', 'checkpoint_available') else 1)
