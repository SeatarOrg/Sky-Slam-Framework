"""Local calibration shared by the live and observation entry points."""
from contextlib import suppress
from dataclasses import asdict, dataclass
from statistics import fmean, median
import json
import math
import sys
from tempfile import NamedTemporaryFile
from pathlib import Path

from skyframework.navigation import CameraMovement
from skyframework.visual_navigation import NEAR_GAP, step_limit, visual_offset


def _read(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError('unsupported calibration format')
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as error:
        print(f'[calibration] ignoring {path}: {error}', flush=True)
        return {}


def _save(path, data):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as stream:
            temporary = Path(stream.name)
            json.dump({'version': 1, **data}, stream, indent=2, allow_nan=False)
        temporary.replace(path)
        print(f'[calibration] saved {path}', flush=True)
        return True
    except (OSError, ValueError, TypeError) as error:
        print(f'[calibration] 无法保存 {path}，本次仍可使用：{error}', flush=True)
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
        return False


def _number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


class CalibrationStore:
    def __init__(self, directory, digest):
        self.controls_path = directory / 'calibration.json'
        self.orbit_path = directory / f'orbit-{digest}.json'
        self.digest = digest
        self.saved_revision = None
        data = _read(self.controls_path)
        self.rates = {}
        for side in ('left', 'right'):
            value = data.get(side)
            if _number(value) and .05 <= abs(value) <= .75:
                self.rates[side] = value
        self.movement = None
        movement = data.get('movement')
        if isinstance(movement, dict):
            speed, offset = movement.get('speed'), movement.get('offset')
            if _number(speed) and speed > 0 and _number(offset) and abs(offset) <= math.pi:
                self.movement = CameraMovement(speed, offset)

    def restore_distance(self, send_command):
        data = _read(self.orbit_path)
        if data.get('cloud_sha256') == self.digest and isinstance(data.get('orbit'), dict):
            send_command({'action': 'restore_orbit', 'request_id': 'startup-orbit', 'orbit': data['orbit']})

    def save_distance(self, result):
        revision = result.get('orbit_revision')
        if not result.get('orbit_model') or revision == self.saved_revision:
            return
        if _save(self.orbit_path, {'cloud_sha256': self.digest, 'orbit': result['orbit_model']}):
            self.saved_revision = revision

    def save_controls(self, view, movement=None):
        rates = self.rates.copy()
        rates.update((side, value) for side, value in asdict(view).items() if value is not None)
        if movement is None and rates == self.rates:
            return
        movement = movement or self.movement
        if _save(self.controls_path, {**rates, 'movement': asdict(movement) if movement else None}):
            self.rates = rates
            self.movement = movement


@dataclass(frozen=True)
class VisualMotion:
    # Each estimate is (x, y, effective sample count). Only the two speeds
    # have units of heights/s. The release term is a displacement in heights.
    held: tuple | None = None
    after_release: tuple | None = None
    reference_hold: float | None = None
    total: tuple | None = None

    def predict(self, offset, remaining, near, elapsed):
        split = self.after_release is not None
        vx, vy, count = self.held if split else self.total or self.held
        dx, dy = offset
        rx = ry = 0.
        if split:
            rx, ry, support = self.after_release
            count = min(count, support)

        scale = .8 * remaining / math.hypot(dx, dy)
        x, y = dx * scale, dy * scale

        def project(x, y, u, v):
            speed2 = u*u + v*v
            return (x*u + y*v) / speed2 if speed2 else .45

        # Project onto the two parts of the displacement curve. A short tap
        # has less follow-through, even if all visible motion starts on key-up.
        seconds = project(x - rx, y - ry, vx, vy)
        if split and elapsed < self.reference_hold:
            ux, uy = rx / self.reference_hold, ry / self.reference_hold
            short = project(x - elapsed*ux, y - elapsed*uy, vx + ux, vy + uy)
            if elapsed + short <= self.reference_hold:
                seconds = short
            else:
                seconds = max(self.reference_hold - elapsed, seconds)
        if near:
            # A diagonal can pass the horizontal axis well before reaching
            # its closest point. Also respect unsplittable settled traces.
            for i, (distance, speed, extra) in enumerate(((dx, vx, rx), (dy, vy, ry))):
                if self.total and distance * self.total[i] > 0:
                    seconds = min(seconds, .8 * distance / self.total[i])
                if distance * extra > 0:
                    rate = extra / self.reference_hold
                    if distance * (speed + rate) > 0:
                        short = (.8 * distance - rate * elapsed) / (speed + rate)
                        if elapsed + short <= self.reference_hold:
                            seconds = min(seconds, short)
                            continue
                if distance * speed > 0:
                    seconds = min(seconds, (.8 * distance - extra) / speed)
        return max(.075, min(.45, seconds)), min(1., count / 3)


@dataclass(frozen=True)
class VisualPace:
    count: int
    contact: float | None = None

    def duration(self, gap, fallback, motion=None, offset=None, *, elapsed=0.):
        remaining = gap - (self.contact or 0.)
        near = gap <= NEAR_GAP or remaining <= .3
        fallback = min(fallback, step_limit(gap))
        if self.contact is not None:
            fallback = min(fallback, .075 if remaining <= .1 else .16 if remaining <= .3 else .45)
        if motion is None or offset is None or not gap:
            return fallback
        seconds, weight = motion.predict(offset, max(0., remaining), near, elapsed)
        blended = weight * seconds + (1 - weight) * fallback
        return min(fallback, blended) if near else min(step_limit(gap), blended)


def _observation(pair):
    player, target = pair
    dx, ahead = visual_offset(player, target)
    return dict(dx=dx, ahead=ahead, player_height=player.height, target_height=target.height)


def _velocity(row):
    duration = row.get('observed', row['held'])
    return tuple((row['before'][k] - row['after'][k]) / duration for k in ('dx', 'ahead'))


def _along(keys, vector):
    x, y = vector
    return (x * (('D' in keys) - ('A' in keys)) + y * (('W' in keys) - ('S' in keys))) / math.sqrt(len(keys))


def _phases(row):
    """Derive phases from capture times, including previously saved traces."""
    held = row['held']
    samples = row.get('samples', ())
    partial = 'observed' in row
    left = next((s for s in reversed(samples) if s['t'] <= held), None)
    post = [s for s in samples if s['t'] > held]
    fallback = _velocity(row) if partial else None
    if left is None:
        return fallback, None
    axes = ('dx', 'ahead')
    duration = held
    if post and post[0]['t'] - left['t'] <= .18:
        fraction = (held - left['t']) / (post[0]['t'] - left['t'])
        boundary = [left[k] + fraction * (post[0][k] - left[k]) for k in axes]
    elif held - left['t'] <= .035:
        boundary = [left[k] for k in axes]
        duration = left['t']
    else:
        return fallback, None
    velocity = tuple((row['before'][k] - b) / duration for k, b in zip(axes, boundary))
    if math.hypot(*velocity) > 8 or _along(row['keys'], velocity) < 0:
        return fallback, None
    if not post:
        return velocity, None
    end = row['after']
    if partial:
        # An unfinished coast is a lower-confidence observation. Require two
        # fresh post-release frames showing continued progress, never a jump.
        if len(post) < 2 or post[-1]['t'] - held < .15:
            return velocity, None
        progress = [_along(row['keys'], tuple(b - s[k] for k, b in zip(axes, boundary))) for s in post]
        if (progress[-1] < .08 or progress[-1] - progress[0] < .025
                or any(b < a - .06 for a, b in zip([0.] + progress, progress))):
            return velocity, None
        end = post[-1]
    extra = tuple(b - end[k] for k, b in zip(axes, boundary))
    if math.hypot(*extra) > 8 * (post[-1]['t'] - held) or _along(row['keys'], extra) < -.025:
        return velocity, None
    return velocity, extra


def _estimate_vectors(votes):
    if votes:
        x, y = zip(*votes)
        return median(x), median(y), len(votes) / 16


def _valid_observation(obs):
    return (isinstance(obs, dict) and all(_number(obs.get(k)) for k in (
                'dx', 'ahead', 'player_height', 'target_height'))
            and 0 < obs['player_height'] <= 720 and 0 < obs['target_height'] <= 720
            and math.hypot(obs['dx'], obs['ahead']) <= 20)


class VisualHistory:
    """Independent contact and per-key motion samples, shared across maps by label."""
    LIMIT = 32
    MIN_VISITS = 3
    KEYS = ('W', 'S', 'A', 'D', 'WA', 'WD', 'SA', 'SD')

    def __init__(self, directory, log=print):
        self.path = directory / 'visual.json'
        self.moves_path = directory / 'visual_moves.json'
        self.log = log
        self.visits = {}
        self.moves = {}
        classes = _read(self.path).get('classes')
        if isinstance(classes, dict):
            for name, rows in classes.items():
                if isinstance(rows, list):
                    self.visits[name] = [row for row in rows if self.valid(row)][-self.LIMIT:]
        groups = _read(self.moves_path).get('classes')
        if isinstance(groups, dict):
            for name, rows in groups.items():
                if isinstance(rows, list):
                    for row in rows:
                        if self.valid_move(row):
                            self._append_move(name, row)

    @staticmethod
    def valid(row):
        if not isinstance(row, dict) or not all(_number(row.get(k)) for k in (
                'player_height', 'target_width', 'target_height', 'foot_px', 'dx_px', 'gap')):
            return False
        if not (0 < row['player_height'] <= 720 and 0 < row['target_width'] <= 1280
                and 0 < row['target_height'] <= 720 and abs(row['dx_px']) <= row['foot_px'] <= 1470
                and 0 <= row['gap'] <= 5
                and math.isclose(row['gap'] * row['player_height'], row['foot_px'])):
            return False
        # Older contacts embedded scalar moves. Keep them, but don't infer axes from gaps.
        moves = row.get('moves', [])
        return isinstance(moves, list) and len(moves) <= 6 and all(
            isinstance(m, dict) and m.get('keys') in ('W', 'S', 'A', 'D', 'WA', 'WD', 'SA', 'SD')
            and all(_number(m.get(k)) for k in ('held', 'before', 'after'))
            and 0 < m['held'] <= 1 and 0 <= m['after'] <= 20 and 0 <= m['before'] <= 20 for m in moves)

    def estimate(self, name):
        rows = self.visits.get(name, [])
        if len(rows) < self.MIN_VISITS:
            return VisualPace(len(rows))
        middle = median(r['gap'] for r in rows)
        consistent = [r for r in rows if abs(r['gap'] - middle) <= max(.15, .35 * middle)]
        if len(consistent) < self.MIN_VISITS or len(consistent) <= len(rows) / 2:
            return VisualPace(len(rows))
        return VisualPace(len(rows), fmean(r['gap'] for r in consistent))

    def record_contact(self, name, player, target):
        distance = math.dist(player.foot, target.foot)
        row = dict(player_height=player.height, target_width=target.width, target_height=target.height,
                   foot_px=distance, dx_px=target.x - player.x, gap=distance / player.height)
        if not self.valid(row):
            self.log(f'[visual] learning skipped invalid observation for {name}')
            return
        self.visits[name] = (self.visits.get(name, []) + [row])[-self.LIMIT:]
        saved = _save(self.path, {'classes': self.visits})
        self.log(f'[visual] learned contact {name} gap={row["gap"]:.3f} '
                 f'profile={self.estimate(name)} saved={saved}')

    @classmethod
    def valid_move(cls, row):
        if (not isinstance(row, dict) or row.get('keys') not in cls.KEYS
                or not _number(row.get('held')) or not .04 <= row['held'] <= 1):
            return False
        if 'observed' in row and (not _number(row['observed']) or not .15 <= row['observed'] <= row['held']):
            return False
        before, after = row.get('before'), row.get('after')
        if not _valid_observation(before) or not _valid_observation(after):
            return False
        samples = row.get('samples', [])
        if not isinstance(samples, list):
            return False
        previous = 0.
        for sample in samples:
            if (not _valid_observation(sample) or not _number(sample.get('t'))
                    or not previous < sample['t'] <= row['held'] + 1):
                return False
            previous = sample['t']
        if not all(.75 <= after[k] / before[k] <= 1.33 for k in ('player_height', 'target_height')):
            return False
        vx, vy = _velocity(row)
        # A genuine overshoot can increase gap. Check signed displacement instead.
        elapsed = row.get('observed', row['held'])
        minimum = .08 if 'observed' in row else .025
        return math.hypot(vx, vy) <= 8 and _along(row['keys'], (vx, vy)) * elapsed >= minimum

    def _append_move(self, name, row):
        rows = self.moves.setdefault(name, [])
        rows.append(row)
        matching = [i for i, r in enumerate(rows) if r['keys'] == row['keys']]
        if len(matching) > self.LIMIT:
            rows.pop(matching[0])

    def motion(self, name, keys):
        holds, releases, durations, totals = [], [], [], []
        for row in self.moves.get(name, []):
            if row['keys'] != keys:
                continue
            velocity = _velocity(row)
            votes = 4 if 'observed' in row else 16
            if _along(keys, velocity) < .5 * math.hypot(*velocity):
                votes //= 4
            if 'observed' not in row:
                totals.extend([velocity] * votes)
            speed, extra = _phases(row)
            if speed is not None:
                holds.extend([speed] * votes)
            if extra is not None:
                releases.extend([extra] * votes)
                durations.extend([row['held']] * votes)
        if holds or totals:
            return VisualMotion(_estimate_vectors(holds), _estimate_vectors(releases),
                                median(durations) if durations else None, _estimate_vectors(totals))

    def record_move(self, name, keys, held, before, after, *, observed=None, samples=()):
        row = dict(keys=keys, held=held, before=_observation(before), after=_observation(after))
        if observed is not None:
            row['observed'] = observed
        row['samples'] = [dict(t=t, **_observation(pair)) for t, pair in samples]
        if not self.valid_move(row):
            self.log(f'[visual] movement skipped: invalid displacement or scale {row}')
            return
        self._append_move(name, row)
        saved = _save(self.moves_path, {'classes': self.moves})
        speed, extra = _phases(row)
        self.log(f'[visual] learned movement {name} {keys} held={held:.3f}s '
                 f'source={"partial" if observed is not None else "settled"} '
                 f'frames={len(samples)} observed={row.get("observed", held):.3f}s '
                 f'before={visual_offset(*before)} after={visual_offset(*after)} '
                 f'held_velocity={speed} after_release={extra} motion={self.motion(name, keys)} saved={saved}')
