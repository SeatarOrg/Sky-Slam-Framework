"""Exercise the real HLoc adapter with a single image and an existing reference."""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skyframework.adapters import HlocAdapter
from skyframework.core import Frame


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=30)
    args = parser.parse_args()
    import cv2
    bgr = cv2.imread(str(args.image))
    if bgr is None:
        raise FileNotFoundError(args.image)
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    adapter = HlocAdapter(args.project, args.reference)
    try:
        deadline = time.monotonic() + args.timeout
        sequence = 0
        while time.monotonic() < deadline:
            sequence += 1
            now = time.monotonic()
            pose = adapter.update(Frame(sequence, now, rgb))
            if pose is not None:
                print(f'localized: points={pose.points}, origin={pose.ray.origin}, direction={pose.ray.direction}')
                return
            time.sleep(0.05)
        raise TimeoutError('No pose within timeout; the image may not belong to this reference map')
    finally:
        adapter.close()


if __name__ == '__main__':
    main()
