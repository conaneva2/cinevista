"""Check cross-core data translations on the four-core community board (no Sony inputs)."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time

from community_warm_resume import ROOT, connect, digest
from warm_checkpoint import Monitor

ROUNDS, CORES = 17, 4
VALUES = (0xa11ce001, 0xb011e002)
DONE = 0x4356444e
RESULTS = 0x105000
SOURCE = ROOT / 'emulator/community-qemu/fixtures/broadcast.S'


def assemble(work):
    obj = work / 'fixture.o'
    compiler = shutil.which('clang')
    if not compiler:
        raise RuntimeError('需要支持 ARM 汇编的 clang。')
    subprocess.run([compiler, '--target=armv7-none-eabi', '-c', str(SOURCE), '-o', str(obj)], check=True)
    image = obj.read_bytes()
    if image[:6] != b'\x7fELF\x01\x01':
        raise ValueError('需要 ELF32 小端目标文件。')
    offset = struct.unpack_from('<I', image, 32)[0]
    stride, count, names_index = struct.unpack_from('<3H', image, 46)
    sections = [struct.unpack_from('<10I', image, offset + i * stride) for i in range(count)]
    strings = sections[names_index]
    names = image[strings[4]:strings[4] + strings[5]]
    if any(s[1] in (4, 9) and s[5] for s in sections):
        raise ValueError('汇编结果含未解析的重定位。')
    text, = (s for s in sections if names[s[0]:].split(b'\0', 1)[0] == b'.text')
    (work / 'fixture').write_bytes(image[text[4]:text[4] + text[5]])


def init_tables(work):
    # Identity-map the fixture and tables. VA 0x60000000 initially names the first data page.
    block = bytearray(0x12000)
    for section in (0x800, 0x801):
        struct.pack_into('<I', block, section * 4, (section << 20) | 0x1140e)
    for offset, value in [(0x600 * 4, 0x80104001), (0x4000, 0x80110432),
                          (0x10000, VALUES[0]), (0x11000, VALUES[1])]:
        struct.pack_into('<I', block, offset, value)
    (work / 'data').write_bytes(block)


def run(engine, mode, strict):
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='cv-broadcast-') as name, ExitStack() as stack:
        work = Path(name)
        assemble(work)
        init_tables(work)
        mem = stack.enter_context((work / 'ddr').open('w+b', buffering=0))
        mem.truncate(1 << 30)
        machine = 'sony-a6000,wifi=off,memory-backend=a6k.ddr'
        if strict:
            machine += ',nand-hle=off'
        args = [str(engine), '-machine', machine, '-object',
                'memory-backend-file,id=a6k.ddr,size=1G,mem-path=' + str(work / 'ddr') + ',share=on',
                '-smp', str(CORES), '-accel', 'tcg,thread=' + mode, '-kernel', str(work / 'fixture'),
                '-nodefaults', '-display', 'none', '-serial', 'none', '-nic', 'none', '-monitor', 'none',
                '-no-reboot', '-device', 'loader,file=' + str(work / 'data') + ',addr=0x80100000,force-raw=on',
                '-qmp', 'unix:' + str(work / 'qmp') + ',server=on,wait=off', '-S']
        for cpu in range(CORES):
            args.extend(['-device', 'loader,addr=0x80038000,cpu-num=' + str(cpu)])
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 5
            while not (work / 'qmp').exists():
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError('四核模型未启动。')
                time.sleep(.02)
            qmp = Monitor(stack.enter_context(connect(work / 'qmp', stack).makefile('rwb')))
            qmp.call('cont')
            deadline = time.monotonic() + 20
            while os.pread(mem.fileno(), 4, RESULTS + 4) != struct.pack('<I', DONE):
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError('客体未完成全部换页。')
                time.sleep(.01)
            qmp.call('stop')
            rows = os.pread(mem.fileno(), ROUNDS * CORES * 4, RESULTS + 16)
            matches = sum(value == VALUES[generation % 2]
                          for generation, row in enumerate(struct.iter_unpack('<4I', rows))
                          for value in row)
            if matches != ROUNDS * CORES:
                raise ValueError(f'仅 {matches}/{ROUNDS * CORES} 个读数相符。')
            return {'mode': mode, 'cores': CORES, 'remaps': ROUNDS - 1, 'matching_reads': matches}
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', choices=['timer_build', 'broadcast_build', 'smp_build'], default='smp_build')
    args = parser.parse_args()
    build = json.loads((ROOT / 'config/community-warm.lock.json').read_text())[args.build]
    engine = ROOT / build['path']
    if digest(engine) != build['sha256']:
        raise SystemExit('QEMU 构建指纹不符。')
    print(json.dumps([run(engine, mode, args.build == 'smp_build') for mode in ('single', 'multi')], indent=2))
