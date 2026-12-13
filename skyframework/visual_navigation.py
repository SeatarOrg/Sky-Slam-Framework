"""Close approach using fresh YOLO frames in capture coordinates (1280 x 720)."""
from contextlib import ExitStack
from dataclasses import dataclass
import math
import queue
import time

HANDOFF_RADIUS = 1.0
CENTER = (640., 360.)
MAX_AGE = .35
INVERSE = str.maketrans('WASD', 'SDWA')


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    width: float
    height: float

    @property
    def center(self):
        return self.x, self.y

    @property
    def foot(self):
        return self.x, self.y + self.height / 2


def boxes(detections, label):
    for det in detections:
        if det['label'] != label:
            continue
        x, y, r, b = det['xyxy']
        if 0 <= x < r <= 1280 and 0 <= y < b <= 720:
            yield Box((x + r) / 2, (y + b) / 2, r - x, b - y)


def associate(candidates, previous, *, player_hint=None):
    if previous is None:
        if player_hint is not None:
            return min(candidates, key=lambda b: math.dist(b.foot, player_hint), default=None)
        return min(candidates, key=lambda b: math.dist(b.center, CENTER), default=None)
    # Keep the last anchor through brief occlusions, even if a neighbour is now central.
    def cost(box):
        return math.dist(box.center, previous.center) + .5 * abs(box.height - previous.height)
    nearby = (b for b in candidates if .4 <= b.height / previous.height <= 2.5
              and math.dist(b.center, previous.center) <= max(90, .8 * previous.height))
    return min(nearby, key=cost, default=None)


def movement(player, target):
    dx = (target.x - player.x) / player.height
    ahead = (player.foot[1] - target.foot[1]) / player.height
    gap = math.hypot(dx, ahead)
    # Perspective compresses depth more than lateral separation.
    side = ('A' if dx < 0 else 'D') if abs(dx) > max(.12, abs(ahead)) else ''
    forward = ('S' if ahead < 0 else 'W') if abs(ahead) > .18 * abs(dx) else ''
    keys = forward + side if gap > .06 else ''
    seconds = .45 if gap > .8 else .16 if gap > .4 else .075
    return keys, seconds, gap


def correction(target, rate, focal):
    dx, dy = target.x - CENTER[0], target.y - CENTER[1]
    # Leave a dead band for detector jitter and for targets already covering the centre.
    if abs(dx) <= max(20, .35 * target.width):
        dx = 0
    if abs(dy) <= max(18, .35 * target.height):
        dy = 0
    if not dx and not dy:
        return None
    axis, pixels, degrees = ('yaw', dx, rate) if abs(dx) >= abs(dy) else ('pitch', dy, .18)
    counts = round(math.degrees(math.atan(pixels / focal)) * .55 / degrees)
    return axis, max(-24, min(24, counts))


def approach(name, frames, hold, turn, tilt, check, progress, *, rate, player_hint, focal,
             history=None, log=print, clock=time.monotonic):
    """Steer from fresh detections and return only this visit's reversible actions."""
    pace = history.estimate(name) if history is not None else None
    if pace is not None:
        log(f'[visual] {name} profile={pace}')
    actions = []
    moves = []
    start_pair = pending = contact = None
    target = player = None
    locked = False
    hits = interactions = adjustments = 0
    started = since = last_pair = last_frame = clock()
    last_seen = -math.inf
    sequence = -1
    active = ''
    pressed = release_at = total = 0.
    status = ''
    if pace is not None:
        status = f'，已记录 {pace.count} 次' if pace.contact is None else f'，交互间距约 {pace.contact:.2f} 倍身高'
    progress('YOLO 精细导航', f'寻找 {name} 和玩家{status}')
    with ExitStack() as keys_down:
        def measure_move(pair):
            nonlocal pending
            if pending is None:
                return
            key, held, end, before = pending
            pending = None
            if pair is None or clock() - end > MAX_AGE:
                return
            # A sudden scale jump may be a zoom or a different object.
            if all(.75 <= b.height / a.height <= 1.33 for a, b in zip(before, pair)):
                moves.append(dict(keys=key, held=held, before=movement(*before)[2],
                                  after=movement(*pair)[2]))

        def release(endpoint=None):
            nonlocal active, total, pending
            if active:
                keys_down.close()
                end = clock()
                held = end - pressed
                total += held
                actions.append((active, held))
                pending = active, held, end, start_pair
                if endpoint:
                    measure_move(endpoint)
                log(f'[visual] {active} held={held:.3f}s')
                active = ''

        while clock() - started < 30:
            check()
            now = clock()
            if active and (now >= release_at or now - last_frame > MAX_AGE):
                release()
                since = now
            if now - max(since, last_frame) > 1.5:
                raise RuntimeError('YOLO 未返回新画面')
            if now - last_pair > 3:
                raise RuntimeError(f'YOLO 无法持续锁定 {name} 和玩家')
            try:
                event = frames.get(timeout=.01)
            except queue.Empty:
                continue
            if event['event'] == 'exited':
                raise RuntimeError('YOLO 工作进程已退出')
            stamp = event['timestamp']
            now = clock()
            if (event['sequence'] <= sequence or stamp < since or stamp <= last_frame
                    or not 0 <= now - stamp <= MAX_AGE):
                continue
            if stamp - last_frame > MAX_AGE:
                release()
                pending = contact = None
                moves.clear()
                hits = interactions = 0
            sequence, last_frame = event['sequence'], stamp
            detections = event['result']
            found = associate(boxes(detections, name), target)
            actor = associate(boxes(detections, 'player'), player, player_hint=player_hint)
            if found:
                target = found
                last_seen = stamp
            if actor:
                player = actor
            hits = hits + 1 if found and actor else 0
            if hits >= 2:
                locked = True
                last_pair = now
            pair = (actor, found) if hits >= 2 else None
            measure_move(pair)
            if any(boxes(detections, 'Interaction')):
                release(pair)
                if locked and stamp - last_seen <= .5:
                    if interactions == 0:
                        contact = pair
                    interactions += 1
                    if interactions >= 2:
                        log(f'[visual] Interaction confirmed frame={sequence}')
                        # Use the first prompt's geometry, not the position after coasting.
                        if history is not None and contact and pair and moves:
                            gap1, gap2 = movement(*contact)[2], movement(*pair)[2]
                            if abs(gap1 - gap2) <= max(.15, .35 * gap1):
                                history.record(name, *contact, moves)
                            else:
                                log('[visual] learning skipped: unstable interaction distance')
                        elif history is not None:
                            log('[visual] learning skipped: missing continuous motion or boxes')
                        return actions
                continue
            interactions = 0
            if hits < 2:
                release()
                pending = None
                moves.clear()
                continue
            keys, seconds, gap = movement(player, target)
            if pace is not None:
                seconds = pace.duration(gap, seconds)
            adjust = correction(target, rate, focal)
            # Small off-centre errors often persist with a shoulder camera. Allow one
            # correction between longer strides, but keep monitoring every fresh frame.
            offset = math.dist(target.center, CENTER)
            if adjust and gap > .8 and offset <= 80 and (active or adjustments):
                adjust = None
            elif adjust and adjustments >= 3 and offset < 250:
                adjust = None
                seconds = min(seconds, .12)
            log(f'[visual] frame={sequence} target={target.center} player={player.center} '
                f'center_px={math.dist(target.center, player.center):.1f} '
                f'foot_px={math.dist(target.foot, player.foot):.1f} height_px={player.height:.1f} '
                f'gap={gap:.3f} offset_px={offset:.1f} limit={seconds:.3f}s '
                f'adjust={adjust} keys={keys}')
            if adjust:
                release(pair)
                axis, counts = adjust
                progress('YOLO 对准目标', f'{name}  ·  {axis} {counts:+d}')
                (turn if axis == 'yaw' else tilt)(counts)
                adjustments += 1
                actions.append(adjust)
                since = clock()
                continue
            if not keys or total >= 5:
                release(pair)
                if total >= 5:
                    raise RuntimeError('视觉移动达到上限，未确认 Interaction')
                progress('等待交互提示', '玩家与目标的落地点已接近')
                continue
            if active and keys != active:
                release(pair)
                since = clock()
                continue
            if not active:
                adjustments = 0
                keys_down.enter_context(hold(keys))
                pressed = clock()
                active = keys
                start_pair = pair
                release_at = min(pressed + seconds, pressed + 5 - total)
            elif pace is not None and pace.contact is not None:
                # This prediction is time remaining from the current frame.
                release_at = min(release_at, stamp + seconds)
            else:
                release_at = min(pressed + seconds, pressed + 5 - total)
            progress('YOLO 接近目标', f'{name}  ·  {keys}  ·  间距 {gap:.2f} 倍身高')
    raise RuntimeError('视觉导航超时，未确认 Interaction')


def recover(actions, localized, tap, turn, tilt, progress, log=print):
    """Only undo actions while a fresh HLoc fix is unavailable."""
    progress('检查变焦区域定位', '已确认 Interaction，等待 HLoc')
    if localized():
        log('[visual] HLoc available, no reversal needed')
        return
    for action, amount in reversed(actions):
        if action in ('yaw', 'pitch'):
            progress('回溯镜头', '恢复之前的视角并检查 HLoc')
            (turn if action == 'yaw' else tilt)(-amount)
            log(f'[visual] reverse {action} {-amount}')
            if localized():
                return
            continue
        keys = action.translate(INVERSE)
        while amount > .001:
            progress('回溯移动', f'按 {keys} 退出变焦区域，等待 HLoc')
            held = tap(keys, min(amount, .20))
            if not math.isfinite(held) or held <= 0:
                raise RuntimeError('回溯按键时长无效')
            amount -= held
            log(f'[visual] reverse {keys} held={held:.3f}s')
            if localized():
                return
    raise RuntimeError('已确认 Interaction，但回溯已结束，HLoc 仍未恢复')
