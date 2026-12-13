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
class VisualPace:
    count: int
    contact: float | None = None
    speed: float | None = None

    def duration(self, gap, fallback):
        if self.contact is None:
            return fallback
        remaining = gap - self.contact
        if self.speed is None:
            return min(fallback, .075 if remaining <= .1 else .16 if remaining <= .3 else .45)
        # Predict a fraction of the remaining approach, always waiting for the actual prompt.
        return max(.075, min(.45, .8 * remaining / self.speed))


class VisualHistory:
    """Successful visual approaches, shared across maps by detector label."""
    LIMIT = 32
    MIN_VISITS = 3

    def __init__(self, directory, log=print):
        self.path = directory / 'visual.json'
        self.log = log
        self.visits = {}
        classes = _read(self.path).get('classes')
        if isinstance(classes, dict):
            for name, rows in classes.items():
                if isinstance(rows, list):
                    self.visits[name] = [row for row in rows if self.valid(row)][-self.LIMIT:]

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
        moves = row.get('moves')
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
        rates = []
        for row in consistent:
            moves = [m for m in row['moves'] if m['held'] >= .1 and m['before'] - m['after'] >= .05]
            if moves:
                speed = sum(m['before'] - m['after'] for m in moves) / sum(m['held'] for m in moves)
                if .1 <= speed <= 8:
                    rates.append(speed)
        speed = median(rates) if len(rates) >= self.MIN_VISITS else None
        return VisualPace(len(rows), fmean(r['gap'] for r in consistent), speed)

    def record(self, name, player, target, moves):
        distance = math.dist(player.foot, target.foot)
        row = dict(player_height=player.height, target_width=target.width, target_height=target.height,
                   foot_px=distance, dx_px=target.x - player.x, gap=distance / player.height, moves=moves[-6:])
        if not self.valid(row):
            self.log(f'[visual] learning skipped invalid observation for {name}')
            return
        self.visits[name] = (self.visits.get(name, []) + [row])[-self.LIMIT:]
        _save(self.path, {'classes': self.visits})
        self.log(f'[visual] learned {name} gap={row["gap"]:.3f} moves={len(row["moves"])} '
                 f'profile={self.estimate(name)}')
