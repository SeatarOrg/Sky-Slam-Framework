"""Capture a real test-window frame or run YOLO on the saved image."""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def capture_image(path):
    sys.path.insert(0, str(ROOT / 'modules' / 'capture'))
    from capture import Capture, windows
    import cv2
    import numpy as np

    matches = [item for item in windows() if item[1] == 'Sky Video Test Window']
    if len(matches) != 1:
        raise RuntimeError(f'Expected one video test window, found {len(matches)}')
    capture = Capture(matches[0][0])
    frames = []
    deadline = time.monotonic() + 4
    try:
        while time.monotonic() < deadline:
            item = capture.read()
            if item is not None:
                frames.append(item)
            time.sleep(0.03)
    finally:
        capture.close()
    if len(frames) < 2:
        raise RuntimeError(f'Too few captured frames: {len(frames)}')
    image = frames[-1][2]
    difference = np.abs(frames[0][2].astype(np.int16) - image.astype(np.int16)).mean()
    if not cv2.imwrite(str(path), cv2.cvtColor(image, cv2.COLOR_RGB2BGR)):
        raise RuntimeError(f'Could not write image: {path}')
    print(f'capture: frames={len(frames)}, size={image.shape[1]}x{image.shape[0]}, '
          f'mean_pixel_difference={difference:.2f}, image={path}', flush=True)


def detect_image(path):
    import cv2
    from skyframework.adapters import YoloAdapter
    from skyframework.core import Frame

    image = cv2.imread(str(path))
    if image is None:
        raise FileNotFoundError(path)
    start = time.monotonic()
    detector = YoloAdapter(ROOT / 'modules' / 'yolo')
    loaded = time.monotonic()
    detections = detector.detect(Frame(1, loaded, cv2.cvtColor(image, cv2.COLOR_BGR2RGB)))
    print(f'yolo: load={loaded-start:.2f}s, inference={time.monotonic()-loaded:.2f}s, '
          f'detections={detections}', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('capture', 'detect'))
    parser.add_argument('image', type=Path)
    args = parser.parse_args()
    (capture_image if args.mode == 'capture' else detect_image)(args.image)


if __name__ == '__main__':
    main()
