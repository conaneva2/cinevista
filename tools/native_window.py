"""Run the original 4.01 kernel and native window stack on the local CXD90014 model."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time
import tempfile

from gpu_observation import read_first_batch, read_frozen_ram
from window_buffers import inspect_live

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / '.local/virtual-camera/sessions'


def digest(path):
    with path.open('rb') as source:
        h = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b''):
            h.update(block)
        return h.hexdigest()


def inputs(root=ROOT):
    if not (root / '.local/CAMERA_WRITE_HOLD').is_file():
        raise ValueError('缺少工作区的相机暂停标记。')
    files = {}
    for label, item in json.loads((root / 'config/native-window.lock.json').read_text()).items():
        path = (root / item['path']).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError('缺少本地输入：' + label)
        if digest(path) != item['sha256']:
            raise ValueError('输入校验失败：' + label)
        files[label] = path
    return files


def command(files, output):
    args = [str(files['qemu']), '-machine', 'cxd90014', '-display', 'none',
            '-monitor', 'none', '-nic', 'none', '-no-reboot', '-icount', 'shift=2',
            '-kernel', str(files['kernel']), '-initrd', str(files['initrd']),
            '-chardev', 'stdio,id=cvserial,mux=on,signal=off', '-serial', 'chardev:cvserial',
            '-global', 'bionz_nand.strict-ecc=on',
            '-drive', 'file='+str(files['nand']).replace(',', ',,')+',if=mtd,format=raw,snapshot=on',
            '-device', 'bionz_sugilite_frontend', '-device', 'bionz_sugilite_ctrl',
            '-device', 'bionz_mb89083,id=power,bus=/sio3',
            '-connect-gpio', 'odev=gpio5,onum=14,idev=power,iname=ssi-gpio-cs',
            '-d', 'guest_errors,unimp', '-D', str(output/'mmio.log')]
    for name, address in [('kemco','0x80033000'),('bootparams','0xc0000600'),('rootfs','0x84400000')]:
        args += ['-device', 'loader,file='+str(files[name]).replace(',', ',,')+',addr='+address+',force-raw=on']
    return args


def first_submission(trace):
    first = None
    for line in trace.splitlines():
        if line.startswith('sugi-fetch: submit '):
            if first is not None:
                break
            match = re.fullmatch(r'sugi-fetch: submit addr=(0x[0-9a-f]+) units=(\d+) bytes=(\d+)',line)
            if not match:
                return None
            first = dict(address=match[1], units=int(match[2]), size=int(match[3]), commands=[], stop=None)
        elif first is not None:
            pair = re.fullmatch(r'sugi-fetch: unit=(\d+) id=(0x[0-9a-f]+) value=(0x[0-9a-f]+)',line)
            if pair:
                first['commands'].append(dict(index=int(pair[1]), register=pair[2], value=pair[3]))
            if line.startswith('sugi-fetch: blocked reason='):
                first['stop'] = line.removeprefix('sugi-fetch: blocked reason=')
                break
    return first


def boot(output, duration):
    with tempfile.TemporaryDirectory(prefix='cinevista-gpu-', dir='/tmp') as scratch:
        return run_probe(output, duration, Path(scratch) / 'monitor.sock')


def run_probe(output, duration, socket_path):
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    result = dict(state='starting', boot_probe_complete=False)
    try:
        files = inputs()
        args = command(files, output) + ['-qmp', 'unix:' + str(socket_path) + ',server,nowait']
        (output/'command.json').write_text(json.dumps(args,indent=2)+'\n')
        script = files['commands'].read_bytes()
        tail = b''
        sent = False
        with (output/'serial.log').open('wb',buffering=0) as log, (output/'stderr.log').open('wb') as err:
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err) as qemu:
                try:
                    with selectors.DefaultSelector() as events:
                        events.register(qemu.stdout, selectors.EVENT_READ)
                        while time.monotonic()-started < duration:
                            if not events.select(0.25):
                                if qemu.poll() is not None:
                                    break
                                continue
                            data = os.read(qemu.stdout.fileno(),65536)
                            if not data:
                                break
                            log.write(data)
                            tail = (tail[-8192:] + data).replace(b'\r',b'')
                            if not sent and b'/ # ' in tail:
                                qemu.stdin.write(script)
                                qemu.stdin.flush()
                                sent = True
                            if b'Entering exception monitor.' in tail or b'Kernel panic' in tail:
                                result['state']='guest_error'
                                break
                            if sent and b'\nCV_LAB_DONE\n' in tail:
                                result.update(state='probe_finished', boot_probe_complete=True)
                                observed = first_submission((output / 'mmio.log').read_text(errors='replace'))
                                try:
                                    result['community_decoder'] = read_first_batch(socket_path, observed)
                                except (OSError, ValueError) as exc:
                                    result['community_decoder'] = {'state': 'unavailable', 'error': str(exc)}
                                try:
                                    serial = (output / 'serial.log').read_text(errors='replace')
                                    result['window_buffers'] = inspect_live(
                                        serial, lambda address, size: read_frozen_ram(socket_path, address, size))
                                except (OSError, ValueError) as exc:
                                    result['window_buffers'] = {'state': 'unavailable', 'error': str(exc)}


                                break
                        else:
                            result['state']='timed_out'
                finally:
                    if qemu.poll() is None:
                        qemu.terminate()
                        try:
                            qemu.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            qemu.kill()
                            qemu.wait()
                    result['qemu_exit'] = qemu.returncode
        result['nand_base_unchanged'] = digest(files['nand']) == json.loads((ROOT/'config/native-window.lock.json').read_text())['nand']['sha256']
        if not result['nand_base_unchanged']:
            raise ValueError('虚拟介质基线校验失败。')
        if result['state']=='starting':
            result['state']='early_exit'
    except (OSError,ValueError,KeyboardInterrupt) as exc:
        result.update(state='interrupted' if isinstance(exc,KeyboardInterrupt) else 'host_error',error=str(exc))
    finally:
        result['elapsed_seconds']=round(time.monotonic()-started,2)
        trace=output/'mmio.log'
        result['first_submission']=first_submission(trace.read_text(errors='replace')) if trace.exists() else None
        temporary = output / 'result.pending'
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(output / 'result.json')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='启动 A7R II 4.01 原生窗口实验')
    parser.add_argument('--session',required=True)
    args=parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,72}',args.session):
        parser.error('记录编号只能包含字母、数字、下划线或连字符。')
    result=boot(RUNS/args.session,150)
    print(json.dumps(result,ensure_ascii=False))
    sys.exit(0 if result['state']=='probe_finished' else 1)
