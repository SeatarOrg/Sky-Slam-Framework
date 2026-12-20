"""In-memory HLoc localization and optical-flow updates for the live viewer."""

from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import math
import os
from pathlib import Path
from threading import Event, Lock
from time import monotonic, perf_counter

import cv2
import h5py
import numpy as np
import pycolmap

from hloc_source import use_project_hloc
from hloc_tracking import MAX_MEDIAN_ERROR, MIN_TRACK_POINTS, track_frame
from run_hloc import CACHE, COLMAP_ROOT
from player_localization import MapGround, PlayerEstimate, PlayerTracker

FUSED = COLMAP_ROOT / 'reconstruction_1_2_loop_dense' / 'fused.ply'
REFERENCE = CACHE / 'reference'


def load_display_cloud(path=FUSED, limit=95_000):
    with Path(path).open('rb') as stream:
        if stream.readline().strip() != b'ply':
            raise ValueError('The selected file is not a PLY point cloud.')
        encoding = None
        count = None
        in_vertices = False
        properties = []
        while True:
            line = stream.readline()
            if not line:
                raise ValueError('Incomplete PLY header.')
            fields = line.split()
            if not fields or fields[0] in (b'comment', b'obj_info'):
                continue
            if fields[0] == b'format':
                encoding = fields[1].decode('ascii')
            elif fields[0] == b'element':
                in_vertices = fields[1] == b'vertex'
                if in_vertices:
                    count = int(fields[2])
                elif count is None and int(fields[2]) > 0:
                    raise ValueError('The vertex data must be the first nonempty PLY element.')
            elif fields[0] == b'property' and in_vertices:
                if fields[1] == b'list':
                    raise ValueError('List-valued vertex properties are not supported.')
                properties.append((fields[1].decode('ascii'), fields[2].decode('ascii')))
            elif fields[0] == b'end_header':
                break
        if count is None or count < 1:
            raise ValueError('The PLY file has no vertex points.')
        types = {
            'char': 'i1', 'int8': 'i1', 'uchar': 'u1', 'uint8': 'u1',
            'short': 'i2', 'int16': 'i2', 'ushort': 'u2', 'uint16': 'u2',
            'int': 'i4', 'int32': 'i4', 'uint': 'u4', 'uint32': 'u4',
            'float': 'f4', 'float32': 'f4', 'double': 'f8', 'float64': 'f8',
        }
        dtype = np.dtype([(name, types[kind]) for kind, name in properties])
        if not {'x', 'y', 'z'}.issubset(dtype.names or ()):
            raise ValueError('The PLY file must contain x, y, and z vertex properties.')
        if encoding == 'ascii':
            vertices = np.loadtxt(stream, dtype=dtype, max_rows=count, ndmin=1)
        elif encoding in ('binary_little_endian', 'binary_big_endian'):
            offset = stream.tell()
            if os.fstat(stream.fileno()).st_size - offset < count * dtype.itemsize:
                raise ValueError('Incomplete PLY vertex data.')
            byte_order = '<' if encoding == 'binary_little_endian' else '>'
            vertices = np.memmap(stream, dtype=dtype.newbyteorder(byte_order), mode='r',
                                 offset=offset, shape=(count,))
        else:
            raise ValueError(f'Unsupported PLY encoding: {encoding}')
        if len(vertices) != count:
            raise ValueError('Incomplete PLY vertex data.')
        rng = np.random.default_rng(0)
        sample = vertices[rng.choice(count, min(count, limit), replace=False)]
    xyz = np.column_stack([sample[name] for name in ('x', 'y', 'z')])
    colors = ('red', 'green', 'blue')
    if not set(colors).issubset(dtype.names):
        colors = ('r', 'g', 'b')
    if set(colors).issubset(dtype.names):
        rgb = np.column_stack([sample[name] for name in colors])
        rgb = np.nan_to_num(rgb, nan=0)
        if np.issubdtype(rgb.dtype, np.floating) and np.nanmax(rgb) <= 1.0:
            rgb = rgb * 255
    else:
        rgb = np.full((len(sample), 3), 180, dtype=np.uint8)
    finite = np.all(np.isfinite(xyz), axis=1)
    if not np.any(finite):
        raise ValueError('The PLY file has no finite point coordinates.')
    return xyz[finite], np.clip(rgb[finite], 0, 255).astype(np.uint8)


@dataclass
class Estimate:
    pose: object
    camera: object
    pixels: np.ndarray
    landmarks: np.ndarray
    player: PlayerEstimate | None = None

    def advance(self, previous, current, *, diagnostics=None):
        result = track_frame(previous, current, self.pixels, self.landmarks, self.camera,
                             diagnostics=diagnostics)
        if result is None:
            return None
        pixels, landmarks, pose = result
        return Estimate(pose, self.camera, pixels, landmarks)


class Localizer:
    def __init__(self, reference=REFERENCE):
        self.reference = Path(reference)
        for path in (self.reference / 'model' / 'images.bin', self.reference / 'netvlad.h5', self.reference / 'superpoint.h5',
                     CACHE / 'torch' / 'hub' / 'netvlad' / 'VGG16-NetVLAD-Pitts30K.mat',
                     CACHE / 'torch' / 'hub' / 'checkpoints' / 'superpoint_lightglue_v0-1_arxiv.pth'):
            if not path.is_file():
                raise FileNotFoundError(path)
        import torch
        use_project_hloc()
        from hloc.extractors.netvlad import NetVLAD
        from hloc.extractors.superpoint import SuperPoint
        from lightglue import LightGlue

        self.torch = torch
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        torch.set_num_threads(min(4, os.cpu_count() or 1))
        self.model = pycolmap.Reconstruction(self.reference / 'model')
        self.camera = next(iter(self.model.cameras.values()))
        self.images = {self.model.images[i].name: self.model.images[i] for i in self.model.reg_image_ids()}
        self.netvlad = NetVLAD({}).eval().to(self.device)
        profile = os.environ.get('HLOC_LIVE_PROFILE', 'auto')
        if profile not in ('auto', 'baseline', 'dense'):
            raise ValueError('HLOC_LIVE_PROFILE must be auto, baseline or dense')
        self.dense = self.device == 'cuda' and profile != 'baseline'
        detector = ({'nms_radius': 2, 'max_keypoints': 3072, 'keypoint_threshold': 0.002}
                    if self.dense else {'nms_radius': 3, 'max_keypoints': 1536})
        self.superpoint = SuperPoint(detector).eval().to(self.device)
        self.lightglue = LightGlue(features='superpoint', mp=self.dense).eval().to(self.device)
        with h5py.File(self.reference / 'netvlad.h5', 'r') as store:
            # HDF5 root keys may be directories; model names are full relative paths.
            self.names = sorted(self.images)
            self.descriptors = self.tensor(np.stack([store[name]['global_descriptor'][()] for name in self.names]))
        self.centers = np.stack([self.images[name].projection_center() for name in self.names])
        self.local_refresh = os.environ.get('HLOC_LOCAL_REFRESH', '1') != '0'
        if self.local_refresh:
            self.directions = np.stack([self.images[name].cam_from_world().rotation.matrix()[2]
                                        for name in self.names])
        self.ground = MapGround([point.xyz for point in self.model.points3D.values()])

        self.recent_ranks = ()
        self.recent_at = -np.inf
        self.reference_tensors = OrderedDict()
        self.cache_bytes = 0

    def tensor(self, value):
        return self.torch.as_tensor(value, device=self.device, dtype=self.torch.float32)

    def local_views(self, anchor, predicted=None):
        """Rank nearby reference views on the matching worker, without running NetVLAD."""
        center = anchor.pose.inverse().translation
        forward = anchor.pose.rotation.matrix()[2]
        distance2 = np.sum((self.centers - center) ** 2, axis=1)
        facing = self.directions @ forward
        nearby = np.flatnonzero((facing > 0) & np.isfinite(distance2))
        if not len(nearby):
            return ()
        # A camera displacement matters more when looking at close landmarks.
        # Scale translation by scene depth so maps need no fixed distance unit.
        depth = (anchor.landmarks - center) @ forward
        depth = depth[np.isfinite(depth) & (depth > 0)]
        if not len(depth):
            return ()
        nearby = nearby[np.argsort(distance2[nearby])[:40]]
        score = distance2[nearby] / np.median(depth)**2 + 2 * (1 - facing[nearby])
        ranked = nearby[np.argsort(score)].tolist()
        # Keep the best current view. Use only the second slot to look ahead.
        if predicted is not None and len(ranked) > 1:
            other = nearby[nearby != ranked[0]]
            future = self.directions[other] @ predicted
            cost = distance2[other] / np.median(depth)**2 + 2 * (1 - future)
            return ranked[0], int(other[np.argmin(cost)])
        # Include a recently verified view when it still fits the current area.
        if monotonic() - self.recent_at < 2.0:
            for rank in self.recent_ranks:
                if rank in ranked[1:]:
                    return ranked[0], rank
        return tuple(ranked[:2])

    LOCAL_REPLAY_POINTS = 320

    @classmethod
    def local_replay_estimate(cls, estimate):
        # Replaying hundreds of redundant observations can take longer than
        # matching them. Preserve the full validated pose and coverage hull.
        budget = cls.LOCAL_REPLAY_POINTS
        if len(estimate.pixels) <= budget:
            return estimate
        hull = cv2.convexHull(estimate.pixels, returnPoints=False).ravel()
        if len(hull) >= budget:
            return estimate
        # estimate() orders correspondences by reprojection error. Keep the
        # best one in each 80 px cell, then fill unused slots in error order.
        cells = np.floor(estimate.pixels / 80).astype(np.int32)
        _, first = np.unique(cells, axis=0, return_index=True)
        priority = np.full(len(estimate.pixels), 2, dtype=np.uint8)
        priority[first] = 1
        priority[hull] = 0
        keep = np.argsort(priority, kind='stable')[:budget]
        return Estimate(estimate.pose, estimate.camera, estimate.pixels[keep], estimate.landmarks[keep])

    def locate(self, rgb, center=None, cancelled=None, *, recovery=None, diagnostics=None,
               local_anchor=None, predicted=None):
        if cancelled is not None and cancelled.is_set():
            return None
        with self.torch.inference_mode():
            estimate = self._locate(rgb, center, cancelled, recovery, diagnostics, local_anchor, predicted)
        if diagnostics is not None:
            if cancelled is not None and cancelled.is_set():
                diagnostics['status'] = 'cancelled'
            elif estimate is not None:
                diagnostics['status'] = 'matched'
                diagnostics['selected_ratio'] = float(estimate.camera.params[0] / self.camera.params[0])
            elif 'status' not in diagnostics:
                diagnostics['status'] = 'few_keypoints' if diagnostics.get('keypoints', 0) < 40 else 'rejected'
        return estimate

    def retrieve(self, rgb, center):
        small = cv2.resize(rgb, (640, 360), interpolation=cv2.INTER_AREA)
        descriptor = self.netvlad({'image': self.tensor(small).permute(2, 0, 1)[None] / 255})['global_descriptor'][0]
        scores = self.descriptors @ descriptor
        global_candidates = scores.topk(min(20, len(self.names))).indices.cpu().tolist()
        nearby_candidates = []
        if center is not None:
            distances = np.sum((self.centers - center) ** 2, axis=1)
            nearest = np.argsort(distances)[:40]
            strongest = scores[nearest.tolist()].topk(min(5, len(nearest))).indices.cpu().numpy()
            nearby_candidates = nearest[strongest].tolist()
        return nearby_candidates, global_candidates

    def _locate(self, rgb, center, cancelled, recovery, diagnostics=None, local_anchor=None, predicted=None):
        # On the first attempt after loss, reuse recent views, not their old pose.
        # If this cheap probe misses, the session performs full retrieval on a new frame.
        probe = recovery == 'probe' and bool(self.recent_ranks) and monotonic() - self.recent_at < 2.0
        local = local_anchor is not None and recovery is None
        if local:
            ranks = self.local_views(local_anchor, predicted)
            if diagnostics is not None:
                diagnostics.update(search='local', references=[self.names[i] for i in ranks], attempts=[])
            if not ranks:
                if diagnostics is not None:
                    diagnostics['status'] = 'no_local_views'
                return None
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        if probe or local or not self.dense:
            gray = cv2.resize(gray, (960, 540), interpolation=cv2.INTER_AREA)
        with self.torch.autocast(device_type=self.device, enabled=self.dense):
            features = self.superpoint({'image': self.tensor(gray)[None, None] / 255})
        scale = self.tensor([1280 / gray.shape[1], 720 / gray.shape[0]])
        keypoints = features['keypoints'][0]
        descriptors = features['descriptors'][0].T
        if local and len(keypoints) > 1024:
            # Bound the local LightGlue query only. Full retrieval and loss
            # recovery still see every detection from their original profile.
            keep = features['scores'][0].topk(1024).indices
            keypoints, descriptors = keypoints[keep], descriptors[keep]
        xy = (keypoints[None] + 0.5) * scale - 0.5
        query = {'keypoints': xy, 'descriptors': descriptors[None],
                 'image_size': self.tensor([[1280, 720]])}
        xy = xy[0].cpu().numpy().astype(np.float64) + 0.5
        if diagnostics is not None:
            diagnostics.update(reference_px=float(self.camera.params[0]), keypoints=len(xy),
                               search='local' if local else 'probe' if probe else 'global', attempts=[])
        if len(xy) < 40:
            return None

        if cancelled is not None and cancelled.is_set():
            return None
        if local:
            groups = (ranks,)
        elif probe:
            groups = (self.recent_ranks,)
        else:
            groups = self.retrieve(rgb, center)
        checkpoints = (1, 3, 5, 10, 20) if self.dense else (1, 2, 5, 10, 20)
        target = 220 if self.dense else 120
        stop_after = 3 if self.dense else 5
        with h5py.File(self.reference / 'superpoint.h5', 'r') as store:
            matched_references = {}
            for candidates in groups:
                matches = {}
                best = None
                for index, rank in enumerate(candidates, 1):
                    if cancelled is not None and cancelled.is_set():
                        return None
                    if rank not in matched_references:
                        matched_references[rank] = self.match_reference(store[self.names[rank]], self.images[self.names[rank]], query)
                    for key, score in matched_references[rank].items():
                        matches[key] = max(matches.get(key, 0.0), score)
                    if index in checkpoints or (recovery and index == 2) or index == len(candidates):
                        attempt = None
                        if diagnostics is not None:
                            attempt = {'references': index}
                            diagnostics['attempts'].append(attempt)
                        estimate = self.estimate(xy, matches, attempt)
                        if not self.dense and not local:
                            best = estimate
                        elif estimate is not None and (best is None or len(estimate.pixels) > len(best.pixels)):
                            best = estimate
                        if best is not None:
                            if local:
                                # Try the second view if the first would already shrink the
                                # tracked set before replay. Keep the stronger verified pose.
                                ready = len(best.pixels) >= min(len(local_anchor.pixels), self.LOCAL_REPLAY_POINTS)
                            else:
                                coverage = cv2.contourArea(cv2.convexHull(best.pixels))
                                ready = recovery or index >= stop_after or (len(best.pixels) >= target and coverage >= 45_000)
                            if ready or index == len(candidates):
                                if cancelled is not None and cancelled.is_set():
                                    return None
                                used = candidates[:index]
                                self.recent_ranks = tuple(sorted(used, key=lambda r: len(matched_references[r]), reverse=True)[:2])
                                self.recent_at = monotonic()
                                return self.local_replay_estimate(best) if local else best
        return None

    def match_reference(self, ref, image, query):
        # Per-map LRU: repeated nearby views need neither HDF5 reads nor a new
        # host-to-device transfer. Never preload the map onto a laptop GPU.
        key = image.image_id
        reference = self.reference_tensors.get(key)
        if reference is None:
            reference = {'keypoints': self.tensor(ref['keypoints'][()])[None],
                         'descriptors': self.tensor(ref['descriptors'][()].T)[None],
                         'image_size': self.tensor(ref['image_size'][()])[None]}
            if self.device == 'cuda':
                size = sum(t.numel() * t.element_size() for t in reference.values())
                limit = 32 << 20
                if size <= limit:
                    while self.cache_bytes + size > limit:
                        _, old = self.reference_tensors.popitem(last=False)
                        self.cache_bytes -= sum(t.numel() * t.element_size() for t in old.values())
                    self.reference_tensors[key] = reference
                    self.cache_bytes += size
        else:
            self.reference_tensors.move_to_end(key)
        pred = self.lightglue({'image0': query, 'image1': reference})
        matches = {}
        for (pixel, feature), score in zip(pred['matches'][0].cpu().numpy(), pred['scores'][0].cpu().numpy()):
            point = image.point2D(int(feature))
            if point.has_point3D():
                key = (int(pixel), point.point3D_id)
                matches[key] = max(matches.get(key, 0.0), float(score))
        return matches

    def estimate(self, xy, matches, attempt=None):
        if attempt is not None:
            attempt.update(matches=len(matches), reason='few_matches')
        if len(matches) < 40:
            return None
        ordered = sorted(matches, key=matches.get, reverse=True)
        pixels, ids = map(np.array, zip(*ordered))
        points = np.array([self.model.points3D[int(point)].xyz for point in ids])
        camera = pycolmap.Camera(self.camera.todict())
        result = pycolmap.estimate_and_refine_absolute_pose(
            xy[pixels], points, camera,
            estimation_options={'ransac': {'max_error': 8.0, 'max_num_trials': 1000}},
            refinement_options={'refine_focal_length': True},
        )
        if result is None:
            if attempt is not None:
                attempt['reason'] = 'pose_failed'
            return None
        focal = float(camera.params[0])
        ratio = focal / self.camera.params[0]
        in_range = 0.8 <= ratio <= 1.2
        if attempt is not None:
            attempt.update(focal_px=focal if np.isfinite(focal) else None,
                           ratio=float(ratio) if np.isfinite(ratio) else None,
                           inliers=int(np.count_nonzero(result['inlier_mask'])),
                           reason='focal_out_of_range')
        # Only observation needs the quality metrics for rejected focal lengths.
        if not in_range and (attempt is None or not np.isfinite(ratio) or ratio <= 0):
            return None
        pose = result['cam_from_world']
        in_camera = pose * points
        errors = np.linalg.norm(camera.img_from_cam(in_camera) - xy[pixels], axis=1)
        errors[(in_camera[:, 2] <= 0) | ~np.asarray(result['inlier_mask']).ravel()] = np.inf
        keep_pixels, keep_ids, keep = set(), set(), []
        for row in np.argsort(errors):
            if not errors[row] <= 4.0:
                break
            pixel, point = pixels[row], ids[row]
            if pixel not in keep_pixels and point not in keep_ids:
                keep_pixels.add(pixel)
                keep_ids.add(point)
                keep.append(row)
        if len(keep) < 40 and attempt is None:
            return None
        matched_xy = xy[pixels[keep]]
        median = float(np.median(errors[keep])) if keep else None
        area = cv2.contourArea(cv2.convexHull(matched_xy.astype(np.float32))) if len(keep) >= 3 else 0.0
        if len(keep) < 40:
            quality = 'few_unique_inliers'
        elif median > 2.5:
            quality = 'reprojection_error'
        elif area < 6000:
            quality = 'small_coverage'
        else:
            quality = 'passed'
        if attempt is not None:
            attempt.update(unique_inliers=len(keep), median_error_px=median, coverage_px2=area,
                           quality=quality, reason=quality if in_range else 'focal_out_of_range')
        if not in_range or quality != 'passed':
            return None
        return Estimate(pose, camera, (matched_xy - 0.5).astype(np.float32), points[keep])


def merge_local_points(candidate, active):
    """Keep the independently accepted pose. Only carry over live inliers
    whose measured pixels agree with that pose and its current intrinsics."""
    space = Localizer.LOCAL_REPLAY_POINTS - len(candidate.pixels)
    if space <= 0 or (active.camera.width, active.camera.height) != (candidate.camera.width, candidate.camera.height):
        return candidate
    camera = candidate.camera
    xyz = candidate.pose * active.landmarks
    xy = active.pixels + 0.5
    valid = (np.isfinite(xyz).all(axis=1) & (xyz[:, 2] > 0)
             & ((xy >= 0) & (xy < [camera.width, camera.height])).all(axis=1))
    indices = np.flatnonzero(valid)
    if not len(indices):
        return candidate
    errors = np.linalg.norm(camera.img_from_cam(xyz[indices]) - xy[indices], axis=1)
    # Both sets index the same immutable COLMAP reconstruction. Flow changes
    # pixel measurements only, so the original XYZ is an exact identity key.
    known = set(map(tuple, candidate.landmarks))
    occupied = set(map(tuple, np.floor(candidate.pixels / 2).astype(np.int32)))
    cells = np.floor(active.pixels[indices] / 2).astype(np.int32)
    keep = []
    for k in np.argsort(errors):
        if not errors[k] <= MAX_MEDIAN_ERROR:
            break
        i = indices[k]
        point, cell = tuple(active.landmarks[i]), tuple(cells[k])
        if point in known or cell in occupied:
            continue
        known.add(point)
        occupied.add(cell)
        keep.append(i)
        if len(keep) == space:
            break
    if not keep:
        return candidate
    return Estimate(candidate.pose, camera, np.concatenate((candidate.pixels, active.pixels[keep])),
                    np.concatenate((candidate.landmarks, active.landmarks[keep])))


class PointLifetime:
    """Forecast time to the flow floor using only completed live steps."""

    def __init__(self):
        self.takeover = .172  # initial local P50, seconds including replay
        self.reset()

    def reset(self):
        self.at = None
        self.steps = deque(maxlen=8)
        self.predicted = None

    def observe(self, at, before, after):
        self.predicted = None
        dt = at - self.at if self.at is not None else 0.
        self.at = at
        if before is None or after is None or not 0 < dt <= .25:
            self.steps.clear()
            return
        # Compare before takeover, so adding points never looks like negative loss.
        decay = max(0., math.log(len(before.pixels) / len(after.pixels)))
        turn = 0.
        if isinstance(before, Estimate) and isinstance(after, Estimate):
            trace = float(np.sum(before.pose.rotation.matrix() * after.pose.rotation.matrix()))
            turn = math.degrees(math.acos(min(1., max(-1., (trace - 1.) / 2.))))
            forward = after.pose.rotation.matrix()[2]
            delta = forward - before.pose.rotation.matrix()[2]
            speed = float(np.linalg.norm(delta)) / dt
            if speed > math.radians(45):
                # Extrapolate optical-axis motion, not roll or a map takeover correction.
                look = forward + delta * (min(.10 * speed, .25) / (speed * dt))
                self.predicted = look / np.linalg.norm(look)
        self.steps.append((at, dt, decay, turn))
        while self.steps[0][0] <= at - .10:
            self.steps.popleft()

    def predict(self, count, path):
        # Exponential attrition. The last window run measured ~12% loss per
        # 33 ms at 2.5 degrees/frame and ~22% at 100+ counts/100 ms.
        duration = sum(step[1] for step in self.steps)
        visual = turn = 0.
        if duration:
            visual = sum(step[2] for step in self.steps) / duration
            turn = .05 * sum(step[3] for step in self.steps) / duration
        mouse = .08 * min(path, 200.) if path is not None and math.isfinite(path) and path > 0 else 0.
        rate, signal = max(((visual, 'flow'), (turn, 'turn'), (mouse, 'mouse')), key=lambda pair: pair[0])
        lifetime = max(0., math.log(count / MIN_TRACK_POINTS)) / rate if rate else None
        # Leave one capture period for dispatch. Don't queue a second match.
        lead = self.takeover + (min(.067, duration / len(self.steps)) if duration else .033)
        return lifetime, lead, signal if rate else None


class TrackingSession:
    """A single background map match in flight, with flow replay to the current frame."""

    def __init__(self, executor: ThreadPoolExecutor, ground=None):
        self.executor = executor
        self.zoom_log = None
        self.trace = None
        self.player_tracker = PlayerTracker(ground)
        self.pending = None
        self.cancelled = None
        self.replay = None
        self.history = deque(maxlen=56)
        self.history_lock = Lock()
        self.sequence = 0
        self.active = None
        self.previous = None
        self.last_pose = None
        self.last_attempt = -np.inf
        self.probe_on_loss = False
        self.local_outstanding = False
        self.adaptive = os.environ.get('HLOC_ADAPTIVE_REFRESH', '1') != '0'
        self.merge_points = os.environ.get('HLOC_MERGE_POINTS', '1') != '0'
        self.motion_recovery = os.environ.get('HLOC_MOTION_RECOVERY', '1') != '0'
        self.fast_turn = False
        self.recovering = False
        self.stale_retries = 0
        self.lifetime = PointLifetime()
        self.forecast = None
        self.position_fix_request = None
        self.position_fix_id = None

    def begin_player_calibration(self, request_id):
        self.player_tracker.begin_calibration(request_id)

    def cancel_player_calibration(self, request_id):
        self.player_tracker.cancel_calibration(request_id)

    def begin_player_movement_calibration(self, request_id):
        return self.player_tracker.begin_movement_calibration(request_id)

    def complete_player_movement_calibration(self, request_id):
        return self.player_tracker.complete_movement_calibration(request_id)

    def cancel_player_movement_calibration(self, request_id):
        return self.player_tracker.cancel_movement_calibration(request_id)

    def request_player_position(self, request_id, not_before):
        self.cancel_match()
        self.position_fix_request = (request_id, not_before)
        self.position_fix_id = None

    def cancel_player_position(self, request_id):
        if self.position_fix_request is not None and self.position_fix_request[0] == request_id:
            self.cancel_match()
            self.position_fix_request = None

    def _advance(self, estimate, previous, current, stage, sequence):
        if self.trace is None:
            return estimate.advance(previous, current)
        metrics = {}
        started = perf_counter()
        result = estimate.advance(previous, current, diagnostics=metrics)
        self.trace('flow', sequence, stage=stage, elapsed_ms=(perf_counter() - started) * 1000,
                   **metrics)
        return result

    def _check_recovery(self, path, now):
        # Hysteresis on a full 100 ms input window. Missing input is not a stop.
        was_fast = self.fast_turn
        valid = path is not None and math.isfinite(path) and path >= 0
        self.fast_turn = valid and path >= (35 if was_fast else 200)
        if not self.recovering or self.pending is None or self.pending.done() or self.cancelled.is_set():
            return
        if valid and was_fast and not self.fast_turn:
            self.cancel_match('mouse_stop')
        elif self.fast_turn and now - self.last_attempt >= .30 and self.stale_retries < 2:
            # Let a full search finish even during a sustained turn.
            self.stale_retries += 1
            self.cancel_match('stale_turn')

    def update(self, frame, localizer, timestamp=None, *, capture_sequence=None, mouse_path_100ms=None):
        if self.player_tracker.ground is None and isinstance(getattr(localizer, 'ground', None), MapGround):
            self.player_tracker.ground = localizer.ground
        self.sequence += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
        gray = cv2.resize(gray, (640, 360), interpolation=cv2.INTER_AREA)
        with self.history_lock:
            self.history.append((self.sequence, gray))
        local = getattr(localizer, 'local_refresh', False) is True
        before = self.active
        if self.active is not None:
            self.active = self._advance(self.active, self.previous, gray, 'live', self.sequence)
            if self.active is None:
                self.probe_on_loss = True
                self.last_attempt = -np.inf
                # A ready refresh can still rescue this frame. Stop a running
                # pre-loss refresh at its next checkpoint rather than queueing.
                if self.pending is not None and not self.pending.done():
                    self.cancel_match()

        if local and self.adaptive:
            self.lifetime.observe(timestamp if timestamp is not None else monotonic(), before, self.active)
        if self.pending is not None and self.pending.done():
            pending, cancelled = self.pending, self.cancelled
            self.pending = None
            self.cancelled = None
            if not cancelled.is_set():
                self.replay = pending.result()
        if self.replay is not None:
            self.advance_match()

        now = monotonic()
        if self.active is not None:
            self.last_pose = self.active.pose
            self.stale_retries = 0
        if self.motion_recovery:
            self._check_recovery(mouse_path_100ms, now)
        point_count = len(self.active.pixels) if self.active is not None else 0
        if self.active is None:
            interval = 0.0 if self.last_pose is not None else 0.20
        elif point_count < 160:
            interval = 0.20
        elif point_count < 240:
            interval = 0.30
        else:
            interval = 0.40
        fix = self.position_fix_request
        frame_time = timestamp if timestamp is not None else now
        eligible = fix is None or frame_time >= fix[1]
        # An outstanding local request can only reach this branch after a miss,
        # failed replay, expiration or rejection. Retry once on a fresh global frame.
        fallback = self.local_outstanding and self.active is not None and fix is None
        early = False
        self.forecast = None
        if local and self.adaptive and self.active is not None and fix is None:
            life, lead, signal = self.lifetime.predict(point_count, mouse_path_100ms)
            early = life is not None and life <= lead and now - self.last_attempt < interval
            if self.trace is not None:
                self.forecast = dict(lifetime_ms=round(life * 1000, 2) if life is not None else None,
                                     lead_ms=round(lead * 1000, 2), signal=signal,
                                     input_path_100ms=mouse_path_100ms,
                                     busy=self.pending is not None or self.replay is not None)
        if (self.pending is None and self.replay is None and eligible
                and (fallback or early or now - self.last_attempt >= interval)):
            self.last_attempt = now
            sequence = self.sequence
            recovery = None
            if fix is not None:
                recovery = 'global'
            elif self.active is None and self.last_pose is not None:
                recovery = 'probe' if self.probe_on_loss else 'global'
            self.probe_on_loss = False
            cancelled = self.cancelled = Event()
            match = self.match_and_replay
            self.local_outstanding = self.active is not None and fix is None and not fallback and local
            self.recovering = recovery == 'global' and fix is None
            predicted = None
            if self.local_outstanding:
                match = partial(match, local_anchor=self.active)
                if self.motion_recovery and self.adaptive:
                    predicted = self.lifetime.predicted
                    if predicted is not None:
                        match = partial(match, predicted=predicted)
            if self.trace is not None:
                self.trace('request', sequence, frame=capture_sequence, recovery=recovery,
                           tracked_points=point_count, local_fallback=fallback,
                           early=early and self.local_outstanding, lookahead=predicted is not None,
                           **(self.forecast or {}),
                           search='local' if self.local_outstanding else 'global' if recovery != 'probe' else None)
            if self.zoom_log is not None or self.trace is not None:
                diagnostics = dict(frame=capture_sequence, timestamp=frame_time, recovery=recovery,
                                   tracked_points=point_count, request_id=sequence, local_fallback=fallback)
                if self.local_outstanding:
                    diagnostics['search'] = 'local'
                match = partial(match, diagnostics=diagnostics)
            self.pending = self.executor.submit(match, localizer, frame, sequence, gray, cancelled, recovery)
        self.previous = gray
        return self._update_player(self.active, timestamp)

    def _update_player(self, estimate, timestamp):
        try:
            player = self.player_tracker.update_estimate(estimate, timestamp)
        except ValueError as exc:
            self.player_tracker.update_estimate(None)
            self.player_tracker.error = str(exc)
            player = None
        if estimate is not None:
            estimate.player = player
        return estimate

    def match_and_replay(self, localizer, frame, sequence, previous, cancelled, recovery, *,
                         diagnostics=None, local_anchor=None, predicted=None):
        options = {}
        if local_anchor is not None:
            options['local_anchor'] = local_anchor
            if predicted is not None:
                options['predicted'] = predicted
        if diagnostics is not None:
            options['diagnostics'] = diagnostics
        estimate = localizer.locate(frame, cancelled=cancelled, recovery=recovery, **options)
        if diagnostics is not None:
            if self.trace is not None:
                self.trace('match', sequence, status=diagnostics.get('status', 'cancelled' if cancelled.is_set()
                                                                   else 'matched' if estimate is not None else 'rejected'),
                           search=diagnostics.get('search'), keypoints=diagnostics.get('keypoints'),
                           points=len(estimate.pixels) if estimate is not None else 0)
            if self.zoom_log is not None and (not cancelled.is_set() or diagnostics.get('attempts')):
                self.zoom_log(diagnostics)
        while estimate is not None and not cancelled.is_set():
            with self.history_lock:
                # 匹配结果属于请求帧；历史断开后不能把它当作当前帧的位姿。
                if not self.history or sequence < self.history[0][0]:
                    if self.trace is not None:
                        self.trace('expired', sequence, stage='background',
                                   oldest=self.history[0][0] if self.history else None)
                    return None
                remaining = [(number, image) for number, image in self.history if number > sequence]
            if not remaining:
                if self.trace is not None:
                    self.trace('caught_up', sequence)
                return sequence, estimate
            for sequence, current in remaining:
                if cancelled.is_set():
                    return None
                estimate = self._advance(estimate, previous, current, 'background', sequence)
                if estimate is None:
                    return None
                previous = current
        return None

    def advance_match(self):
        sequence, estimate = self.replay
        self.replay = None
        oldest = self.history[0][0]
        if sequence < oldest:
            if self.trace is not None:
                self.trace('expired', sequence, stage='foreground', oldest=oldest)
            return
        # The worker catches up with the buffered frames. Finish the short
        # gap between its last frame and the one currently on screen.
        deadline = monotonic() + 0.008
        while sequence < self.sequence:
            previous = self.history[sequence - oldest][1]
            current = self.history[sequence - oldest + 1][1]
            estimate = self._advance(estimate, previous, current, 'foreground', sequence + 1)
            if estimate is None:
                return
            sequence += 1
            if sequence < self.sequence and monotonic() >= deadline:
                self.replay = sequence, estimate
                if self.trace is not None:
                    self.trace('deferred', sequence, target=self.sequence)
                return
        # A refresh is useful precisely when optical flow has lost landmarks.
        # Require a valid, well-spread estimate, but allow it to contain fewer
        # points than the stale track so that it can replenish the set later.
        fix = self.position_fix_request
        minimum = 40 if fix is not None or self.active is None else max(40, int(0.40 * len(self.active.pixels)))
        accepted = len(estimate.pixels) >= minimum
        candidate_points = len(estimate.pixels)
        if accepted and self.local_outstanding and fix is None:
            if self.merge_points and isinstance(self.active, Estimate) and isinstance(estimate, Estimate):
                estimate = merge_local_points(estimate, self.active)
            elapsed = monotonic() - self.last_attempt
            if 0 < elapsed < 1.:
                self.lifetime.takeover = .8 * self.lifetime.takeover + .2 * elapsed
        if self.trace is not None:
            self.trace('takeover', sequence, accepted=accepted, points=candidate_points,
                       added_points=len(estimate.pixels) - candidate_points,
                       minimum=minimum, active_points=len(self.active.pixels) if self.active is not None else 0)
        if accepted:
            self.local_outstanding = False
            self.active = estimate
            if fix is not None:
                self.position_fix_id = fix[0]
                self.position_fix_request = None

    def cancel_match(self, reason=None):
        self.local_outstanding = False
        self.recovering = False
        if self.trace is not None and (self.replay is not None or
                                       (self.cancelled is not None and not self.cancelled.is_set())):
            self.trace('cancelled', self.sequence, reason=reason,
                       stage='foreground' if self.replay is not None else 'background')
        if self.cancelled is not None:
            self.cancelled.set()
            self.pending.cancel()
        self.replay = None
        self.last_attempt = -np.inf

    def pause(self):
        self.cancel_match()
        self.fast_turn = False
        self.stale_retries = 0
        self.lifetime.reset()
        self.forecast = None
        self.position_fix_request = None
        self.position_fix_id = None
        self.player_tracker.update_estimate(None)
        self.active = None
        self.previous = None
        self.last_pose = None
        self.probe_on_loss = False
        with self.history_lock:
            self.history.clear()
