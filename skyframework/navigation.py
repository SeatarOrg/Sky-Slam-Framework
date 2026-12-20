"""Calibrate ground movement from measured HLoc player positions."""
from collections import deque
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from statistics import fmean, median

from modules.control.calibration import JITTER, stable_center

from modules.hloc.player_localization.geometry import Vec3, add, dot, horizontal_basis, length, mul, sub, unit

PULSE = 0.24
MAX_NAVIGATION_HOLD = 2.0
MAX_FORWARD_HOLD = 6.0
FORWARD_TOLERANCE = 3.0
APPROACH_DISTANCE = 0.75
DIAGONALS = ('WA', 'WD', 'SA', 'SD')
CALIBRATION_DURATIONS = (0.8, 1.6)
WS_CALIBRATION_KEYS = ('W', 'S', 'W', 'S')
CALIBRATION_SAMPLES = 11
MIN_CALIBRATION_DISPLACEMENT = 0.12
RADIUS = 0.30  # reconstruction units


@dataclass(frozen=True)
class MapTarget:
    position: Vec3
    name: str
    condition: str = 'none'


def first_target(path, cloud):
    return first_target_with_digest(path, cloud)[0]


def first_target_with_digest(path, cloud):
    target, digest = read_destination(path, cloud)
    return target.position, digest


def read_destination(path, cloud):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    with cloud.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if digest != data['cloud_sha256'].lower():
        raise ValueError('Target file and selected cloud have different SHA-256 hashes')
    item = data['targets'][0]
    point = item['position']
    name = item.get('name', '')
    condition = item.get('condition', 'none')
    if not isinstance(name, str) or not name.strip() or condition not in ('none', 'zoom'):
        raise ValueError('目标名称或情况无效')
    if len(point) != 3 or not all(math.isfinite(v) for v in point):
        raise ValueError('Invalid first target position')
    return MapTarget(tuple(point), name.strip(), condition), digest


@dataclass(frozen=True)
class PositionMeasurement:
    position: Vec3
    jitter: float = 0.0
    orbit_revision: int | None = None


def stationary_measurement(points):
    """Estimate position and stationary jitter from a window of HLoc samples."""
    middle = len(points) // 2
    early = points[:middle]
    late = points[middle + 1:]
    early_center = tuple(map(median, zip(*early)))
    late_center = tuple(map(median, zip(*late)))
    drift = math.dist(early_center, late_center)
    residuals = sorted([math.dist(point, early_center) for point in early]
                       + [math.dist(point, late_center) for point in late])
    # One stray pose should neither reject the whole window nor set the noise floor.
    scatter = residuals[-2]
    if drift > 2 * max(JITTER, scatter):
        return None
    center = tuple(map(median, zip(*points)))
    return PositionMeasurement(center, max(scatter, drift))


def measure_movement(key, title, observe, tap, log, progress):
    """Measure one key from fresh positions, extending the hold when needed."""
    for attempt, duration in enumerate(CALIBRATION_DURATIONS):
        detail = ('移动前重新定位玩家' if attempt == 0 else
                  '上次位移接近定位抖动，正在重新取样并延长按键')
        progress(title, detail)
        velocity, minimum_speed = _measure_movement_once(key, title, observe, tap, log, progress, duration)
        if length(velocity) > minimum_speed:
            return velocity
    raise RuntimeError(f'{key} 位移未超过校准所需幅度。'
                       '请确认该方向有足够空间，并在画面稳定后重试。')


def _measure_movement_once(key, title, observe, tap, log, progress, duration=CALIBRATION_DURATIONS[0],
                           *, observe_before=None):
    """Measure one fixed-duration pulse and return its minimum measurable speed."""
    observation = (observe_before or observe)()
    before = observation if isinstance(observation, PositionMeasurement) else PositionMeasurement(observation)
    progress(title, f'按住 {key} {duration:.1f} 秒')
    held = tap(key, duration)
    if not math.isfinite(held) or held <= 0:
        raise RuntimeError(f'{key} 校准未取得有效按键时长')
    progress(title, '已松键，等待角色站稳后重新定位玩家')
    observation = observe()
    after = observation if isinstance(observation, PositionMeasurement) else PositionMeasurement(observation)
    delta = sub(after.position, before.position)
    displacement = length(delta)
    minimum = max(MIN_CALIBRATION_DISPLACEMENT, 3 * max(before.jitter, after.jitter))
    log(f'[nav] calibration {key} {held:.3f}s before={before.position} after={after.position} '
        f'delta={delta} displacement={displacement:.3f} required>{minimum:.3f} '
        f'jitter_before={before.jitter:.3f} jitter_after={after.jitter:.3f}')
    return mul(delta, 1 / held), minimum / held


def calibrate_movement(observe, tap, log=print, *, progress=lambda title, detail: None,
                       ground_up=lambda: (0, 0, 1), observe_before=None, on_measurement=None):
    """Average the measured speeds of all WSWS steps above the position noise floor."""
    vectors = []
    for index, key in enumerate(WS_CALIBRATION_KEYS, 1):
        title = f'移动校准 {index}/4  ·  {key}'
        progress(title, '移动前检查距离及方位并重新定位玩家')
        vector, noise = _measure_movement_once(key, title, observe, tap, log, progress,
                                               observe_before=observe_before)
        if on_measurement:
            on_measurement(index)
        if not all(map(math.isfinite, vector)) or not math.isfinite(noise):
            raise RuntimeError(f'{key} 移动测量包含无效坐标或定位抖动')
        if length(vector) <= noise:
            log(f'[nav] WSWS step={index} skipped: displacement below noise floor')
            continue
        vectors.append(mul(vector, -1) if key == 'S' else vector)
    if not vectors:
        raise RuntimeError('四次移动的位移均未超过定位抖动，请在开阔处重试')
    speed = fmean(map(length, vectors))
    measured = tuple(map(fmean, zip(*vectors)))
    up = unit(ground_up())
    horizontal = sub(measured, mul(up, dot(measured, up)))
    if length(horizontal) < 1e-12:
        raise RuntimeError('平均位移无法确定水平前进方向，请重新校准')
    speeds = cardinal_speeds(unit(horizontal), up, speed)
    log(f'[nav] WSWS mean speed={speed:.3f} samples={len(vectors)}/4 velocities={vectors}')
    progress('WS 移动校准完成', f'有效测量 {len(vectors)}/4 次，平均速度 {speed:.3f} 地图单位/秒')
    log(f'[nav] calibrated map units per second: {speeds}')
    return speeds


def cardinal_speeds(forward, up, speed):
    x, y, z = forward
    a, b, c = up
    right = unit((y * c - z * b, z * a - x * c, x * b - y * a))
    return {'W': mul(forward, speed), 'S': mul(forward, -speed),
            'D': mul(right, speed), 'A': mul(right, -speed)}


def navigation_speeds(cardinal_speeds):
    """Estimate normalized diagonal speeds from the four measured directions."""
    speeds = dict(cardinal_speeds)
    for keys in DIAGONALS:
        first, second = (speeds[key] for key in keys)
        direction = unit(add(unit(first), unit(second)))
        speeds[keys] = mul(direction, (length(first) + length(second)) / 2)
    return speeds


@dataclass(frozen=True)
class NavigationFix:
    position: Vec3
    camera_right: Vec3
    up: Vec3
    jitter: float = 0.0


@dataclass(frozen=True)
class ForwardSample:
    planned: float
    held: float
    predicted: float
    displacement: float
    along: float

    @property
    def speed(self):
        return self.along / self.held


class ForwardHistory:
    """Recent verified W measurements, kept separately for taps and longer holds."""

    def __init__(self, path=None, log=print):
        self.path = path
        self.log = log
        self.short = deque(maxlen=32)
        self.long = deque(maxlen=32)
        if path is None:
            return
        try:
            rows = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(rows, list):
                raise ValueError('Expected a list of forward samples')
            for row in rows:
                sample = ForwardSample(**row)
                if not all(math.isfinite(v) and v > 0 for v in row.values()):
                    raise ValueError('Invalid forward sample')
                self._group(sample.planned).append(sample)
        except FileNotFoundError:
            pass
        except (OSError, TypeError, ValueError, OverflowError) as error:
            self.short.clear()
            self.long.clear()
            log(f'[nav] ignoring unreadable forward history: {error}')

    @classmethod
    def shared(cls, directory, log=print):
        path = directory / 'forward.json'
        history = cls(path, log)
        if not path.exists():
            # Import old per-cloud histories once, oldest first, keeping both size limits.
            try:
                files = directory.glob('forward-' + '?' * 64 + '.json')
                for source in sorted(files, key=lambda item: item.stat().st_mtime_ns):
                    previous = cls(source, log)
                    history.short.extend(previous.short)
                    history.long.extend(previous.long)
            except OSError as error:
                log(f'[nav] could not read legacy forward history: {error}')
            if history.short or history.long:
                history._save()
        return history

    def _group(self, planned):
        # A requested 0.24 s pulse often actually lasts 0.25 s.
        return self.short if planned <= PULSE else self.long

    def _estimate(self, group, baseline):
        speeds = [s.speed for s in group if .5 * baseline <= s.speed <= 2 * baseline]
        return fmean([baseline, *speeds]), len(speeds)

    def plan(self, projection, baseline):
        # Leave room to take another fix before entering the final approach.
        speed, count = self._estimate(self.long, baseline)
        cruise = min(projection - APPROACH_DISTANCE, .85 * projection) / speed
        if cruise > PULSE:
            return speed, min(MAX_FORWARD_HOLD, cruise), count
        speed, count = self._estimate(self.short, baseline)
        return speed, PULSE, count

    def record(self, sample, baseline, jitter, progress):
        if not (sample.along > max(MIN_CALIBRATION_DISPLACEMENT, 3 * jitter)
                and sample.along >= .9 * sample.displacement and progress > JITTER
                and .5 * baseline <= sample.speed <= 2 * baseline):
            self.log(f'[nav] W learning skipped along={sample.along:.3f} jitter={jitter:.3f} '
                     f'progress={progress:.3f} speed={sample.speed:.3f}')
            return
        self._group(sample.planned).append(sample)
        speed, count = self._estimate(self._group(sample.planned), baseline)
        group = 'short' if sample.planned <= PULSE else 'long'
        self.log(f'[nav] W learning {group} samples={count} measured_speed={sample.speed:.3f} '
                 f'mean_speed={speed:.3f} error={sample.along - sample.predicted:+.3f}')
        self._save()

    def _save(self):
        if self.path is not None:
            try:
                rows = [asdict(s) for s in (*self.short, *self.long)]
                temporary = self.path.with_suffix('.tmp')
                temporary.write_text(json.dumps(rows, indent=2, allow_nan=False), encoding='utf-8')
                temporary.replace(self.path)
            except (OSError, ValueError) as error:
                self.log(f'[nav] could not save forward history: {error}')


@dataclass(frozen=True)
class CameraMovement:
    speed: float
    offset: float  # Signed radians from camera forward toward camera right.

    @classmethod
    def from_calibration(cls, w_velocity, camera_right, up):
        # HLoc uses right/down/forward, so right cross ground-up points backward.
        right, backward = horizontal_basis(camera_right, unit(up))
        offset = math.atan2(dot(w_velocity, right), -dot(w_velocity, backward))
        return cls(length(w_velocity), offset)

    def axes(self, fix):
        up = unit(fix.up)
        right, backward = horizontal_basis(fix.camera_right, up)
        forward = unit(add(mul(right, math.sin(self.offset)), mul(backward, -math.cos(self.offset))))
        return navigation_speeds(cardinal_speeds(forward, up, 1.0))

    def heading_error(self, fix, target):
        axes = self.axes(fix)
        remaining = sub(target, fix.position)
        along, across = dot(remaining, axes['W']), dot(remaining, axes['D'])
        if math.hypot(along, across) <= JITTER:
            raise RuntimeError('目标与玩家的水平距离太小，无法确定前进方向')
        return math.degrees(math.atan2(across, along))


def navigate(target, observe, tap, log=print, *, progress=lambda title, detail: None,
             speeds=None, movement=None, prepare_forward=None, history=None, handoff_radius=None, on_step=None):
    """Use NavigationFix observations for camera-relative movement, or fixed map speeds offline."""
    if prepare_forward is not None and movement is None:
        raise ValueError('Forward navigation requires camera-relative movement')
    if prepare_forward is not None and history is None:
        history = ForwardHistory(log=log)
    if movement is None:
        if speeds is None:
            speeds = calibrate_movement(observe, tap, log, progress=progress)
        speeds = navigation_speeds(speeds)
        axes = {key: unit(speed) for key, speed in speeds.items()}
        rates = {key: length(speed) for key, speed in speeds.items()}
    elif prepare_forward is None:
        rates = dict.fromkeys((*'WSAD', *DIAGONALS), movement.speed)

    def observe_position():
        sample = observe()
        return sample.position if movement is not None else sample

    stalled = 0
    for step in range(1, 121):
        title = f'导航至第一个目标  ·  第 {step} 步'
        progress(title, '移动前重新定位玩家')
        if movement is None:
            before = observe_position()
        else:
            fix = (prepare_forward or observe)()
            before = fix.position
            axes = movement.axes(fix)
            log(f'[nav] step={step} camera_right={fix.camera_right} W={axes["W"]}')
        remaining = sub(target, before)
        distance = length(remaining)
        if handoff_radius is not None and distance <= handoff_radius:
            log(f'[nav] visual handoff distance={distance:.3f}')
            return
        if distance <= RADIUS:
            progress(title, f'正在确认到达  ·  剩余 {distance:.2f} 地图单位')
            confirmed_distance = math.dist(observe_position(), target)
            if confirmed_distance <= RADIUS:
                progress('已到达第一个目标', f'剩余 {confirmed_distance:.2f} 地图单位')
                log(f'[nav] arrived at first target {target} within {RADIUS} map units')
                return
            continue

        if prepare_forward is not None:
            error = movement.heading_error(fix, target)
            if abs(error) > FORWARD_TOLERANCE:
                raise RuntimeError(f'前进方向仍偏离目标 {error:.1f}°，已停止移动')
            _, backward = horizontal_basis(fix.camera_right, unit(fix.up))
            if dot(remaining, backward) >= 0:
                raise RuntimeError('镜头背向目标，请重新校准前进方向')
            axes = {'W': axes['W']}
        candidates = []
        for keys, axis in axes.items():
            projection = dot(remaining, axis)
            if projection <= JITTER:
                continue
            if prepare_forward is not None:
                speed, limit, count = history.plan(projection, movement.speed)
                if handoff_radius is not None:
                    # Aim just inside the handoff circle, leaving room for speed error.
                    limit = min(limit, (distance - .9 * handoff_radius) / speed)
                log(f'[nav] W prediction speed={speed:.3f} history_samples={count} '
                    f'baseline={movement.speed:.3f}')
            else:
                speed = rates[keys]
                limit = max(PULSE, min(MAX_NAVIGATION_HOLD, (distance - APPROACH_DISTANCE) / speed))
            projected_seconds = projection / speed
            duration = max(0.05, min(limit, projected_seconds))
            predicted_distance = math.dist(remaining, mul(axis, speed * duration))
            candidates.append((predicted_distance, keys, duration, projected_seconds, speed))
        if not candidates:
            raise RuntimeError('目标方向超出已校准的行走方向')
        predicted_distance, keys, duration, projected_seconds, speed = min(candidates)

        label = '+'.join(keys)
        progress(title, f'按住 {label} {duration:.2f} 秒  ·  剩余 {distance:.2f} 地图单位')
        if on_step:
            on_step(step, distance)
        held = tap(keys, duration)
        if not math.isfinite(held) or held <= 0:
            raise RuntimeError(f'{label} 未取得有效按键时长')
        progress(title, '已松键，等待角色站稳后重新定位玩家')
        endpoint = observe()
        after = endpoint.position if movement is not None else endpoint
        delta = sub(after, before)
        remaining_distance = math.dist(after, target)
        if on_step:
            on_step(step, remaining_distance)
        log(f'[nav] {label} projected={projected_seconds:.3f}s planned={duration:.3f}s '
            f'held={held:.3f}s before={before} after={after} delta={delta} '
            f'predicted_distance={predicted_distance:.3f} distance_to_target={remaining_distance:.3f}')

        # Learn the effective speed only from clearly measured motion along the planned axis.
        along = dot(delta, axes[keys])
        if prepare_forward is not None:
            sample = ForwardSample(duration, held, speed * duration, length(delta), float(along))
            history.record(sample, movement.speed, max(fix.jitter, endpoint.jitter), distance - remaining_distance)
        elif (duration > PULSE and along > MIN_CALIBRATION_DISPLACEMENT
              and along >= 0.9 * length(delta) and 0.5 * speed <= along / held <= 2 * speed):
            shared_speed = (speed + along / held) / 2
            rates = dict.fromkeys(axes, shared_speed)

        stalled = stalled + 1 if distance - remaining_distance <= JITTER else 0
        if stalled >= 3 and remaining_distance > RADIUS:
            raise RuntimeError('连续三段移动未测到接近目标')
    raise RuntimeError('达到导航步数上限，尚未到达目标')
