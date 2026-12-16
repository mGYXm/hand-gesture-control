"""Геометрия одной кисти и фильтр событий."""
from pathlib import Path
import cv2
import mediapipe as mp
import numpy as np

ROOT = Path(__file__).resolve().parent
CONTROL_LABELS = {
    'stop':'Стоп', 'ok':'ОК', 'peace':'Мир', 'other':'Другая поза', 'none':'Нет руки',
    'fist':'Кулак', 'thumb_up':'Большой палец вверх',
    'thumb_down':'Большой палец вниз', 'point':'Указательный палец', 'pinch':'Щипок',
}


def load_sample(key):
    """Load a shared demo/test frame, including paths with Cyrillic characters."""
    data = np.frombuffer((ROOT/'samples'/f'{key}.jpg').read_bytes(), np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def detector(video=False):
    v = mp.tasks.vision
    opts = v.HandLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_buffer=(ROOT/'hand_landmarker.task').read_bytes()),
        running_mode=v.RunningMode.VIDEO if video else v.RunningMode.IMAGE,
        num_hands=1)
    return v.HandLandmarker.create_from_options(opts)


def detect(model, frame, timestamp=None):
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
    result = model.detect(image) if timestamp is None else model.detect_for_video(image, timestamp)
    if not result.hand_landmarks:
        return None
    h, w = frame.shape[:2]
    return np.array([(p.x*w, p.y*h) for p in result.hand_landmarks[0]])


def features(p):
    def dist(i, j):
        return np.linalg.norm(p[i]-p[j])
    size = max(dist(0, 9), 1e-6)
    angles = []
    for i in (5, 9, 13, 17):
        a, b = p[i]-p[i+1], p[i+3]-p[i+1]
        cos = a @ b / max(np.linalg.norm(a)*np.linalg.norm(b), 1e-6)
        angles.append(np.degrees(np.arccos(np.clip(cos, -1, 1))))
    return np.array(angles), dist(4,8)/size, dist(8,12)/size


def classify_control(p):
    """Classify the current eight-pose vocabulary from one set of features."""
    if p is None:
        return 'none'
    angles, pinch, spread = features(p)
    straight = [angle >= 150 and np.linalg.norm(p[i]-p[0]) > np.linalg.norm(p[i-2]-p[0])
                for i, angle in zip((8,12,16,20), angles)]
    if pinch < 0.35 and all(straight[1:]):
        return 'ok'
    if all(straight) and pinch > 0.55:
        return 'stop'
    if straight == [True, True, False, False] and spread > 0.35:
        return 'peace'
    size = max(np.linalg.norm(p[0]-p[9]), 1e-6)
    if pinch < .30 and angles[0] >= 65 and not any(straight[1:]):
        return 'pinch'
    if straight == [True, False, False, False]:
        return 'point'
    if not any(straight):
        # A visible, extended thumb pointing vertically; works for either hand.
        thumb = p[4]-p[2]
        extended = np.linalg.norm(p[4]-p[5])/size > .7
        if extended and abs(thumb[1]) > abs(thumb[0])*1.15 and abs(thumb[1])/size > .4:
            return 'thumb_up' if thumb[1] < 0 else 'thumb_down'
        if np.linalg.norm(p[4]-p[9])/size < 1.05:
            return 'fist'
    return 'other'


class TemporalGate:
    """Wall-clock dwell, one action per pose, neutral rearm and global cooldown."""
    COMMANDS = {'stop', 'ok', 'peace', 'fist', 'thumb_up', 'thumb_down', 'pinch', 'point'}

    def __init__(self, dwell=.45, cooldown=.9, release=.30):
        self.dwell, self.cooldown, self.release = dwell, cooldown, release
        self.reset()

    def reset(self):
        self.label = None
        self.since = 0.
        self.active = None
        self.fired_at = -float('inf')
        self.progress = 0.
        self.neutral_since = None

    def update(self, label, now):
        if label != self.label:
            self.label, self.since = label, now
        duration = max(0., now-self.since)
        self.progress = min(1., duration/self.dwell)
        if label not in self.COMMANDS:
            # A neutral interval can alternate between "none" and "other".
            if self.neutral_since is None:
                self.neutral_since = now
            if now-self.neutral_since >= self.release:
                self.active = None
            return None
        self.neutral_since = None
        if duration >= self.dwell and label != self.active and now-self.fired_at >= self.cooldown:
            self.active, self.fired_at = label, now
            return label
        return None
