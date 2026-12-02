#!/usr/bin/env python3
"""Loopback-only console for bounded, fixed offline QEMU experiments.

No USB backend, arbitrary shell, APK execution or firmware framebuffer is
implemented. The camera-shaped controls currently operate the host console.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

from native_window import first_submission
from community_warm_resume import waiting_for_masked_reset

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'tools/virtual_camera_ui'


def safe_asset(path):
    return {'/': 'index.html', '/style.css': 'style.css', '/app.js': 'app.js'}.get(path)


def boot_status(serial, running):
    lines = set(serial.replace('\r', '').splitlines())
    error = any(x in serial for x in ('Entering exception monitor.', 'Kernel panic', 'Out of memory:'))
    interrupts = re.findall(r'^\s*76:[ \t]+(\d+)[ \t]+GIC[ \t]+dmpgles2[ \t]*$', serial.replace('\r', ''), re.M)
    completed = 'CV_LAB_DONE' in lines
    return {
        'state': 'stopped_at_error' if error else 'running' if running else 'probe_finished' if completed else 'off',
        'linux': 'CV_STORAGE_LAB_READY' in lines,
        'ulogio': 'ULOGIO_INSMOD_STATUS=0' in lines,
        'dmm': 'DMM_INSMOD_STATUS=0' in lines,
        'gles': 'GRM_GLES_INSMOD_STATUS=0' in lines,
        'gpu_interrupts': int(interrupts[-1]) if interrupts else None,
        'ma': 'GRM_MA_INSMOD_STATUS=0' in lines,
        # These require explicit independent acceptance evidence. Neither driver
        # success nor a short quiet log constitutes Android or APK success.
        'android': False, 'apk': False, 'firmware_buttons': False,
        'error': error, 'completed': completed,
    }


class Console:
    def __init__(self, root=ROOT):
        self.root = root
        self.config = json.loads((root / 'config/virtual-camera.lock.json').read_text())
        self.mode = 'baseline'
        self.process = None
        self.output = None
        self.log = None
        self.user_stopped = False
        self.lock = threading.Lock()
        self.token = secrets.token_urlsafe(24)

    def running(self):
        return self.process is not None and self.process.poll() is None

    def has_community_engine(self):
        lock = json.loads((self.root / 'config/community-warm.lock.json').read_text())
        profiles = [lock] + [lock[key] for key in ('timer_build', 'broadcast_build', 'smp_build',
                                                   'storage_reset_build') if key in lock]
        return any((self.root / item['path']).is_file() for item in profiles)

    def start(self, mode='baseline'):
        with self.lock:
            if self.running():
                raise ValueError('模拟器已经在运行。')
            if not (self.root / '.local/CAMERA_WRITE_HOLD').exists():
                raise ValueError('缺少相机操作暂停标记，已停止。')
            name = 'console-' + time.strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(3)
            if mode in ('native', 'warm', 'checkpoint'):
                parent = self.root / '.local/virtual-camera/sessions'
                parent.mkdir(parents=True, exist_ok=True)
                # The runner verifies every input before starting QEMU.
                if mode == 'native':
                    command = [sys.executable, str(self.root / 'tools/native_window.py'), '--session', name]
                elif mode == 'checkpoint':
                    command = [sys.executable, str(self.root / 'tools/warm_checkpoint.py'),
                               '--report', str(parent / name)]
                elif self.has_community_engine():
                    command = [sys.executable, str(self.root / 'tools/community_warm_resume.py'),
                               '--report', str(parent / name)]
                else:
                    firmware = self.root / '.local/recovery-research'
                    lock = json.loads((self.root / 'config/native-window.lock.json').read_text())
                    command = [sys.executable, str(self.root / 'tools/probe_warm_resume.py'),
                               '--qemu', str(self.root / lock['qemu']['path']),
                               '--wbi', str(firmware / 'unpacked-4.01/firmware.tar_unpacked/0700_part_image/dev/nflasha5'),
                               '--fwtool-root', str(firmware / 'source/fwtool.py-master'), '--report', str(parent / name)]
            elif mode == 'baseline':
                for path, digest in self.config['inputs'].items():
                    source = self.root / path
                    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                        raise ValueError('实验输入缺失或已变化：' + path)
                runner = self.root / self.config['runner']
                parent = runner.parent
                command = [sys.executable, str(runner), name, '110',
                           str(self.root / self.config['commands']), *self.config['flags']]
            else:
                raise ValueError('未知的启动配置。')
            log = (parent / (name + '.host.log')).open('x')
            try:
                process = subprocess.Popen(command, cwd=self.root, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=log, start_new_session=True)
            except OSError:
                log.close()
                raise
            if self.log:
                self.log.close()
            self.user_stopped = False
            self.mode, self.output, self.log, self.process = mode, parent / name, log, process

    def stop(self):
        with self.lock:
            if self.running():
                self.user_stopped = True
                # This group belongs only to this console run. SIGINT allows
                # the bounded runner's finally block to close its sockets.
                os.killpg(self.process.pid, signal.SIGINT)
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=2)
            if self.log:
                self.log.close()
                self.log = None

    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        serial = ''
        if self.output and (self.output / 'serial.log').exists():
            serial = (self.output / 'serial.log').read_text(errors='replace')
        running = self.running()
        result = boot_status(serial, running)
        result.update(token=self.token, profile=self.config['profile'], mode=self.mode, running=running,
                      session=self.output.name if self.output else None)
        # Keep real lines only, excluding the kernel's long loading spinner.
        lines = [re.sub(r'[\x00-\x08\x0b-\x1f]', '', line) for line in serial.splitlines()
                 if len(line) < 300]
        result['log'] = '\n'.join(lines[-65:])
        if not result['error'] and not result['running']:
            if self.user_stopped:
                result['state'] = 'stopped_by_user'
            elif self.process is not None:
                if self.process.poll() != 0:
                    result['state'] = 'host_error'
                elif not result['completed']:
                    result['state'] = 'probe_incomplete'
        result.update(submission=None, nand_base_unchanged=None, community_decoder=None, window_buffers=None)
        if self.mode == 'native' and self.output:
            trace = self.output / 'mmio.log'
            if trace.is_file():
                result['submission'] = first_submission(trace.read_text(errors='replace'))
            report = self.output / 'result.json'
            if report.is_file():
                data = json.loads(report.read_text())
                result['nand_base_unchanged'] = data.get('nand_base_unchanged')
                result['community_decoder'] = data.get('community_decoder')
                result['window_buffers'] = data.get('window_buffers')
                if not (running or self.user_stopped or result['error']):
                    if data['state'] == 'timed_out':
                        result['state'] = 'probe_incomplete'
                    elif data['state'] == 'host_error':
                        result['state'] = 'host_error'
                        result['input_error'] = data.get('error', '')
                    elif result['completed'] and ((result['submission'] or {}).get('stop') or '').startswith('execution-unimplemented '):
                        result['state'] = 'gpu_blocked'
        if self.mode == 'warm' and self.output and not (running or self.user_stopped):
            report = self.output / 'result.json'
            if report.is_file():
                data = json.loads(report.read_text())
                result['resume'] = data
                if data.get('configured_cpus'):
                    result['profile'] = dict(result['profile'], emulated_linux_cpus=data['configured_cpus'])
                if data['state'] == 'kernel_resumed':
                    result['linux'] = True
                    result['nand_base_unchanged'] = data.get('nand_base_unchanged')
                    result['state'] = 'warm_watchdog' if data.get('stop_reason') == 'guest_watchdog_reset' else 'kernel_resumed'
                    if (data.get('stop_reason') == 'data_abort' and
                            data.get('broadcast', {}).get('storage_resume_entered')):
                        result['state'] = 'warm_storage_abort'
                    elif waiting_for_masked_reset(data):
                        result['state'] = 'warm_storage_irq_wait'
                elif data['state'] == 'guest_fault':
                    result['state'] = 'warm_fault'
                elif data['state'] in ('host_error', 'qemu_exit'):
                    result['state'] = 'host_error'
                    result['input_error'] = data.get('error', '恢复实验提前结束。')
                else:
                    result['state'] = 'probe_incomplete'
        if self.mode == 'checkpoint' and self.output and not (running or self.user_stopped):
            report = self.output / 'result.json'
            if report.is_file():
                data = json.loads(report.read_text())
                result['checkpoint'] = data
                if data.get('state') == 'checkpoint_replayed':
                    result['state'] = 'checkpoint_replayed'
                    result['linux'] = True
                    result['profile'] = dict(result['profile'], emulated_linux_cpus=data['verified_cpus'])
                elif data.get('state') == 'host_error':
                    result['state'] = 'host_error'
                    result['input_error'] = data.get('error', '')
                else:
                    result['state'] = 'probe_incomplete'
        return result


def serve(port):
    console = Console()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data, kind='application/json; charset=utf-8'):
            body = json.dumps(data, ensure_ascii=False).encode() if isinstance(data, dict) else data
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; object-src 'none'")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            return self.headers.get('Host') == '127.0.0.1:' + str(self.server.server_port)

        def do_GET(self):
            if not self.allowed():
                return self.reply(403, {'error': '仅接受本机入口。'})
            if self.path == '/api/status':
                return self.reply(200, console.status())
            asset = safe_asset(self.path)
            if not asset:
                return self.reply(404, {'error': '没有此入口。'})
            kind = {'html': 'text/html', 'js': 'text/javascript', 'css': 'text/css'}[asset.rsplit('.', 1)[1]]
            self.reply(200, (ASSETS / asset).read_bytes(), kind + '; charset=utf-8')

        def do_POST(self):
            origin = self.headers.get('Origin')
            expected = 'http://127.0.0.1:' + str(self.server.server_port)
            if not self.allowed() or origin not in (None, expected) or self.headers.get('X-Console-Token') != console.token:
                return self.reply(403, {'error': '请从本机控制台操作。'})
            if self.path not in ('/api/start', '/api/start-native', '/api/start-warm', '/api/checkpoint', '/api/stop') or self.headers.get('Content-Length', '0') != '0':
                return self.reply(400, {'error': '不支持此操作。'})
            try:
                if self.path == '/api/stop':
                    console.stop()
                else:
                    console.start({'/api/start': 'baseline', '/api/start-native': 'native', '/api/start-warm': 'warm', '/api/checkpoint': 'checkpoint'}[self.path])
                self.reply(200, console.status())
            except (ValueError, OSError) as exc:
                self.reply(409, {'error': str(exc)})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print('虚拟相机控制台：http://127.0.0.1:' + str(server.server_port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        console.stop()
        server.server_close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='本地 A7R II 模拟器实验控制台')
    parser.add_argument('--port', type=int, default=8765)
    serve(parser.parse_args().port)
