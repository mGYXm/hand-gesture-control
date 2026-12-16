"""Exercise Win32 event batches without sending any input to the user's desktop."""
import ctypes
import unittest

from controls import WindowsInput, INPUT, Controller
from gestures import TemporalGate


class FakeUser32:
    def __init__(self, results=()):
        self.results = list(results)
        self.batches = []
        self.fallback = []
        self.pressed = set()
        self.left_down = False

    def SetProcessDPIAware(self):
        return 1

    def SendInput(self, count, events, size):
        assert size == ctypes.sizeof(INPUT)
        batch = [(e.type, e.ki.wVk if e.type == 1 else 0,
                  e.ki.dwFlags if e.type == 1 else e.mi.dwFlags) for e in events]
        self.batches.append(batch)
        result = self.results.pop(0) if self.results else count
        if isinstance(result, Exception):
            raise result
        for kind, key, flags in batch[:result]:
            if kind == 1:
                if flags & WindowsInput.KEYUP:
                    self.pressed.discard(key)
                else:
                    self.pressed.add(key)
            elif flags & 2:
                self.left_down = True
            elif flags & 4:
                self.left_down = False
        return result

    def keybd_event(self, key, scan, flags, extra):
        assert flags & WindowsInput.KEYUP, 'Fallback may only release keys'
        self.fallback.append((key, flags))
        self.pressed.discard(key)

    def mouse_event(self, flags, x, y, data, extra):
        assert flags == 4
        self.left_down = False


class InputTests(unittest.TestCase):
    def test_input_structure_matches_win32_abi(self):
        self.assertEqual(ctypes.sizeof(INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)

    def test_alt_escape_is_one_balanced_batch(self):
        api = FakeUser32()
        api.left_down = True  # A physical drag must not be interrupted by key cleanup.
        adapter = WindowsInput(api=api)
        adapter.perform('window')
        self.assertEqual(api.batches[0], [(1,0x12,0),(1,0x1B,0),
                                         (1,0x1B,2),(1,0x12,2)])
        self.assertEqual(api.pressed, set())
        self.assertFalse(adapter._pressed)
        self.assertTrue(api.left_down)

    def test_partial_chord_is_released_before_error_returns(self):
        api = FakeUser32(results=[2])
        adapter = WindowsInput(api=api)
        with self.assertRaises(OSError):
            adapter.perform('window')
        self.assertEqual(api.pressed, set())
        self.assertFalse(adapter._pressed)

    def test_cleanup_has_keyup_fallback_when_sendinput_is_blocked(self):
        api = FakeUser32(results=[2, 0])
        adapter = WindowsInput(api=api)
        with self.assertRaises(OSError):
            adapter.perform('window')
        self.assertEqual(api.pressed, set())
        self.assertIn((0x12, 2), api.fallback)
        self.assertTrue(all(flags & 2 for _, flags in api.fallback))

    def test_cleanup_also_runs_after_api_exception(self):
        api = FakeUser32(results=[RuntimeError('API failed')])
        adapter = WindowsInput(api=api)
        with self.assertRaises(RuntimeError):
            adapter.perform('desktop')
        self.assertFalse(adapter._pressed)
        self.assertEqual(api.pressed, set())

    def test_click_failure_releases_mouse_button(self):
        api = FakeUser32(results=[1])
        adapter = WindowsInput(api=api)
        with self.assertRaises(OSError):
            adapter.click()
        self.assertFalse(api.left_down)
        self.assertFalse(adapter._mouse_down)

    def test_repeated_gestures_keep_working_without_held_modifiers(self):
        api = FakeUser32()
        controller = Controller(WindowsInput(api=api))
        controller.enabled = True
        gate = TemporalGate()
        commands = 0
        for i, label in enumerate(['peace','stop','ok','fist','thumb_up','thumb_down']*20):
            now = i*2.
            gate.update(label, now)
            event = gate.update(label, now+.5)
            self.assertEqual(event, label)
            self.assertIsNotNone(controller.trigger(event, now+.5))
            self.assertEqual(api.pressed, set())
            commands += 1
        self.assertEqual(commands, 120)
        controller.pause()
        self.assertEqual(api.pressed, set())

    def test_pause_repairs_alt_left_by_previous_process(self):
        api = FakeUser32()
        api.pressed.update([0x12, 0xA4, 0xA5, 0x5B, 0x1B])
        api.left_down = True  # A previous process may have left this down.
        controller = Controller(WindowsInput(api=api))
        controller.enabled = True
        controller.pause()
        self.assertFalse(controller.enabled)
        self.assertEqual(api.pressed, set())
        self.assertFalse(api.left_down)

    def test_neutral_none_other_flicker_rearms_same_gesture(self):
        gate = TemporalGate()
        for i in range(10):
            now = i*2.
            gate.update('peace', now)
            self.assertEqual(gate.update('peace', now+.5), 'peace')
            for offset, label in [(1.,'none'),(1.1,'other'),(1.2,'none'),(1.4,'other')]:
                gate.update(label, now+offset)


if __name__ == '__main__':
    unittest.main()
