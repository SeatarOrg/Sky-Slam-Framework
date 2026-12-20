"""Run a single image through the same GPU detector as the live preview."""
import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from detect import DirectMLDetector


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('image', type=Path)
    ap.add_argument('--output-dir', type=Path, default=Path('runs'))
    ap.add_argument('--conf', type=float, default=0.25)
    ap.add_argument('--iou', type=float, default=0.50)
    args = ap.parse_args()
    if not 0 <= args.conf <= 1 or not 0 <= args.iou <= 1:
        ap.error('conf and iou must be between 0 and 1')
    if not args.image.is_file():
        ap.error(f'Image not found: {args.image}')
    image = cv2.imdecode(np.fromfile(args.image, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        ap.error(f'Cannot decode image: {args.image}')
    detector = DirectMLDetector('sky.onnx', 'auto')
    detections = detector.predict(image, args.conf, args.iou)
    for d in detections:
        x1, y1, x2, y2 = map(round, d['xyxy'])
        cv2.rectangle(image, (x1, y1), (x2, y2), (0, 220, 90), 2)
        cv2.putText(image, f"{d['label']} {d['score']:.2f}", (x1, max(18, y1-4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 90), 2)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    jpg = args.output_dir / (args.image.stem + '_det.jpg')
    report = args.output_dir / (args.image.stem + '_det.json')
    ok, encoded = cv2.imencode('.jpg', image)
    if not ok:
        raise RuntimeError('Could not encode output image')
    encoded.tofile(jpg)
    report.write_text(json.dumps(detections, indent=2), encoding='utf-8')
    print(f'{detector.device_name} | {len(detections)} detections | {jpg} | {report}')


if __name__ == '__main__':
    main()
