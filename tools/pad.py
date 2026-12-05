#!/usr/bin/env python3
"""NGP45HT physical pad -> uinput keyboard/mouse for the Godot title only."""
from dataclasses import dataclass
import fcntl
import json
import math
import os
from pathlib import Path
import re
import select
import stat
import struct
import sys
import time

# Keep the mapping semantics of the device's padinput_godot.py.
BUTTONS = dict(south=305, east=304, west=308, north=307, dpad_up=544,
               dpad_down=545, dpad_left=546, dpad_right=547, l1=310,
               r1=311, l2=312, r2=313, select=314, start=315, fn=316,
               l3=317, r3=318)
STICKS = dict(wasd=(17, 31, 30, 32), arrows=(103, 108, 105, 106))
DIRECTIONS = ('up', 'down', 'left', 'right')
# Private row IDs, never injected as Linux keycodes or read as physical buttons.
AXIS_ROWS = {f'{side}_stick_{direction}': 4096 + side_index * 4 + index
             for side_index, side in enumerate(('left', 'right'))
             for index, direction in enumerate(DIRECTIONS)}
BINDING_CODES = {**BUTTONS, **AXIS_ROWS}
POINTER_SOURCES = ('none', 'dpad', 'left', 'right')
MOUSE = dict(left=272, right=273, middle=274)
EVENT = struct.Struct('@llHHi')
EV_KEY, EV_REL, EV_ABS = 1, 2, 3
EVIOCGRAB = 0x40044590


def text(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
                   encoding='utf-8') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError(f'Not a regular file: {path}')
        data = file.read(16385)
        if len(data) > 16384:
            raise ValueError(f'Configuration too large: {path}')
        return data


TURBO_MODES = ('hold', 'toggle')


@dataclass(frozen=True)
class Tuning:
    speed: float = 1.0
    deadzone: int = 300
    curve: float = 2.0
    rate: int = 10  # turbo presses per second


def tuning(values):
    allowed = {'MOUSE_SPEED', 'MOUSE_DEADZONE', 'MOUSE_CURVE', 'TURBO_RATE'}
    if values.keys() - allowed:
        raise ValueError('Unknown mouse setting')
    result = Tuning(float(values.get('MOUSE_SPEED', 1)),
                    int(values.get('MOUSE_DEADZONE', 300)),
                    float(values.get('MOUSE_CURVE', 2)),
                    int(values.get('TURBO_RATE', 10)))
    if (not .1 <= result.speed <= 10 or not 100 <= result.deadzone <= 1200
            or not 1 <= result.curve <= 3 or not 2 <= result.rate <= 30):
        raise ValueError('Mouse settings out of bounds')
    return result


def expanded_bindings(bindings):
    """Read legacy stick presets without migrating or writing the user's file."""
    if not isinstance(bindings, dict):
        raise ValueError('bindings must be an object')
    sticks = [bindings.get(name, 'none') for name in ('left_stick', 'right_stick')]
    if any(mode not in ('none', 'wasd', 'arrows', 'pointer', 'custom') for mode in sticks):
        raise ValueError('Invalid stick mode')
    if 'pointer_source' not in bindings and sticks.count('pointer') > 1:
        raise ValueError('Only one source can own the pointer')
    source = bindings.get('pointer_source', next((side for side, mode in
                          zip(('left', 'right'), sticks) if mode == 'pointer'), 'none'))
    if source not in POINTER_SOURCES:
        raise ValueError('Invalid pointer source')
    result = dict(bindings)
    for side, mode in zip(('left', 'right'), sticks):
        for direction, code in zip(DIRECTIONS, STICKS.get(mode, (None,) * 4)):
            result.setdefault(f'{side}_stick_{direction}', {'keys': [] if code is None else [code]})
    return sticks, source, result


def config(base):
    raw = json.loads(text(base / 'bindings.json'))
    sticks, source, bindings = expanded_bindings(raw['bindings'])
    buttons = {}
    turbo_modes = {}
    for name, actions in bindings.items():
        if name in ('left_stick', 'right_stick', 'pointer_source'):
            continue
        if name not in BINDING_CODES or not isinstance(actions, dict) or actions.keys() - {'keys', 'mouse', 'mouse_buttons', 'turbo'}:
            raise ValueError(f'Invalid binding: {name}')
        keys = actions.get('keys', [])
        if not isinstance(keys, list) or len(keys) > 16 or any(type(k) is not int or not 1 <= k <= 255 for k in keys):
            raise ValueError(f'Invalid Linux keycode list: {name}')
        clicks = actions.get('mouse_buttons', [])
        if (not isinstance(clicks, list) or len(clicks) > 3
                or any(not isinstance(m, str) or m not in MOUSE for m in clicks)):
            raise ValueError(f'Invalid mouse buttons: {name}')
        mouse = actions.get('mouse')
        if mouse is not None:
            if not isinstance(mouse, str) or mouse not in MOUSE:
                raise ValueError(f'Invalid mouse button: {name}')
            clicks = clicks + [mouse]
        turbo = actions.get('turbo')
        if turbo is not None:
            if name in AXIS_ROWS:
                raise ValueError(f'Analog direction cannot repeat: {name}')
            if turbo not in TURBO_MODES:
                raise ValueError(f'Invalid turbo mode: {name}')
            turbo_modes[BINDING_CODES[name]] = turbo
        buttons[BINDING_CODES[name]] = {(EV_KEY, k, 'kbd') for k in keys}
        buttons[BINDING_CODES[name]].update((EV_KEY, MOUSE[m], 'mouse') for m in clicks)
    values = {}
    try:
        settings = text(base / 'settings.conf')
    except FileNotFoundError:
        settings = ''
    for line in settings.splitlines():
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r'(MOUSE_SPEED|MOUSE_DEADZONE|MOUSE_CURVE|TURBO_RATE)\s*=\s*(\d+(?:\.\d+)?)', line)
        if not match or match[1] in values:
            raise ValueError('Invalid or duplicate mouse setting')
        values[match[1]] = match[2]
    return sticks, buttons, tuning(values), source, turbo_modes


def menu_config(settings):
    buttons = {BUTTONS[name]: {(EV_KEY, code, 'kbd')} for name, code in
               [('south', 28), ('east', 1), ('west', 14), ('north', 60),
                ('select', 59), ('start', 65), ('fn', 50),
                ('dpad_up', 103), ('dpad_down', 108), ('dpad_left', 105), ('dpad_right', 106),
                ('l1', 104), ('r1', 109), ('l2', 61), ('l3', 63), ('r3', 64)]}
    # R2 is a real mouse click so the pointer/click test exercises the same path the
    # game uses (it was mistakenly mapped to F3 during the menu rewrite).
    buttons[BUTTONS['r2']] = {(EV_KEY, 272, 'mouse')}
    return ['arrows', 'pointer'], buttons, settings[2], 'right', {}


def without_hotkey(settings):
    class Fixed(Mapping):
        def __init__(self):
            super().__init__(settings)
            self.menu_hotkey = False
    return Fixed


class Mapping:
    def __init__(self, settings):
        self.sticks, buttons, self.tuning = settings[:3]
        self.buttons = {key: set(actions) for key, actions in buttons.items()}
        self.pointer_source = settings[3] if len(settings) > 3 else next(
            (side for side, mode in zip(('left', 'right'), self.sticks) if mode == 'pointer'), 'none')
        for side, mode in zip(('left', 'right'), self.sticks):
            for direction, key in zip(DIRECTIONS, STICKS.get(mode, ())):
                self.buttons.setdefault(AXIS_ROWS[f'{side}_stick_{direction}'], {(EV_KEY, key, 'kbd')})
        self.turbo = dict(settings[4]) if len(settings) > 4 else {}
        self.turbo_rate = max(2, min(30, int(round(self.tuning.rate))))
        self.turbo_phase = 0.0
        self.turbo_latched = set()
        self.turbo_was_down = set()
        self.turbo_sent = set()
        self.axes = [[0, 0], [0, 0]]
        self.axis_held = set()
        self.held = set()
        self.sent = set()
        self.remainder = [0.0, 0.0]
        self.menu_hotkey = True
        # Menu navigation must ignore resting drift, so it uses a stricter threshold.
        self.axis_threshold = (600, 450)

    def event(self, kind, code, value):
        if kind == EV_ABS and code in (0, 1, 3, 4):
            self.axes[code // 3][code % 3] = value
        elif kind == EV_KEY and value in (0, 1) and code in BUTTONS.values():
            if value:
                self.held.add(code)
                if {BUTTONS['select'], BUTTONS['start']} <= self.held:
                    return 'Q'
                if code == BUTTONS['fn'] and self.menu_hotkey:
                    return 'M'
            else:
                self.held.discard(code)
        return False

    def outputs(self, dt=0.0):
        active = set(self.held)
        for side, (x, y), mode in zip(('left', 'right'), self.axes, self.sticks):
            for direction, amount in zip(DIRECTIONS, (-y, y, -x, x)):
                row = AXIS_ROWS[f'{side}_stick_{direction}']
                threshold = (self.axis_threshold[1] if row in self.axis_held
                             else self.axis_threshold[0])
                if mode != 'none' and amount > threshold:
                    self.axis_held.add(row)
                    active.add(row)
                else:
                    self.axis_held.discard(row)
        # Pointer ownership masks the four directions, never L3/R3. Bindings stay intact.
        if self.pointer_source == 'dpad':
            active.difference_update(BUTTONS[f'dpad_{d}'] for d in DIRECTIONS)
            x = 1800 * ((BUTTONS['dpad_right'] in self.held) - (BUTTONS['dpad_left'] in self.held))
            y = 1800 * ((BUTTONS['dpad_down'] in self.held) - (BUTTONS['dpad_up'] in self.held))
        elif self.pointer_source in ('left', 'right'):
            active.difference_update(AXIS_ROWS[f'{self.pointer_source}_stick_{d}'] for d in DIRECTIONS)
            x, y = self.axes[0 if self.pointer_source == 'left' else 1]
        else:
            x = y = 0
        # Turbo repeats a running control's own keys instead of holding them.
        running_turbo = set()
        if self.turbo and dt > 0:
            self.turbo_phase = (self.turbo_phase + dt * self.turbo_rate) % 1.0
            for code, mode in self.turbo.items():
                down = code in active
                if mode == 'toggle' and down and code not in self.turbo_was_down:
                    self.turbo_latched ^= {code}
                if (code in self.turbo_latched) if mode == 'toggle' else down:
                    running_turbo.add(code)
            self.turbo_was_down = {code for code in self.turbo if code in active}
        wanted = set().union(*(self.buttons.get(b, set()) for b in active if b not in running_turbo))
        pool = set().union(*(self.buttons.get(code, set()) for code in running_turbo))
        # A key another control holds steadily is never pulsed.
        pulsed = (pool - wanted) if self.turbo_phase < 0.5 else set()
        for value, changes in ((0, self.turbo_sent - pulsed), (1, pulsed - self.turbo_sent)):
            for kind, key, device in sorted(changes):
                yield device, kind, key, value
        self.turbo_sent = pulsed
        if dt > 0:
            magnitude = math.hypot(x, y)
            if magnitude <= self.tuning.deadzone:
                self.remainder = [0.0, 0.0]
            else:
                strength = min(1.0, (magnitude - self.tuning.deadzone) / (1800 - self.tuning.deadzone))
                # Units are pixels/second, independent of event arrival rate.
                distance = 120 * self.tuning.speed * strength ** self.tuning.curve * min(dt, .05)
                for axis, value in enumerate((x, y)):
                    total = self.remainder[axis] + value / magnitude * distance
                    delta = int(total)
                    self.remainder[axis] = total - delta
                    if delta:
                        yield 'mouse', EV_REL, axis, delta
        # Multiple physical owners of the same key do not release it early.
        for value, changes in ((0, self.sent - wanted), (1, wanted - self.sent)):
            # Chords press modifiers first and release them last (not a macro).
            modifiers = (29, 42, 54, 56, 97, 100, 125, 126)
            ordered = sorted(changes, key=lambda item: (
                (item[2] == 'kbd' and item[1] in modifiers) == (value == 0), item))
            for kind, key, device in ordered:
                yield device, kind, key, value
        self.sent = wanted


def open_virtual(name, keys, rel=False):
    fd = os.open('/dev/uinput', os.O_WRONLY | os.O_CLOEXEC)
    try:
        fcntl.ioctl(fd, 0x40045564, EV_KEY)
        for key in keys:
            fcntl.ioctl(fd, 0x40045565, key)
        if rel:
            fcntl.ioctl(fd, 0x40045564, EV_REL)
            for axis in (0, 1):
                fcntl.ioctl(fd, 0x40045566, axis)
        fcntl.ioctl(fd, 0x405C5503, struct.pack('HHHH80sI', 3, 1, 1, 1, name.encode(), 0))
        fcntl.ioctl(fd, 0x5501)
        return fd
    except BaseException:
        os.close(fd)
        raise


def find_pad():
    pads = [p.parent.parent.name for p in Path('/sys/class/input').glob('event*/device/name')
            if p.read_text().strip() == 'rk3562-joystick']
    if len(pads) != 1:
        raise RuntimeError(f'Expected one built-in rk3562-joystick, found {len(pads)}')
    return Path('/dev/input') / pads[0]


def normalize_axis(value, low, high):
    if high <= low:
        raise ValueError('Invalid controller axis range')
    center = (low + high) / 2
    extent = high - center if value >= center else center - low
    return round(max(-1, min(1, (value - center) / extent)) * 1800)


def run(settings, notify, preview=None):
    mapping = Mapping(settings)
    if preview is not None:
        mapping.menu_hotkey = False  # M is a fixed UI key, not an unexpected pipe message.
        mapping.axis_threshold = (1000, 800)  # A drifting stick must not walk the menu.
    devices = {}
    fd = os.open(find_pad(), os.O_RDONLY | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, EVIOCGRAB, 1)
        ranges = {}
        for code in (0, 1, 3, 4):
            info = bytearray(24)
            fcntl.ioctl(fd, 0x80184540 + code, info, True)  # EVIOCGABS
            value, low, high, _, _, _ = struct.unpack('iiiiii', info)
            ranges[code] = low, high
            normalize_axis(value, low, high)  # Reject invalid ranges before ready.
        devices['kbd'] = open_virtual('zmxy3-godot-keys', range(1, 256))
        if mapping.pointer_source != 'none' or any(d == 'mouse' for binds in mapping.buttons.values() for _, _, d in binds):
            devices['mouse'] = open_virtual('zmxy3-godot-mouse', MOUSE.values(), rel=True)
        os.write(notify, b'R')

        def emit(outputs):
            for device, kind, key, value in outputs:
                os.write(devices[device], EVENT.pack(0, 0, kind, key, value) + EVENT.pack(0, 0, 0, 0, 0))

        sync_lost = False
        clock = time.monotonic()
        next_motion = clock + .01
        next_reload = clock + .2
        next_status = clock
        observed = set()
        status_last = None
        while True:
            if select.select([fd], [], [], max(0, next_motion - time.monotonic()))[0]:
                try:
                    data = os.read(fd, EVENT.size * 64)
                except BlockingIOError:
                    continue
                if not data:
                    raise RuntimeError('Controller disconnected')
                quit_requested = False
                for _, _, kind, code, value in EVENT.iter_unpack(data):
                    if kind == 0 and code == 3:  # EV_SYN/SYN_DROPPED
                        mapping.held.clear()
                        mapping.axes = [[0, 0], [0, 0]]
                        mapping.axis_held.clear()
                        mapping.remainder = [0.0, 0.0]
                        emit(mapping.outputs())
                        sync_lost = True
                    if sync_lost:
                        if kind == 0 and code == 0:  # Resume after SYN_REPORT.
                            sync_lost = False
                        continue
                    if kind == EV_ABS and code in ranges:
                        value = normalize_axis(value, *ranges[code])
                    request = mapping.event(kind, code, value)
                    if kind == EV_KEY and value == 1 and code in BUTTONS.values():
                        observed.add(code)
                    if request:
                        os.write(notify, request.encode())
                        quit_requested = True
                        break
                    emit(mapping.outputs())
                if quit_requested:
                    return
            now = time.monotonic()
            if now >= next_motion:
                emit(mapping.outputs(dt=now - clock))
                clock, next_motion = now, now + .01
            if preview is not None and now >= next_reload:
                try:
                    mapping.tuning = tuning(json.loads(text(preview)))
                except (ValueError, OSError, TypeError, AttributeError):
                    pass  # A missing/invalid transient preview never changes game settings.
                next_reload = now + .2
            if preview is not None and now >= next_status:
                snapshot = {'held': sorted(mapping.held), 'seen': sorted(observed), 'axes': mapping.axes}
                encoded = json.dumps(snapshot)
                if encoded != status_last:
                    # Bounded menu-only status, at most 10 Hz; never fsync the game card.
                    target = preview.with_name('input-state.json')
                    temp = target.with_suffix('.json.tmp')
                    with open(temp, 'w', encoding='utf-8') as out:
                        out.write(encoded)
                    os.chmod(temp, 0o644)
                    os.replace(temp, target)
                    status_last = encoded
                next_status = now + .1
    finally:
        for device in devices.values():
            os.close(device)
        os.close(fd)  # Also releases EVIOCGRAB.


if __name__ == '__main__':
    settings = config(Path(sys.argv[1]))
    preview = Path(sys.argv[3]) if len(sys.argv) == 4 else None
    run(menu_config(settings) if preview else settings, int(sys.argv[2]), preview)
