"""只保留框的位置、计时和本次识别的状态。"""
from math import hypot, isfinite


def overlap(a, b):
    x, y, w, h = a
    u, v, s, t = b
    area = max(0, min(x+w, u+s) - max(x, u)) * max(0, min(y+h, v+t) - max(y, v))
    return area / max(1, w*h + s*t - area)


def smooth_boxes(previous, faces):
    boxes = [tuple(map(float, face[:4])) for face in faces]
    pairs = [(overlap(old, box), i, j) for i, old in enumerate(previous)
             for j, box in enumerate(boxes)]
    used_old, used_new = set(), set()
    for score, i, j in sorted(pairs, reverse=True):
        if score < 0.35:
            break
        if i in used_old or j in used_new:
            continue
        used_old.add(i)
        used_new.add(j)
        boxes[j] = tuple(0.4 * a + 0.6 * b for a, b in zip(previous[i], boxes[j]))
    return boxes


def frontal(face, settings):
    left, top, right, bottom, nose, nose_y = map(float, face[4:10])
    span = abs(right - left)
    return (span > 1 and abs(top - bottom) <= span * settings.get("max_eye_tilt", 0.25)
            and abs(nose - (left + right) / 2) <= span * settings.get("max_nose_offset", 0.28)
            and (top + bottom) / 2 < nose_y < (face[11] + face[13]) / 2)


class Tracking:
    def __init__(self, settings):
        self.settings = settings
        self.boxes = []
        self.anchor = None
        self.last = None
        self.result = None
        self.hold_until = self.retry_at = 0
        self.next_sample = 0

    def finish(self, result, now):
        self.result = result
        self.hold_until = now + self.settings.get("result_seconds", 2.0)
        self.retry_at = self.hold_until + self.settings.get("retry_seconds", 1.0)
        self.anchor = None

    def update(self, faces, now):
        if any(not all(isfinite(v) for v in face[:14]) or min(face[2:4]) <= 0 for face in faces):
            raise ValueError("人脸检测数据异常")
        if self.last is not None and now - self.last > max(0.7, 2 / self.settings.get("infer_fps", 5)):
            self.anchor = None
            self.boxes = []
        self.last = now
        if len(faces) == 1 and (not self.boxes or overlap(self.boxes[0], faces[0][:4]) < 0.35):
            self.hold_until = 0
        self.boxes = smooth_boxes(self.boxes, faces)
        if len(faces) != 1:
            self.anchor = None
            if len(faces) > 1:
                return "multiple"
            return "empty"
        face = faces[0]
        if min(face[2:4]) < self.settings.get("min_face_px", 75):
            self.anchor = None
            return "near"
        if not frontal(face, self.settings):
            self.anchor = None
            return "pose"
        box = tuple(map(float, face[:4]))
        if self.anchor is None or overlap(self.anchor, box) < self.settings.get("stable_iou", 0.76):
            self.anchor = box
            self.since = now
            self.next_sample = now + self.settings.get("stable_seconds", 0.8)
            return "still"
        return "checking" if now - self.since >= self.settings.get("stable_seconds", 0.8) else "still"
