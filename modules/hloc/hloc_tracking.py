"""Single-frame optical-flow tracking and pose update shared by the live viewer and the benchmark."""

import cv2
import numpy as np
import pycolmap

MIN_TRACK_POINTS = 24
MAX_MEDIAN_ERROR = 2.5


def track_frame(previous, current, pixels, landmarks, camera, *, diagnostics=None):
    if diagnostics is not None:
        diagnostics['input_points'] = len(pixels)
    bounds = np.array([current.shape[1], current.shape[0]])
    scale = (bounds / [camera.width, camera.height]).astype(np.float32)
    pixels = (pixels + 0.5) * scale - 0.5
    # A live capture can skip a source frame when the localization thread is
    # busy.  A slightly larger pyramid keeps the tracked landmarks alive over
    # that short gap without changing the camera model or map coordinates.
    options = dict(winSize=(31, 31), maxLevel=4)
    moved, forward, _ = cv2.calcOpticalFlowPyrLK(previous, current, pixels, None, **options)
    keep = (forward.ravel() > 0) & np.all((moved >= 0) & (moved < bounds), axis=1)
    count = np.count_nonzero(keep)
    if diagnostics is not None:
        diagnostics['forward_points'] = int(count)
    if count < MIN_TRACK_POINTS:
        if diagnostics is not None:
            diagnostics['reason'] = 'forward'
        return None
    pixels, moved, landmarks = pixels[keep], moved[keep], landmarks[keep]
    back, backward, _ = cv2.calcOpticalFlowPyrLK(current, previous, moved, None, **options)
    # The previous 0.75 px threshold was tuned for nearly static frames.  At
    # normal motion the LK round trip can be a little larger even when the
    # correspondence is correct, so reject only clearly unstable tracks.
    keep = (backward.ravel() > 0) & (np.linalg.norm(back - pixels, axis=1) <= max(1.25, 2.0 * scale.min()))
    count = np.count_nonzero(keep)
    if diagnostics is not None:
        diagnostics['backward_points'] = int(count)
    if count < MIN_TRACK_POINTS:
        if diagnostics is not None:
            diagnostics['reason'] = 'backward'
        return None
    moved, landmarks = (moved[keep] + 0.5) / scale - 0.5, landmarks[keep]
    result = pycolmap.estimate_and_refine_absolute_pose(
        moved.astype(np.float64) + 0.5, landmarks, camera,
        estimation_options={'ransac': {'max_error': 4.0, 'min_num_trials': 30, 'max_num_trials': 300}},
    )
    minimum = max(MIN_TRACK_POINTS, 0.30 * len(moved))
    if diagnostics is not None:
        diagnostics.update(min_inliers=minimum, inliers=int(result['num_inliers']) if result is not None else None)
    if result is None or result['num_inliers'] < minimum:
        if diagnostics is not None:
            diagnostics['reason'] = 'pose_failed' if result is None else 'few_inliers'
        return None
    inliers = np.asarray(result['inlier_mask']).ravel()
    pixels, landmarks = moved[inliers], landmarks[inliers]
    area = cv2.contourArea(cv2.convexHull(pixels))
    minimum_area = 0.0045 * camera.width * camera.height
    if diagnostics is not None:
        diagnostics.update(coverage_px2=float(area), min_coverage_px2=minimum_area)
    if area < minimum_area:
        if diagnostics is not None:
            diagnostics['reason'] = 'small_coverage'
        return None
    pose = result['cam_from_world']
    errors = np.linalg.norm(camera.img_from_cam(pose * landmarks) - (pixels + 0.5), axis=1)
    median = np.median(errors)
    if diagnostics is not None:
        diagnostics['median_error_px'] = float(median) if np.isfinite(median) else None
    if not median <= MAX_MEDIAN_ERROR:
        if diagnostics is not None:
            diagnostics['reason'] = 'reprojection_error'
        return None
    if diagnostics is not None:
        diagnostics.update(reason='passed', output_points=len(pixels))
    return pixels, landmarks, pose
