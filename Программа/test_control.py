import http.client
import ssl
import sys
import time
import unittest

from controls import Controller
from gestures import TemporalGate, classify_control, detect, detector, load_sample, np
from phone_camera import PhoneCamera, MAX_FRAME


class FakeInput:
    supported = True

    def f8_down(self):
        return False

    def __init__(self):
        self.actions = []
        self.releases = 0
        self.last_input_at = -float('inf')

    def release_all(self):
        self.releases += 1

    def perform(self, action):
        self.actions.append(action)

    def cursor(self, x, y):
        self.actions.append(('cursor', x, y))

    def click(self):
        self.actions.append('click')


class ControlTests(unittest.TestCase):
    def test_time_gate_is_independent_of_fps(self):
        for fps in (5, 15, 60):
            gate = TemporalGate()
            events = [(i/fps, result) for i in range(fps*4)
                      if (result := gate.update('stop', i/fps))]
            self.assertEqual(len(events), 1)
            self.assertGreaterEqual(events[0][0], .45)
            self.assertLess(events[0][0], .45+1/fps+.001)

    def test_brief_noise_does_not_repeat_command(self):
        gate = TemporalGate()
        self.assertIsNone(gate.update('peace', 0))
        self.assertEqual(gate.update('peace', .5), 'peace')
        gate.update('none', 1)
        gate.update('none', 1.1)
        gate.update('peace', 1.2)
        self.assertIsNone(gate.update('peace', 2))
        gate.update('none', 2.1)
        gate.update('none', 2.5)
        gate.update('peace', 2.6)
        self.assertEqual(gate.update('peace', 3.1), 'peace')

    def test_cooldown_and_reset(self):
        gate = TemporalGate()
        gate.update('stop', 0)
        gate.update('stop', .5)
        gate.update('ok', .51)
        self.assertIsNone(gate.update('ok', 1.))
        self.assertEqual(gate.update('ok', 1.5), 'ok')
        gate.reset()
        self.assertIsNone(gate.update('ok', 5))
        self.assertEqual(gate.update('ok', 5.5), 'ok')

    def test_os_actions_require_enabled_control(self):
        adapter = FakeInput()
        controller = Controller(adapter)
        self.assertIsNone(controller.trigger('stop', 0))
        self.assertEqual(adapter.actions, [])
        controller.enabled = True
        self.assertIsNotNone(controller.trigger('stop', 1))
        self.assertEqual(adapter.actions, ['desktop'])
        controller.profile = 'Презентация'
        controller.trigger('peace', 2)
        self.assertEqual(adapter.actions[-1], 'next')

    def test_pinch_requires_recent_point_and_mouse_opt_in(self):
        adapter = FakeInput()
        controller = Controller(adapter)
        controller.enabled = True
        controller.trigger('pinch', 0)
        self.assertEqual(adapter.actions, [])
        controller.mouse_enabled = True
        points = np.zeros((21,2))
        points[8] = (320, 240)
        controller.track('point', points, (480,640,3), 0)
        self.assertEqual(adapter.actions, [])
        controller.track('point', points, (480,640,3), .5)
        self.assertEqual(adapter.actions[-1], ('cursor', .5, .5))
        controller.track('pinch', points, (480,640,3), .6)
        controller.trigger('pinch', 1.)
        self.assertEqual(adapter.actions[-1], 'click')
        controller.trigger('pinch', 1.1)
        self.assertEqual(adapter.actions.count('click'), 1)

    def test_hand_loss_cancels_pointer(self):
        adapter = FakeInput()
        controller = Controller(adapter)
        controller.enabled = controller.mouse_enabled = True
        points = np.zeros((21,2))
        controller.track('point', points, (480,640,3), 0)
        controller.track('point', points, (480,640,3), .5)
        controller.track('none', None, (480,640,3), .6)
        controller.trigger('pinch', .9)
        self.assertNotIn('click', adapter.actions)

    def test_video_stream_and_empty_frame(self):
        with detector(video=True) as model:
            empty = np.zeros((480,640,3), np.uint8)
            self.assertEqual(classify_control(detect(model, empty, 0)), 'none')
            gate, events = TemporalGate(), []
            frame = load_sample('victory')
            for i in range(1,16):
                label = classify_control(detect(model, frame, i*40))
                event = gate.update(label, i*.04)
                if event:
                    events.append(event)
            self.assertEqual(events, ['peace'])

    def test_extended_poses_on_real_landmarks(self):
        expected = {'right_hands':'stop', 'ok':'ok', 'victory':'peace',
                    'thumb_up':'thumb_up', 'fist':'fist', 'pointing_up':'point'}
        with detector() as model:
            for key, label in expected.items():
                with self.subTest(key=key):
                    points = detect(model, load_sample(key))
                    self.assertEqual(classify_control(points), label)
                    mirrored = points.copy()
                    mirrored[:,0] = -mirrored[:,0]
                    self.assertEqual(classify_control(mirrored), label)
                    self.assertEqual(classify_control(points*.5), label)
                    if key == 'thumb_up':
                        down = points.copy()
                        down[:,1] = -down[:,1]
                        self.assertEqual(classify_control(down), 'thumb_down')
                    if key == 'pointing_up':
                        pinch = points.copy()
                        pinch[4] = pinch[8]
                        self.assertEqual(classify_control(pinch), 'pinch')


class PhoneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phone = PhoneCamera()
        cls.phone.start(host='127.0.0.1', port=0)
        cls.port = cls.phone.server.server_address[1]
        cls.context = ssl._create_unverified_context()  # Test our ephemeral self-signed cert only.

    @classmethod
    def tearDownClass(cls):
        cls.phone.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPSConnection('127.0.0.1', self.port, context=self.context, timeout=4)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        code, data = response.status, response.read()
        conn.close()
        return code, data

    def test_pairing_page_requires_session_token(self):
        self.assertEqual(self.request('GET', '/')[0], 403)
        self.assertEqual(self.request('GET', '/?token=wrong')[0], 403)
        code, page = self.request('GET', '/?token='+self.phone.token)
        self.assertEqual(code, 200)
        self.assertIn(b'getUserMedia', page)

    def test_frame_is_received_once_and_keeps_timestamp(self):
        before = time.monotonic()
        data = load_sample('victory')
        from gestures import cv2
        jpeg = cv2.imencode('.jpg', data)[1].tobytes()
        self.assertEqual(self.request('POST', '/frame?token='+self.phone.token, jpeg,
                                      {'Content-Type':'image/jpeg'})[0], 204)
        sequence, stamp, frame = self.phone.latest()
        self.assertGreaterEqual(stamp, before)
        self.assertEqual(frame.shape, data.shape)
        self.assertIsNone(self.phone.latest(sequence))

    def test_bad_frame_and_oversize_are_rejected(self):
        path = '/frame?token='+self.phone.token
        self.assertEqual(self.request('POST', path, b'not jpeg', {'Content-Type':'image/jpeg'})[0], 400)
        self.assertEqual(self.request('POST', path, b'x', {'Content-Type':'text/plain'})[0], 415)
        self.assertEqual(self.request('POST', path, headers={'Content-Length':str(MAX_FRAME+1)})[0], 413)
        self.assertEqual(self.request('POST', '/frame?token=wrong', b'x')[0], 403)

    def test_https_upload_to_video_landmarks(self):
        from desktop import Worker
        from gestures import cv2
        original = load_sample('victory')
        h, w = original.shape[:2]
        scale = 1280 / max(h, w)
        frame = cv2.resize(original, (round(w*scale), round(h*scale)))
        data = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 65])[1].tobytes()
        self.assertEqual(self.request('POST', '/frame?token='+self.phone.token, data,
                                      {'Content-Type':'image/jpeg'})[0], 204)
        worker = Worker(self.phone, mirror=False)
        try:
            deadline = time.monotonic()+3
            while time.monotonic() < deadline:
                packet = worker.take()
                if packet:
                    self.assertEqual(packet[0].shape, frame.shape)
                    self.assertEqual(max(packet[0].shape[:2]), 1280)
                    self.assertEqual(packet[2], 'peace')
                    self.assertEqual(len(packet[1]), 21)
                    self.assertLess(time.monotonic()-packet[3], 1.)
                    return
                if worker.error:
                    self.fail(worker.error)
                time.sleep(.02)
            self.fail('No inference packet from HTTPS video source')
        finally:
            worker.close()
            worker.thread.join(timeout=3)


@unittest.skipUnless(sys.platform == 'win32', 'Tk desktop checks on Windows')
class DesktopTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop import App
        self.root = tk.Tk()
        self.root.withdraw()
        self.adapter = FakeInput()
        self.app = App(self.root, adapter=self.adapter)

    def tearDown(self):
        self.app.close()

    def test_arming_requires_video_and_demo_cannot_arm(self):
        app = self.app
        app.toggle_control()
        self.assertFalse(app.controller.enabled)
        app.worker = type('IdleWorker', (), {'close':lambda _: None})()
        app.last_capture = time.monotonic()
        app.demo = True
        app.toggle_control()
        self.assertFalse(app.controller.enabled)
        app.demo = False
        app.toggle_control()
        self.assertTrue(app.controller.enabled)
        app.profile.set('Презентация')
        app.profile_changed()
        self.assertFalse(app.controller.enabled)
        self.assertEqual(self.adapter.actions, [])

    def test_stale_video_disarms_and_source_change_cleans_up(self):
        app = self.app
        app.worker = type('IdleWorker', (), {'close':lambda _:None,
                                           'take':lambda _:None, 'error':''})()
        app.last_capture = time.monotonic()-2
        app.controller.enabled = True
        app.tick()
        self.assertFalse(app.controller.enabled)
        self.assertIn('Нет свежих кадров', app.connection_status.cget('text'))
        releases = self.adapter.releases
        app.tick_once()
        self.assertEqual(self.adapter.releases, releases)
        app.disconnect()
        self.assertIsNone(app.worker)
        self.assertEqual(self.adapter.actions, [])

    def test_phone_source_can_reconnect_on_same_port(self):
        app = self.app
        app.source_kind.set(app.PHONE)
        app.connect()
        self.assertIsNotNone(app.phone)
        old_token = app.phone.token
        app.connect()
        self.assertIsNotNone(app.phone)
        self.assertNotEqual(app.phone.token, old_token)
        self.assertIsNotNone(app.worker)

    def test_primary_address_updates_qr_and_copy_after_reconnect(self):
        from PIL import ImageTk
        from unittest.mock import patch
        app = self.app
        app.addresses = ['https://192.168.1.51:8765/?token=first']
        app.build_pairing()
        self.root.update_idletasks()
        before = ImageTk.getimage(app.qr_image).tobytes()
        with patch.object(self.root, 'clipboard_clear'), patch.object(self.root, 'clipboard_append') as copy:
            app.copy_url()
            copy.assert_called_once_with(app.addresses[0])
        for child in app.phone_panel.winfo_children():
            child.destroy()
        app.addresses = ['https://192.168.2.50:8765/?token=second']
        app.build_pairing()
        self.root.update_idletasks()
        self.assertNotEqual(before, ImageTk.getimage(app.qr_image).tobytes())
        self.assertEqual(app.address_choice.get(), app.addresses[0])
        with patch.object(self.root, 'clipboard_clear'), patch.object(self.root, 'clipboard_append') as copy:
            app.copy_url()
            copy.assert_called_once_with(app.addresses[0])

    def test_pause_and_close_release_input(self):
        before = self.adapter.releases
        self.app.controller.enabled = True
        self.app.disarm()
        self.assertGreater(self.adapter.releases, before)
        before = self.adapter.releases
        self.app.close()
        self.assertGreater(self.adapter.releases, before)

    def test_generated_escape_does_not_pause_gesture_control(self):
        self.app.controller.enabled = True
        self.adapter.last_input_at = time.monotonic()
        self.app.on_escape()
        self.assertTrue(self.app.controller.enabled)
        self.adapter.last_input_at = time.monotonic()-1
        self.app.on_escape()
        self.assertFalse(self.app.controller.enabled)

    def test_ui_loop_continues_after_processing_exception(self):
        from unittest.mock import patch
        self.app.controller.enabled = True
        self.root.after_cancel(self.app.tick_id)
        with patch.object(self.app, 'tick_once', side_effect=RuntimeError('bad frame')):
            with patch.object(self.root, 'after', return_value=None) as schedule:
                self.app.tick()
                schedule.assert_called_once_with(25, self.app.tick)
        self.assertFalse(self.app.controller.enabled)


if __name__ == '__main__':
    unittest.main()
