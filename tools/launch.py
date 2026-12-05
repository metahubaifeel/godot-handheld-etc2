#!/usr/bin/python3 -I
"""KungFuPai (YierPai) Godot session for NGP45HT.

Reuses the established TreeOS display-session pattern: ES guard marker,
transient systemd unit, Weston on DRM, pad->keyboard/mouse bridge,
game runs unprivileged as `ark`.
"""
import os
from pathlib import Path
import pwd
import select
import signal
import stat
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pad

INSTALL = Path('/usr/local/libexec/treeos-kfp')
BASE = Path('/roms/kungfupai')
GODOT = BASE / 'godot46'
PCK = BASE / 'yierpai.pck'
SAVES = BASE / 'saves'
UNIT = 'treeos-kfp-godot'
ES = 'emulationstation.service'
RUNTIME = Path('/run/treeos-flash-play')
DRM = '/dev/dri/card0'
USER = 'ark'
SYSTEMCTL = '/usr/bin/systemctl'
PYTHON = '/usr/bin/python3'
SET_PRIV = '/usr/bin/setpriv'
WESTON = '/usr/bin/weston'
UDEVADM = '/usr/bin/udevadm'
FUSER = '/usr/bin/fuser'
SAFE_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
WESTON_SOCKET = 'game-wayland'


def run(args, **kw):
    return subprocess.run(args, env=SAFE_ENV, **kw)


def preflight():
    for path in (GODOT, Path(WESTON), Path(SET_PRIV), Path(UDEVADM), Path(FUSER)):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError(f'Missing executable: {path}')
    with os.fdopen(os.open(PCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode) or file.read(4) != b'GDPC':
            raise RuntimeError('Missing Godot pack header (check yierpai.pck)')
    pad.config(BASE)
    pad.find_pad()


def stop_child(proc, timeout=3):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except ProcessLookupError:
        pass
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def worker():
    if os.geteuid() != 0 or not os.environ.get('INVOCATION_ID') or not RUNTIME.is_dir():
        raise RuntimeError('Use the managed display session')
    preflight()
    account = pwd.getpwnam(USER)
    state = SAVES
    state.mkdir(parents=True, exist_ok=True)
    os.chown(state, account.pw_uid, account.pw_gid)
    weston_dir = RUNTIME / 'weston'
    client_dir = RUNTIME / 'client'
    for d in (weston_dir, client_dir):
        d.mkdir(mode=0o700, exist_ok=True)
    os.chown(client_dir, account.pw_uid, account.pw_gid)
    env = {**SAFE_ENV, 'HOME': str(state), 'USER': account.pw_name,
           'XDG_DATA_HOME': str(state / '.local' / 'share'),
           'XDG_CONFIG_HOME': str(state / '.config'),
           'XDG_CACHE_HOME': str(state / '.cache'),
           'XDG_RUNTIME_DIR': str(client_dir), 'WAYLAND_DISPLAY': WESTON_SOCKET}
    prefix = [SET_PRIV, '--reuid', str(account.pw_uid), '--regid', str(account.pw_gid),
              '--init-groups', '--no-new-privs', '--']
    for sub in ('.local/share', '.config', '.cache'):
        (state / sub).mkdir(parents=True, exist_ok=True)
        os.chown(state / sub, account.pw_uid, account.pw_gid)

    marker = RUNTIME / 'owns-display'
    stopped = False

    def request_stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    weston = grabber = game = None
    read_fd = write_fd = None
    try:
        if marker.exists():
            other = run([SYSTEMCTL, 'is-active', '--quiet', 'flash-199408-mapper'], timeout=5).returncode == 0
            if other:
                raise RuntimeError('另一个游戏会话正在占用屏幕')
            marker.unlink()
        marker.touch(mode=0o600, exist_ok=False)
        run([SYSTEMCTL, 'stop', ES], check=True, timeout=12)
        run(['/usr/bin/pkill', '-x', 'weston'], timeout=5)
        for _ in range(50):
            if run([FUSER, '-s', DRM], timeout=2).returncode == 1:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('DRM still busy')

        read_fd, write_fd = os.pipe()
        grabber = subprocess.Popen([PYTHON, '-I', str(INSTALL / 'pad.py'), str(BASE), str(write_fd)],
                                   env=SAFE_ENV, pass_fds=(write_fd,))
        os.close(write_fd)
        write_fd = None
        if not select.select([read_fd], [], [], 6)[0] or os.read(read_fd, 1) != b'R':
            raise RuntimeError('Pad/uinput failed to become ready')
        run([UDEVADM, 'settle', '--timeout=3'], check=True, timeout=4)

        socket = weston_dir / WESTON_SOCKET
        weston = subprocess.Popen([WESTON, '--backend=drm', '--drm-device=card0',
                                   '--shell=kiosk', '--no-config', '--idle-time=0',
                                   '--socket=' + WESTON_SOCKET],
                                  env={**SAFE_ENV, 'XDG_RUNTIME_DIR': str(weston_dir)})
        for _ in range(80):
            if weston.poll() is not None or grabber.poll() is not None:
                raise RuntimeError('Weston or pad exited during startup')
            if socket.is_socket():
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Weston socket not ready')
        os.chmod(weston_dir, 0o711)
        os.chown(socket, account.pw_uid, account.pw_gid)
        os.chmod(socket, 0o600)
        link = client_dir / WESTON_SOCKET
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(socket)

        command = prefix + [str(GODOT), '--main-pack', str(PCK),
                            '--display-driver', 'wayland', '--rendering-method', 'gl_compatibility',
                            '--rendering-driver', 'opengl3_es', '--resolution', '1024x768',
                            '--fullscreen', '--print-fps']
        game = subprocess.Popen(command, env=env, cwd=str(state),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def pump(stream):
            for line in iter(stream.readline, b''):
                try:
                    sys.stdout.buffer.write(line)
                    sys.stdout.buffer.flush()
                except (OSError, ValueError):
                    pass

        threading.Thread(target=pump, args=(game.stdout,), daemon=True).start()
        print('KungFuPai started (unprivileged); Select + Start exits', flush=True)
        while game.poll() is None:
            if stopped:
                return 0
            if weston.poll() is not None:
                raise RuntimeError('Weston exited during play')
            if select.select([read_fd], [], [], .15)[0]:
                request = os.read(read_fd, 1)
                if request == b'Q':
                    print('Select + Start: stopping the session', flush=True)
                    return 0
                if request != b'M':
                    raise RuntimeError('Input helper exited during play')
        return game.returncode or 0
    finally:
        stop_child(game, timeout=5)
        stop_child(grabber)
        if read_fd is not None:
            try:
                os.close(read_fd)
            except OSError:
                pass
        stop_child(weston)


def start():
    if run([SYSTEMCTL, 'is-active', '--quiet', UNIT], timeout=5).returncode == 0:
        raise RuntimeError('已经有一个游戏会话在运行')
    restore = f'rm -f {RUNTIME}/owns-display; {SYSTEMCTL} --no-block start {ES}'
    process = ['/usr/bin/systemd-run', '--quiet', '--collect', f'--unit={UNIT}',
               '--service-type=exec', '-p', 'RuntimeDirectory=treeos-flash-play',
               '-p', 'RuntimeDirectoryMode=0711', '-p', 'TimeoutStopSec=15',
               '-p', 'KillMode=mixed', '-p', f'ExecStopPost=/bin/sh -c "{restore}"',
               PYTHON, '-I', str(INSTALL / 'launch.py'), '--worker']
    for _ in range(20):
        result = subprocess.run(process, env=SAFE_ENV, capture_output=True, timeout=15)
        if result.returncode == 0:
            return 0
        message = (result.stderr or b'').decode('utf-8', 'replace').strip()
        if 'already loaded' not in message and 'fragment file' not in message:
            raise RuntimeError(message or 'Could not start the display session')
        run([SYSTEMCTL, 'reset-failed', UNIT], timeout=5)
        time.sleep(.5)
    raise RuntimeError('上一次会话还在收尾，请稍后重试')


def main(args):
    if args == ['--check']:
        preflight()
        print('Files, configuration and controller node verified; not a play test.')
        return 0
    if os.geteuid() != 0:
        raise RuntimeError('Managed launch requires root')
    if args == ['--start']:
        return start()
    if args == ['--worker']:
        return worker()
    raise RuntimeError('Expected --check, --start or --worker')


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f'kfp-godot: {exc}')
