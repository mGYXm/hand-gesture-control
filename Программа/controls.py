"""Windows input adapter. Construction never sends input; tests inject a fake adapter."""
import ctypes
import atexit
import sys
import time


# Fixed-width Win32 types and a pointer-sized extra-info field are required on x64.
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', ctypes.c_uint16), ('wScan', ctypes.c_uint16),
                ('dwFlags', ctypes.c_uint32), ('time', ctypes.c_uint32),
                ('dwExtraInfo', ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', ctypes.c_int32), ('dy', ctypes.c_int32),
                ('mouseData', ctypes.c_uint32), ('dwFlags', ctypes.c_uint32),
                ('time', ctypes.c_uint32), ('dwExtraInfo', ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', ctypes.c_uint32), ('wParamL', ctypes.c_uint16),
                ('wParamH', ctypes.c_uint16)]


class INPUTDATA(ctypes.Union):
    _fields_ = [('ki', KEYBDINPUT), ('mi', MOUSEINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ('data',)
    _fields_ = [('type', ctypes.c_uint32), ('data', INPUTDATA)]

PROFILES = {
    'Рабочий стол': {
        'stop': ('Показать / вернуть рабочий стол', 'desktop'),
        'peace': ('Следующее окно', 'window'),
        'ok': ('Музыка: пуск / пауза', 'play'),
        'fist': ('Выключить / включить звук', 'mute'),
        'thumb_up': ('Громкость +', 'volume_up'),
        'thumb_down': ('Громкость −', 'volume_down'),
    },
    'Презентация': {
        'stop': ('Показать / вернуть рабочий стол', 'desktop'),
        'peace': ('Следующий слайд', 'next'),
        'ok': ('Предыдущий слайд', 'previous'),
        'fist': ('Чёрный экран в показе слайдов', 'blackout'),
        'thumb_up': ('Начать показ слайдов', 'slideshow'),
        'thumb_down': ('Завершить показ слайдов', 'escape'),
    },
}


class WindowsInput:
    supported = sys.platform == 'win32'
    KEYS = {
        'desktop': (0x5B, 0x44), 'window': (0x12, 0x1B),
        'play': (0xB3,), 'mute': (0xAD,), 'volume_up': (0xAF,),
        'volume_down': (0xAE,), 'next': (0x27,), 'previous': (0x25,),
        'blackout': (0x42,), 'slideshow': (0x74,), 'escape': (0x1B,),
    }
    KEYUP, EXTENDED = 0x0002, 0x0001
    MODIFIERS = (0x12, 0xA4, 0xA5, 0x5B, 0x5C)  # Alt variants and Windows keys
    EXTENDED_KEYS = {0x5B, 0x5C, 0xA5, 0xA3, 0x21, 0x22, 0x23, 0x24,
                     0x25, 0x26, 0x27, 0x28, 0xAD, 0xAE, 0xAF, 0xB3}

    def __init__(self, api=None):
        native = api is None and self.supported
        self.api = api if api is not None else (ctypes.WinDLL('user32', use_last_error=True) if native else None)
        self.last_input_at = -float('inf')
        self._pressed = set()
        self._mouse_down = False
        if native:
            self.api.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
            self.api.SendInput.restype = ctypes.c_uint
            self.api.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint32, ctypes.c_size_t]
            self.api.keybd_event.restype = None
            self.api.GetAsyncKeyState.argtypes = [ctypes.c_int]
            self.api.GetAsyncKeyState.restype = ctypes.c_short
            atexit.register(self.release_all)
        if self.api:
            # Keep pointer coordinates consistent on scaled Windows displays.
            self.api.SetProcessDPIAware()

    def _key(self, key, up=False):
        event = INPUT(type=1)
        flags = self.EXTENDED if key in self.EXTENDED_KEYS else 0
        event.ki = KEYBDINPUT(wVk=key, dwFlags=flags | (self.KEYUP if up else 0))
        return event

    @staticmethod
    def _mouse(flags):
        event = INPUT(type=0)
        event.mi = MOUSEINPUT(dwFlags=flags)
        return event

    def _send(self, events):
        events = (INPUT * len(events))(*events)
        sent = self.api.SendInput(len(events), events, ctypes.sizeof(INPUT))
        if sent != len(events):
            raise OSError(f'Windows приняла {sent} из {len(events)} событий ввода. '
                          'Команда остановлена; проверьте активное окно и его права.')

    def release_all(self, recover=True):
        """Release our input; lifecycle cleanup also repairs stale Esc/left mouse."""
        if not self.api:
            return
        keys = sorted(self._pressed | set(self.MODIFIERS) | ({0x1B} if recover else set()), reverse=True)
        events = [self._key(key, up=True) for key in keys]
        mouse_up = self._mouse_down or recover
        if mouse_up:
            events.append(self._mouse(0x0004))
        failed = set()
        mouse_failed = False
        try:
            self._send(events)
        except Exception:
            # Last-resort key-UP only; no separate key-down calls anywhere.
            for key in keys:
                flags = self.KEYUP | (self.EXTENDED if key in self.EXTENDED_KEYS else 0)
                try:
                    self.api.keybd_event(key, 0, flags, 0)
                except Exception:
                    failed.add(key)
            if mouse_up:
                try:
                    self.api.mouse_event(0x0004, 0, 0, 0, 0)
                except Exception:
                    mouse_failed = True
        finally:
            self._pressed.difference_update(keys)
            self._pressed.update(failed)
            self._mouse_down = mouse_failed

    def perform(self, action):
        if not self.api:
            raise RuntimeError('Системное управление доступно в Windows')
        keys = self.KEYS[action]
        self.last_input_at = time.monotonic()
        self._pressed.update(keys)
        try:
            self._send([self._key(key) for key in keys] +
                       [self._key(key, up=True) for key in reversed(keys)])
        finally:
            self.release_all(recover=False)

    def cursor(self, x, y):
        if self.api:
            self.api.SetCursorPos(round(x*(self.api.GetSystemMetrics(0)-1)),
                                  round(y*(self.api.GetSystemMetrics(1)-1)))

    def click(self):
        if self.api:
            self.last_input_at = time.monotonic()
            self._mouse_down = True
            try:
                self._send([self._mouse(0x0002), self._mouse(0x0004)])
            finally:
                self.release_all(recover=False)

    def f8_down(self):
        return bool(self.api and self.api.GetAsyncKeyState(0x77) & 0x8000)


class Controller:
    def __init__(self, adapter=None):
        self.adapter = adapter or WindowsInput()
        self.enabled = False
        self.profile = 'Рабочий стол'
        self.mouse_enabled = False
        self.reset_pointer()

    def reset_pointer(self):
        self.pointer = None
        self.pointer_ready = False
        self.point_since = None
        self.last_point = -float('inf')

    def pause(self):
        self.enabled = False
        self.reset_pointer()
        self.adapter.release_all()

    def trigger(self, gesture, now):
        if not self.enabled:
            return None
        if gesture == 'pinch' and self.mouse_enabled and self.pointer_ready and now-self.last_point < 1.2:
            self.adapter.click()
            self.pointer_ready = False
            return 'Щелчок мыши'
        command = PROFILES[self.profile].get(gesture)
        if command:
            self.adapter.perform(command[1])
            return command[0]
        return None

    def track(self, label, points, shape, now):
        if not self.enabled or not self.mouse_enabled or points is None:
            self.reset_pointer()
            return
        if label == 'point':
            if self.point_since is None:
                self.point_since = now
            if now-self.point_since < .35:
                return
            h, w = shape[:2]
            x = max(0., min(1., (points[8][0]/w-.15)/.70))
            y = max(0., min(1., (points[8][1]/h-.15)/.70))
            self.pointer = (x, y) if self.pointer is None else (
                self.pointer[0]*.7+x*.3, self.pointer[1]*.7+y*.3)
            self.adapter.cursor(*self.pointer)
            self.pointer_ready = True
            self.last_point = now
        else:
            self.point_since = None
            if label != 'pinch' or now-self.last_point > 1.2:
                self.pointer_ready = False
                self.pointer = None
