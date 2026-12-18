"""Adapters for the existing repositories, loaded in their own Conda environments."""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .core import Frame, Pose


def _project(path: Path) -> None:
    path = Path(path).resolve()
    if not path.is_dir():
        raise FileNotFoundError(path)
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


class YoloWindowCapture:
    """Use the standalone capture module in its own Conda environment."""
    def __init__(self, project: Path, hwnd: int):
        _project(project)
        from capture import Capture
        self.cap = Capture(hwnd)

    def read(self) -> Frame | None:
        result = self.cap.read()
        return Frame(*result) if result is not None else None

    def close(self):
        self.cap.close()


class HlocAdapter:
    def __init__(self, project: Path, reference: Path):
        _project(project)
        from live_hloc import Localizer, TrackingSession
        self.executor = ThreadPoolExecutor(max_workers=1)
        try:
            self.localizer = Localizer(reference)
            self.session = TrackingSession(self.executor, ground=self.localizer.ground)
        except BaseException:
            self.executor.shutdown(wait=True, cancel_futures=True)
            raise

    def begin_player_calibration(self, request_id):
        self.session.begin_player_calibration(request_id)

    def cancel_player_calibration(self, request_id):
        self.session.cancel_player_calibration(request_id)

    def begin_player_movement_calibration(self, request_id):
        return self.session.begin_player_movement_calibration(request_id)

    def complete_player_movement_calibration(self, request_id):
        return self.session.complete_player_movement_calibration(request_id)

    def cancel_player_movement_calibration(self, request_id):
        return self.session.cancel_player_movement_calibration(request_id)

    def request_player_position(self, request_id, not_before):
        self.session.request_player_position(request_id, not_before)

    def cancel_player_position(self, request_id):
        self.session.cancel_player_position(request_id)

    def update(self, frame: Frame, *, mouse_path_100ms=None) -> Pose | None:
        import cv2
        image = frame.image
        height, width = image.shape[:2]
        if abs(width / height / (16 / 9) - 1) > 0.02:
            self.session.pause()
            return None
        image = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
        estimate = self.session.update(image, self.localizer, timestamp=frame.timestamp,
                                       capture_sequence=frame.sequence, mouse_path_100ms=mouse_path_100ms)
        if estimate is None or estimate.player is None:
            return None
        player = estimate.player
        return Pose(frame.sequence, frame.timestamp,
                    player.camera_ray, player.right, len(estimate.pixels), player)

    def close(self):
        self.session.pause()
        self.executor.shutdown(wait=True, cancel_futures=True)


class YoloAdapter:
    def __init__(self, project: Path, backend='openvino'):
        _project(project)
        from detect import Detector, OpenVINODetector
        if backend not in ('cpu', 'openvino'):
            raise ValueError('Unsupported YOLO backend')
        self.detector = OpenVINODetector() if backend == 'openvino' else Detector()

    def detect(self, frame: Frame) -> list[dict]:
        # Framework images are RGB; the existing YOLO detector expects BGR.
        import cv2
        return self.detector.predict(cv2.cvtColor(frame.image, cv2.COLOR_RGB2BGR))
