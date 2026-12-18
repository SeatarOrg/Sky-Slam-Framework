"""Paced local video input for the live worker protocol."""
import math
import time


class VideoSource:
    def __init__(self, path):
        import cv2
        self.cv2 = cv2
        self.video = cv2.VideoCapture(str(path))
        try:
            self.fps = self.video.get(cv2.CAP_PROP_FPS)
            if not self.video.isOpened() or not math.isfinite(self.fps) or self.fps <= 0:
                raise ValueError(f'无法读取视频或帧率无效：{path}')
            self.first = self._decode()
        except BaseException:
            self.close()
            raise
        self.sequence = 0
        self.playing = False
        self.next_frame = 0.0

    def _decode(self):
        cv2 = self.cv2
        ok, frame = self.video.read()
        if not ok:
            self.video.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.video.read()
        if not ok:
            raise RuntimeError('视频解码失败，无法继续播放。')
        resized = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)

    def start_playback(self):
        # Warmup repeats frame zero. Keep sequence numbers increasing across the boundary.
        self.playing = True
        self.next_frame = 0.0

    def read(self):
        now = time.perf_counter()
        if now < self.next_frame:
            return None
        timestamp = time.monotonic()
        image = self._decode() if self.playing and self.next_frame else self.first
        interval = 1 / self.fps if self.playing else 1 / 30
        self.next_frame = max(now, self.next_frame + interval) if self.next_frame else now + interval
        self.sequence += 1
        return self.sequence, timestamp, image

    def close(self):
        self.video.release()
