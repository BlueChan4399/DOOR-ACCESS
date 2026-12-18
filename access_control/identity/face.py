from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from threading import Lock

LOG = logging.getLogger(__name__)

YUNET = "face_detection_yunet_2023mar.onnx"
SFACE = "face_recognition_sface_2021dec.onnx"


class FaceEngine:
    """YuNet landmarks, SFace alignment and embedding, cosine scoring."""

    def __init__(self, models_dir, settings):
        import cv2 as cv
        import numpy as np

        self.np = np
        self.cv = cv
        self.settings = settings
        cv.setNumThreads(settings.get("threads", 2))
        self.size = (settings.get("width", 640), settings.get("height", 480))
        self.detector = cv.FaceDetectorYN.create(
            str(models_dir / YUNET), "", self.size, settings.get("detection_score", 0.85), 0.3, 100,
        )
        self.recognizer = cv.FaceRecognizerSF.create(str(models_dir / SFACE), "")
        self.ids = []
        self.gallery = np.empty((0, 128), dtype=np.float32)

    def feature(self, frame):
        size = (frame.shape[1], frame.shape[0])
        if size != self.size:
            self.detector.setInputSize(size)
            self.size = size
        _, faces = self.detector.detect(frame)
        if faces is None or not len(faces):
            return None, "no_face"
        if len(faces) != 1:
            return None, "multiple"
        if min(faces[0][2:4]) < self.settings.get("min_face_px", 75):
            return None, "too_far"
        aligned = self.recognizer.alignCrop(frame, faces[0])
        vector = self.recognizer.feature(aligned).reshape(-1)
        norm = float(self.np.linalg.norm(vector))
        if vector.size != 128 or not self.np.isfinite(norm) or norm < 1e-6:
            return None, "invalid"
        return (vector / norm).astype("<f4"), "ok"

    def load_gallery(self, rows):
        self.ids = [row["student_id"] for row in rows]
        if rows:
            self.gallery = self.np.stack([self.np.frombuffer(row["vector"], dtype="<f4") for row in rows])
        else:
            self.gallery = self.np.empty((0, 128), dtype=self.np.float32)

    def match(self, feature):
        if not self.ids:
            return None
        scores = {}
        for index, (student, similarity) in enumerate(zip(self.ids, self.gallery @ feature)):
            score = float(similarity)
            if student not in scores or score > scores[student][0]:
                scores[student] = (score, index)
        best = sorted(scores.items(), key=lambda item: item[1][0], reverse=True)
        student, (score, index) = best[0]
        if score < self.settings.get("cosine_threshold", 0.48):
            return None
        if len(best) > 1 and score - best[1][1][0] < self.settings.get("match_margin", 0.05):
            return None
        return student, self.gallery[index].tobytes()


class StableMatch:
    def __init__(self, required):
        self.required = required
        self.candidate = None
        self.frames = 0
        self.last_matched = None
        self.clear_frames = 0
        self.last_frame_at = 0.0
        self.suppressed = False

    def suppress_until_clear(self):
        self.suppressed = True
        self.candidate = None
        self.frames = 0
        self.clear_frames = 0

    def sample(self, match, empty, now):
        if empty:
            self.clear_frames += 1
            if self.clear_frames >= max(3, self.required):
                self.last_matched = None
                self.suppressed = False
        else:
            self.clear_frames = 0
        if self.suppressed or match is None:
            self.candidate, self.frames = None, 0
            return None
        if match != self.candidate or now - self.last_frame_at > 2.5:
            self.candidate, self.frames = match, 0
        self.last_frame_at = now
        self.frames += 1
        if self.frames >= self.required and match != self.last_matched:
            self.last_matched = match
            return match
        return None


@dataclass
class Enrollment:
    student_id: str
    actor: str
    needed: int
    deadline: float
    status: str = "collecting"
    message: str = "请本人站在镜头前，保持单人入镜。"
    last_at: float = 0
    count: int = 0
    samples: list = field(default_factory=list)


class FaceCamera:
    def __init__(self, settings, models_dir, people, state, on_identity):
        self.settings = settings
        self.models_dir = models_dir
        self.people = people
        self.state = state
        self.on_identity = on_identity
        self.lock = Lock()
        self.job = None
        self.online = False
        self._preview = None
        self._preview_at = 0.0

    def preview_frame(self):
        with self.lock:
            if time.monotonic() - self._preview_at < 2:
                return self._preview
        return None

    def start_enrollment(self, student, actor):
        with self.lock:
            if not self.online:
                raise ValueError("摄像头或模型离线，无法录入。")
            if self.job and self.job.status == "collecting":
                raise ValueError("正在为另一位学生采集，请先完成或取消。")
            self.job = Enrollment(student, actor, self.settings.get("enroll_samples", 5), time.monotonic() + 30)
            self.state.notice("正在录入人脸，请稍微转动头部。", seconds=30)

    def cancel(self, student):
        with self.lock:
            if self.job and self.job.student_id == student and self.job.status == "collecting":
                self._finish_enrollment("cancelled", "已取消采集。")

    def status(self, student):
        with self.lock:
            job = self.job
            if job is None or job.student_id != student:
                return None
            return {"status": job.status, "message": job.message, "count": job.count, "needed": job.needed}

    def _finish_enrollment(self, status, message):
        # Keep a progress counter in the status view, without retaining sample vectors.
        self.job.status = status
        self.job.message = message
        self.job.samples.clear()
        if status == "done":
            self.state.notice("人脸录入完成，请先离开镜头。")
        else:
            self.state.notice(message, "warn")

    def _add_sample(self, feature, quality, now):
        job = self.job
        if now >= job.deadline:
            self._finish_enrollment("error", "采集超时，请重新开始。")
            return
        if feature is None:
            job.message = {"no_face": "请看向镜头。", "multiple": "请保持单人入镜。",
                           "too_far": "请靠近到合适距离。"}.get(quality, "请调整光线。")
            return
        if now - job.last_at < 0.6:
            return
        if job.samples:
            first = self.engine.np.frombuffer(job.samples[0], dtype="<f4")
            if float(first @ feature) < 0.55:
                self._finish_enrollment("error", "画面中的人脸变化过大，请本人重新采集。")
                return
        job.last_at = now
        job.samples.append(feature.tobytes())
        job.count += 1
        job.message = "采集中，请轻微转头并保持清晰。"
        if len(job.samples) == job.needed:
            try:
                self.people.replace_face(job.student_id, job.samples, job.actor)
            except Exception:
                LOG.exception("保存人脸特征失败")
                self._finish_enrollment("error", "保存失败，请检查账号和数据库状态。")
            else:
                self._finish_enrollment("done", f"已保存 {job.needed} 组人脸特征。")

    def run(self, stop):
        if not self.settings["enabled"]:
            self.state.device("camera", "off")
            return
        while not stop.is_set():
            try:
                self._capture(stop)
            except Exception as exc:
                LOG.warning("摄像头工作失败：%s", exc)
                with self.lock:
                    self.online = False
                    if self.job and self.job.status == "collecting":
                        self._finish_enrollment("error", "摄像头掉线，采集停止。")
                self.state.device("camera", "error", "检查 RGB 视频设备、权限和 ONNX 模型")
                stop.wait(3)

    def _capture(self, stop):
        engine = self.engine = FaceEngine(self.models_dir, self.settings)
        cv = engine.cv
        capture = cv.VideoCapture(self.settings["device"], cv.CAP_V4L2)
        try:
            if not capture.isOpened():
                raise OSError("无法打开 UVC 摄像头")
            capture.set(cv.CAP_PROP_FOURCC, cv.VideoWriter_fourcc(*"MJPG"))
            capture.set(cv.CAP_PROP_FRAME_WIDTH, engine.size[0])
            capture.set(cv.CAP_PROP_FRAME_HEIGHT, engine.size[1])
            capture.set(cv.CAP_PROP_FPS, self.settings.get("fps", 30))
            capture.set(cv.CAP_PROP_BUFFERSIZE, 1)
            tracker = StableMatch(self.settings.get("steady_frames", 3))
            infer_period = 1 / self.settings.get("infer_fps", 5)
            preview_enabled = self.settings.get("preview_enabled", False)
            preview_at = infer_at = gallery_at = notice_at = 0
            while not stop.is_set():
                ok, frame = capture.read()
                if not ok:
                    raise OSError("UVC 没有返回视频帧")
                now = time.monotonic()
                if preview_enabled and now >= preview_at:
                    preview_at = now + 0.25
                    try:
                        height, width = frame.shape[:2]
                        image = frame
                        if width > 320:
                            image = cv.resize(frame, (320, max(1, height * 320 // width)),
                                              interpolation=cv.INTER_AREA)
                        encoded, jpeg = cv.imencode(".jpg", image, [cv.IMWRITE_JPEG_QUALITY, 75])
                        if encoded:
                            with self.lock:
                                self._preview = jpeg.tobytes()
                                self._preview_at = now
                    except cv.error:
                        LOG.warning("摄像头预览编码失败，本次连接继续进行人脸识别", exc_info=True)
                        preview_enabled = False
                if now < infer_at:
                    continue
                infer_at = now + infer_period
                if now >= gallery_at:
                    engine.load_gallery(self.people.face_vectors())
                    gallery_at = now + 1.0
                feature, quality = engine.feature(frame)
                with self.lock:
                    if not self.online:
                        self.online = True
                        self.state.device("camera", "online")
                    if self.job and self.job.status == "collecting":
                        tracker.suppress_until_clear()
                        self._add_sample(feature, quality, now)
                        continue
                    candidate = engine.match(feature) if feature is not None else None
                    identity = tracker.sample(candidate[0] if candidate else None, quality == "no_face", now)
                    if identity:
                        self.on_identity("face", candidate)
                    elif quality == "multiple" and now >= notice_at and not tracker.suppressed:
                        self.state.notice("请一次只让一人进入镜头。", "warn")
                        notice_at = now + 5
        finally:
            capture.release()
            with self.lock:
                self.online = False
                self._preview = None
                self._preview_at = 0.0
