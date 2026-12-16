import time
from types import SimpleNamespace
import cv2
import unittest
from unittest.mock import patch
from desktop import App, tk, Webcam, Worker
from gestures import load_sample
from test_control import FakeInput


class WebcamTests(unittest.TestCase):
    @patch('desktop.cv2.VideoCapture')
    def test_device_unavailable(self, capture):
        capture.return_value.isOpened.return_value = False
        worker = Worker(Webcam(2))
        worker.thread.join(6)
        self.assertIn('недоступна', worker.error)
        capture.return_value.release.assert_called_once()

    @patch('desktop.cv2.VideoCapture')
    def test_failed_read(self, capture):
        capture.return_value.read.return_value = False, None
        worker = Worker(Webcam(0))
        worker.thread.join(6)
        self.assertIn('Нет кадра', worker.error)
        capture.return_value.release.assert_called_once()

    @patch('desktop.cv2.VideoCapture')
    @patch('desktop.enumerate_cameras')
    def test_camera_to_gesture_and_disconnect(self, devices, capture):
        devices.return_value = [SimpleNamespace(name='USB', path='a', index=0),
                                SimpleNamespace(name='HD Camera', path='b', index=1)]
        capture.return_value.read.return_value = True, load_sample('victory')
        root = tk.Tk()
        root.withdraw()
        app = App(root, adapter=FakeInput())
        try:
            self.assertEqual(app.source_kind.get(), app.WEBCAM)
            capture.assert_not_called()
            self.assertEqual(app.camera_box['values'], ('USB','HD Camera'))
            app.camera_box.current(1)
            app.connect()
            worker = app.worker
            end = time.monotonic()+6
            while not app.last_capture and time.monotonic()<end:
                time.sleep(.025)
                app.tick_once()
            capture.assert_called_once_with(1, cv2.CAP_DSHOW)
            self.assertEqual(app.gesture_text.cget('text'), 'Мир')
            self.assertFalse(app.controller.enabled)
            app.toggle_control()
            self.assertTrue(app.controller.enabled)
            app.source_kind.set(app.DEMO)
            app.select_source()
            self.assertFalse(app.controller.enabled)
            worker.thread.join(2)
            capture.return_value.release.assert_called_once()
        finally:
            app.close()


    @patch('desktop.enumerate_cameras')
    def test_refresh(self, devices):
        root = tk.Tk()
        root.withdraw()
        devices.return_value = []
        app = App(root, adapter=FakeInput())
        try:
            self.assertEqual(str(app.connect_button['state']), 'disabled')
            devices.return_value = [SimpleNamespace(name='USB', path=x, index=i)
                                    for i,x in enumerate(('a','b'))]
            app.refresh_cameras()
            self.assertEqual(app.camera_box['values'], ('USB','USB (2)'))
            self.assertEqual(str(app.connect_button['state']), 'normal')
            devices.return_value = devices.return_value[::-1]
            app.refresh_cameras()
            self.assertEqual(app.camera_box.current(), 1)
        finally:
            app.close()
