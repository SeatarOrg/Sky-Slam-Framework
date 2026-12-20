"""Close approach using fresh YOLO frames in capture coordinates (1280 x 720)."""
from contextlib import ExitStack
from dataclasses import dataclass, field
import math
import queue
from statistics import median
import time

HANDOFF_RADIUS = 1.0
CENTER = (640., 360.)
MAX_AGE = .35
SEARCH_DELAY = .5
SEARCH_INTERVAL = .35
SEARCH_YAW_DEGREES = 30.
SETTLE_TIMEOUT = .55
SAFE_MARGIN = (128., 72.)  # 10% on each side of the 1280 x 720 capture
DIRECTIONS = ('W', 'WD', 'D', 'SD', 'S', 'SA', 'A', 'WA')
ANGLE_MARGIN = 5.
NEAR_GAP = 1.0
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


def labelled_boxes(detections, label):
    for det in detections:
        if det['label'] != label:
            continue
        x, y, r, b = det['xyxy']
        if 0 <= x < r <= 1280 and 0 <= y < b <= 720:
            yield Box((x + r) / 2, (y + b) / 2, r - x, b - y), det


def boxes(detections, label):
    return (box for box, _ in labelled_boxes(detections, label))


def same_candle_group(box, group):
    # Check the whole span as well as the nearest gap so a row cannot chain
    # indefinitely. Similar bases and heights keep different depths apart.
    nearest = math.inf
    for other, _ in group:
        height = min(box.height, other.height)
        dx = abs(box.x - other.x)
        if (height < .7 * max(box.height, other.height)
                or abs(box.foot[1] - other.foot[1]) > max(3., .32 * height)
                or dx > max(16., 1.7 * height)):
            return False
        nearest = min(nearest, dx / max(12., height))
    return nearest <= 1.


def navigation_targets(detections, name):
    """Pair each tracking anchor with its overlay detection, leaving YOLO output intact."""
    items = list(labelled_boxes(detections, name))
    if name != 'small_red_candle' or len(items) < 2:
        return items

    groups = []
    for box, det in sorted(items, key=lambda item: (item[0].x, item[0].y, item[0].height)):
        for group in reversed(groups):
            if same_candle_group(box, group):
                group.append((box, det))
                break
        else:
            groups.append([(box, det)])

    targets = []
    for group in groups:
        if len(group) == 1:
            targets.append(group[0])
            continue
        # Draw the full extent, but don't let a taller union change movement
        # estimates or the scale gate when individual candles disappear.
        xs, ys, rs, bs = zip(*(det['xyxy'] for _, det in group))
        left, right = min(xs), max(rs)
        height = median(box.height for box, _ in group)
        anchor = Box((left + right) / 2, median(bs) - height / 2, right - left, height)
        best = max((det for _, det in group), key=lambda d: d.get('score', 0))
        targets.append((anchor, dict(best, xyxy=[left, min(ys), right, max(bs)])))
    return targets


def candle_overlay(detections):
    """Group candles for observation without claiming a navigation lock."""
    name = 'small_red_candle'
    targets = navigation_targets(detections, name)
    if len(targets) == sum(d['label'] == name for d in detections):
        return detections
    return [d for d in detections if d['label'] != name] + [d for _, d in targets]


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


def visual_offset(player, target):
    return ((target.x - player.x) / player.height,
            (player.foot[1] - target.foot[1]) / player.height)


@dataclass
class TargetTrack:
    box: Box | None = None
    actor: Box | None = None
    stamp: float = -math.inf
    velocity: tuple = (0., 0.)
    missing: bool = False
    tentative: Box | None = None
    tentative_stamp: float = -math.inf
    neighbours: tuple = ()
    pan_offset: float = 0.

    def update(self, candidates, actor, stamp, log):
        """Return a detection and whether the previous measurement must end."""
        age = stamp - self.stamp
        if self.box is None:
            found = associate(candidates, None)
        else:
            found = associate(candidates, self.box)
            if self.missing or age > MAX_AGE or found is None or self.is_neighbour(found):
                found, reason = self.reacquire(candidates, actor, age)
                if found is None:
                    if not self.missing or candidates:
                        log(f'[visual] target lost age={age:.3f}s candidates={len(candidates)} reason={reason}')
                    self.missing = True
                    self.tentative = None
                    return None, False
                if (self.tentative is None or stamp - self.tentative_stamp > MAX_AGE
                        or math.dist(self.tentative.center, found.center) > 55
                        or not .75 <= found.height / self.tentative.height <= 1.33):
                    self.missing = True
                    self.tentative = found
                    self.tentative_stamp = stamp
                    log(f'[visual] relock pending center={found.center} candidates={len(candidates)}')
                    return None, False
                log(f'[visual] relocked center={found.center} age={age:.3f}s')
        if found is None:
            return None, False
        discontinuity = self.missing and (age > .45 or math.dist(self.box.center, found.center) > 60
                                         or not .75 <= found.height / self.box.height <= 1.33)
        if self.box and not self.missing and age <= MAX_AGE:
            self.velocity = tuple(max(-300., min(300., (b-a)/age))
                                  for a, b in zip(self.box.center, found.center))
        else:
            self.velocity = (0., 0.)
        self.box, self.actor, self.stamp = found, actor, stamp
        self.neighbours = tuple(b for b in candidates if b != found)
        self.pan_offset = 0.
        self.missing = False
        self.tentative = None
        return found, discontinuity

    def search_plan(self, rate):
        """Absolute mouse offsets relative to the view where the target was lost."""
        if self.box is not None:
            y = self.box.y + self.velocity[1] * MAX_AGE
            if abs(y - CENTER[1]) > CENTER[1] - SAFE_MARGIN[1]:
                pitch = 48 if y > CENTER[1] else -48
                return 'pitch', (pitch, 0, -pitch, 0)
        yaw = round(SEARCH_YAW_DEGREES / rate)
        return 'yaw', (-yaw, yaw)

    def after_turn(self, before, after, expected):
        """Use the turn as a motion prior and prefer a shared YOLO displacement."""
        self.velocity = (0., 0.)
        self.pan_offset = 0.
        if self.box is None:
            return

        def shifted(b, dx, dy):
            return Box(b.x + dx, b.y + dy, b.width, b.height)

        if not before or not after:
            # A nearby third-person target may move less than the background.
            if not self.neighbours:
                self.pan_offset = expected[0]
                self.box = shifted(self.box, 0., expected[1] / 2)
            return

        def nearest(box, choices):
            return min(choices, key=lambda b: math.dist(box.center, b.center))

        def match(dx, dy):
            projected = [shifted(old, dx, dy) for old in before]
            pairs = []
            for old, predicted in zip(before, projected):
                new = nearest(predicted, after)
                if (nearest(new, projected) is predicted and .75 <= new.height / old.height <= 1.33
                        and math.dist(predicted.center, new.center) <= 100):
                    pairs.append((old, new))
            if not pairs:
                return 0, pairs, 0., 0.
            shifts = [(new.x - old.x, new.y - old.y) for old, new in pairs]
            dx, dy = map(median, zip(*shifts))
            return sum(math.dist(s, (dx, dy)) <= 15 for s in shifts), pairs, dx, dy

        # A third-person orbit may produce full, partial or negligible image motion.
        consensus, matches, dx, dy = max(
            (match(expected[0] * scale, expected[1] * scale) for scale in (1., .5, 0.)),
            key=lambda result: result[0])
        if consensus < 2 or consensus <= len(matches) / 2:
            # A lone neighbour can slide onto the old target position. Keep
            # its identity without inferring a scene-wide shift from one box.
            replacements = {}
            for old, new in matches:
                if self.is_neighbour(old):
                    replacements[nearest(old, self.neighbours)] = new
            self.neighbours = tuple(replacements.get(b, b) for b in self.neighbours)
            return

        self.box = shifted(self.box, dx, dy)
        self.neighbours = tuple(shifted(b, dx, dy) for b in self.neighbours)

    def is_neighbour(self, box):
        distance = math.dist(box.center, self.box.center)
        other = min((math.dist(box.center, b.center) for b in self.neighbours), default=math.inf)
        return other + 12 < distance or (self.missing and other <= 12)

    def reacquire(self, candidates, actor, age):
        if not candidates or actor is None:
            return None, 'no target' if not candidates else 'no player'
        # Extrapolate only briefly. A stale velocity must not sweep the screen.
        predicted = tuple(p + v * min(.35, age) for p, v in zip(self.box.center, self.velocity))
        left, right = sorted((predicted[0], predicted[0] + self.pan_offset))
        radius = min(180., 90. + 120 * max(0., age - .15))
        ranked = []
        for box in candidates:
            ratio = box.height / self.box.height
            # Without landmarks, allow motion along the sweep, never a wider
            # vertical gate. A single candidate still needs two fresh frames.
            x = min(right, max(left, box.x))
            expected = Box(x, predicted[1], self.box.width, self.box.height)
            distance = math.dist(expected.center, box.center)
            if (not .6 <= ratio <= 1.7 or distance > radius or self.is_neighbour(box)
                    or (not self.pan_offset and math.dist(self.box.center, box.center) > 210)):
                continue
            shift = 0.
            if self.actor:
                shift = math.dist(visual_offset(self.actor, expected), visual_offset(actor, box))
                if shift > min(2.5, .75 + 3 * age):
                    continue
            ranked.append((distance + 35 * abs(math.log(ratio)) + 20 * shift, box))
        ranked.sort(key=lambda item: item[0])
        if not ranked:
            return None, 'outside gate or known neighbour'
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 25:
            return None, 'ambiguous'
        return ranked[0][1], None


def step_limit(gap):
    if gap <= .4:
        return .075
    # Smooth the boundary so a small detection error near one height cannot
    # turn a short correction directly into a full-length press.
    return min(.45, .16 + .29 * max(0., gap - NEAR_GAP) / .1)


def movement(player, target, active=''):
    dx, ahead = visual_offset(player, target)
    gap = math.hypot(dx, ahead)
    angle = math.degrees(math.atan2(dx, ahead))
    keys = DIRECTIONS[math.floor((angle + 22.5) / 45) % 8]
    if active and abs(math.remainder(angle - 45 * DIRECTIONS.index(active), 360)) <= 22.5 + ANGLE_MARGIN:
        keys = active
    if gap <= .06:
        keys = ''
    return keys, step_limit(gap), gap


def reversing(keys, previous):
    return any(key in previous for key in keys.translate(INVERSE))


@dataclass
class PendingMove:
    keys: str
    pressed: float
    before: tuple
    end: float | None = None
    samples: list = field(default_factory=list)
    previous: tuple | None = None
    scale_misses: int = 0

    @property
    def held(self):
        return self.end - self.pressed

    def sample(self, pair, stamp):
        if stamp <= self.pressed or not pair:
            return False
        if not comparable_scale(self.before, pair):
            self.scale_misses += 1
            return False
        self.scale_misses = 0
        self.samples.append((stamp - self.pressed, pair))
        return True

    def observe(self, pair, stamp):
        if stamp - self.end > SETTLE_TIMEOUT:
            return 'unstable endpoint'
        if not self.sample(pair, stamp):
            self.previous = None
            return None
        if stamp < self.end:
            return None
        previous, self.previous = self.previous, pair
        if previous and stamp - self.end >= .075 and self.settled(previous, pair):
            return 'stable'
        return None

    def partial(self):
        # Only use the observed part of the hold. A single jump or jitter at
        # the end of an otherwise stationary trace is insufficient evidence.
        x, y = visual_offset(*self.before)
        angle = math.radians(45 * DIRECTIONS.index(self.keys))
        last = None
        for elapsed, pair in reversed(self.samples):
            if elapsed > self.held:
                continue
            dx, dy = visual_offset(*pair)
            progress = (x - dx) * math.sin(angle) + (y - dy) * math.cos(angle)
            if last is None:
                if elapsed < .15 or progress < .08:
                    return None
                last = elapsed, pair, progress
            elif .025 <= progress <= last[2] - .025 and last[0] - elapsed >= .04:
                return last[:2]
        return None

    def settled(self, previous, pair):
        if not all(.9 <= b.height / a.height <= 1.1 for a, b in zip(previous, pair)):
            return False
        endpoint = visual_offset(*pair)
        jitter = math.dist(visual_offset(*previous), endpoint)
        travel = math.dist(visual_offset(*self.before), endpoint)
        # A few pixels of detector jitter can account for an entire short tap.
        return jitter <= min(.06, max(.01, travel / 2))


def comparable_scale(first, second):
    return all(.75 <= b.height / a.height <= 1.33 for a, b in zip(first, second))


def correction(player, target, rate, focal):
    # Only correct the overflow of the combined bounds, never chase the centre.
    def overflow(lo, hi, size, margin):
        return min(0., lo - margin) + max(0., hi - (size - margin))

    pair = player, target
    dx = overflow(min(b.x - b.width/2 for b in pair), max(b.x + b.width/2 for b in pair),
                  1280, SAFE_MARGIN[0])
    dy = overflow(min(b.y - b.height/2 for b in pair), max(b.foot[1] for b in pair),
                  720, SAFE_MARGIN[1])
    if not dx and not dy:
        return None
    axis, pixels, degrees = ('yaw', dx, rate) if abs(dx) >= abs(dy) else ('pitch', dy, .18)
    pixels += math.copysign(14, pixels)
    counts = round(math.degrees(math.atan(pixels / focal)) / degrees)
    return axis, max(-24, min(24, counts))


def approach(name, frames, hold, turn, tilt, check, progress, *, rate=.18, focal=800,
             history=None, log=print, clock=time.monotonic, on_overlay=None):
    """Steer from fresh detections and return only this visit's reversible actions."""
    pace = history.estimate(name) if history is not None else None
    if pace is not None:
        log(f'[visual] {name} profile={pace}')
    actions = []
    stride = pending = contact = None
    track = TargetTrack()
    player = None
    last_keys = ''
    locked = False
    confirmed = False
    hits = interactions = 0
    started = since = last_pair = last_frame = clock()
    search_after = started + SEARCH_DELAY
    search_step = 0
    search_axis, offsets = track.search_plan(rate)
    before_turn = None
    last_seen = -math.inf
    sequence = -1
    active = ''
    pressed = release_at = total = 0.
    status = ''
    if pace is not None:
        status = f'，交互记录 {pace.count} 次' if pace.contact is None else f'，交互间距约 {pace.contact:.2f} 倍身高'
    progress('YOLO 精细导航', f'寻找 {name} 和玩家{status}')
    with ExitStack() as cleanup, ExitStack() as keys_down:
        if on_overlay is not None:
            cleanup.callback(on_overlay, None)

        def finish_move(endpoint=None, reason=''):
            nonlocal pending
            if pending is None:
                return
            move = pending
            pending = None
            observed = None
            if endpoint is None:
                partial = move.partial()
                if not partial:
                    log(f'[visual] movement skipped: {reason}, usable frames={len(move.samples)}')
                    return
                observed, endpoint = partial
                log(f'[visual] using partial movement: {reason}')
            history.record_move(name, move.keys, move.held, move.before, endpoint,
                                observed=observed, samples=move.samples)

        def measure_move(pair, stamp):
            if pending is not None:
                result = pending.observe(pair, stamp)
                if result:
                    finish_move(pair if result == 'stable' else None, result)

        def release():
            nonlocal active, total, pending
            if active:
                keys_down.close()
                end = clock()
                held = end - pressed
                total += held
                actions.append((active, held))
                if history is not None:
                    stride.end = end
                    pending = stride
                log(f'[visual] {active} held={held:.3f}s')
                active = ''

        # Always lift the keys before saving a partial trace on cancellation or failure.
        def finalize():
            release()
            finish_move(reason='navigation ended')

        cleanup.callback(finalize)

        while clock() - started < 30:
            check()
            now = clock()
            if pending and now - pending.end > SETTLE_TIMEOUT + MAX_AGE:
                finish_move(reason='endpoint timeout')
                if confirmed:
                    return actions
            if active and (now >= release_at or now - last_frame > MAX_AGE):
                release()
            if now - max(since, last_frame) > 1.5:
                raise RuntimeError('YOLO 未返回新画面')
            if now - last_pair > 3:
                raise RuntimeError(f'YOLO 无法持续锁定 {name} 和玩家')
            try:
                event = frames.get(timeout=.01)
            except queue.Empty:
                continue
            if event['event'] == 'exited':
                if confirmed:
                    return actions
                raise RuntimeError('YOLO 工作进程已退出')
            stamp = event['timestamp']
            now = clock()
            if (event['sequence'] <= sequence or stamp < since or stamp <= last_frame
                    or not 0 <= now - stamp <= MAX_AGE):
                continue
            if stamp - last_frame > MAX_AGE:
                release()
                finish_move(reason='discontinuous frames')
                contact = None
                hits = interactions = 0
            sequence, last_frame = event['sequence'], stamp
            detections = event['result']
            players = list(boxes(detections, 'player'))
            actor = associate(players, player)
            if actor is None and search_step and player and len(players) == 1:
                # The player can move outside the ordinary 90 px gate during a pan.
                candidate = players[0]
                if (.75 <= candidate.height / player.height <= 1.33
                        and math.dist(candidate.center, player.center) <= 240):
                    actor = candidate
            confirming = track.tentative is not None
            targets = navigation_targets(detections, name)
            candidates = [box for box, _ in targets]
            if before_turn is not None:
                previous, expected = before_turn
                track.after_turn(previous, candidates, expected)
                before_turn = None
            found, discontinuity = track.update(candidates, actor, stamp, log)
            if discontinuity:
                release()
                finish_move(reason='discontinuous target relock')
                contact = None
            if found:
                target = found
                last_seen = stamp
                search_after = stamp + SEARCH_DELAY
                search_step = 0
            if actor:
                player = actor
            hits = hits + 1 if found and actor else 0
            if confirming and hits and not track.missing:
                hits = 2  # tentative and confirmed frames both had a player
            if hits >= 2:
                locked = True
                last_pair = now
            pair = (actor, found) if hits >= 2 else None
            if on_overlay is not None:
                display = [d for d in detections if d['label'] != name]
                display.extend(det for box, det in targets if not pair or box is not found)
                if pair:
                    display.append(dict(next(det for box, det in targets if box is found), locked=True))
                if name != 'small_red_candle':
                    display = candle_overlay(display)
                on_overlay(dict(event, overlay=display))
            if (active or pending) and not pair:
                log(f'[visual] frame={sequence} t={stamp-started:.3f} lock interrupted '
                    f'player={bool(actor)} target={bool(found)} hits={hits}')
            if confirmed:
                # A final stride may still be coasting when the prompt is confirmed.
                # Only sample it here, never resume steering or require another prompt.
                measure_move(pair, stamp)
                if pending is None:
                    return actions
                continue
            if any(boxes(detections, 'Interaction')):
                release()
                measure_move(pair, stamp)
                if (locked and not search_step and stamp - last_seen <= .5) or (actor and found):
                    if interactions == 0:
                        contact = (actor, found) if actor and found else None
                    interactions += 1
                    if interactions >= 2 and locked:
                        log(f'[visual] Interaction confirmed frame={sequence}')
                        if history is not None and contact and pair:
                            gap1, gap2 = movement(*contact)[2], movement(*pair)[2]
                            if (abs(gap1 - gap2) <= max(.15, .35 * gap1)
                                    and comparable_scale(contact, pair)):
                                history.record_contact(name, *contact)
                            else:
                                log('[visual] contact skipped: unstable interaction distance')
                        elif history is not None:
                            log('[visual] contact skipped: missing boxes')
                        if pending is None:
                            return actions
                        confirmed = True
                else:
                    interactions = 0
                continue
            interactions = 0
            measure_move(pair, stamp)
            if hits < 2:
                release()
                # A lost target can leave many same-class detections on screen.
                # Never turn between the tentative and confirming observations.
                if (stamp >= search_after and search_step < len(offsets)
                        and track.tentative is None
                        and (not candidates or (locked and track.missing and (actor or search_step)))):
                    finish_move(reason='camera search')
                    if search_step == 0:
                        search_axis, offsets = track.search_plan(rate)
                        origin = track.box, track.neighbours, candidates, player
                    offset = offsets[search_step]
                    counts = offset - (offsets[search_step - 1] if search_step else 0)
                    search_step += 1
                    degrees = rate if search_axis == 'yaw' else .18
                    angle = offset * degrees
                    progress('YOLO 转镜寻找目标', f'{name}  ·  {search_step}/{len(offsets)}  ·  {angle:+.0f}°')
                    log(f'[visual] search {search_axis} {counts:+d} angle={angle:+.1f}° '
                        f'step={search_step} candidates={len(candidates)}')
                    (turn if search_axis == 'yaw' else tilt)(counts)
                    actions.append((search_axis, counts))
                    # Compare both sides with the original frame, not with each other.
                    if search_axis == 'yaw':
                        track.box, track.neighbours, previous, player = origin
                        before_turn = previous, (-focal * math.tan(math.radians(angle)), 0.)
                    else:
                        before_turn = candidates, (0., -focal * math.tan(math.radians(counts * degrees)))
                    since = clock()
                    search_after = since + SEARCH_INTERVAL
                continue
            if pending:
                progress('等待移动稳定', '确认松键后的玩家与目标位置')
                continue
            if active:
                if stamp <= pressed:
                    continue
                if not stride.sample(pair, stamp):
                    log(f'[visual] frame={sequence} ignored scale change during {active}')
                    if stride.scale_misses >= 2 or correction(player, target, rate, focal):
                        release()
                    continue
            keys, seconds, gap = movement(player, target, active)
            motion = history.motion(name, keys) if history is not None and keys else None
            elapsed = stamp - pressed if active else 0.
            if pace is not None:
                seconds = pace.duration(gap, seconds, motion, visual_offset(player, target), elapsed=elapsed)
            reverse = gap <= NEAR_GAP and reversing(keys, last_keys)
            if reverse:
                seconds = .075
            adjust = correction(player, target, rate, focal)
            offset = math.dist(target.center, CENTER)
            log(f'[visual] frame={sequence} target={target.center} player={player.center} '
                f'center_px={math.dist(target.center, player.center):.1f} '
                f'foot_px={math.dist(target.foot, player.foot):.1f} height_px={player.height:.1f} '
                f'gap={gap:.3f} offset_px={offset:.1f} limit={seconds:.3f}s '
                f'adjust={adjust} keys={keys} motion={motion} t={stamp-started:.3f} '
                f'target_h={target.height:.1f} offset={visual_offset(player, target)} reverse={reverse}')
            if adjust:
                release()
                if pending:
                    continue
                axis, counts = adjust
                progress('YOLO 调整画面边界', f'{name}  ·  {axis} {counts:+d}')
                (turn if axis == 'yaw' else tilt)(counts)
                actions.append(adjust)
                since = clock()
                continue
            if not keys or total >= 5:
                release()
                if total >= 5 and not pending:
                    raise RuntimeError('视觉移动达到上限，未确认 Interaction')
                progress('等待交互提示', '玩家与目标的落地点已接近')
                continue
            if active and keys != active:
                release()
                continue
            if not active:
                keys_down.enter_context(hold(keys))
                pressed = clock()
                active = keys
                last_keys = keys
                stride = PendingMove(keys, pressed, pair)
                release_at = min(pressed + seconds, pressed + 5 - total)
            else:
                # The geometric cap applies to the whole press. The model
                # predicts time remaining from the capture timestamp.
                release_at = min(release_at, pressed + step_limit(gap), stamp + seconds)
                if clock() >= release_at:
                    release()
                    continue
            progress('YOLO 接近目标', f'{name}  ·  {keys}  ·  间距 {gap:.2f} 倍身高')
    if confirmed:
        return actions
    raise RuntimeError('视觉导航超时，未确认 Interaction')


def recover(actions, localized, tap, turn, tilt, progress, log=print, *, global_fix=None):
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
        # Keep a normal visual stride intact. Split exceptional long holds
        # evenly to avoid restarting for a few milliseconds at the end.
        segments = math.ceil(amount / .46)
        for remaining in range(segments, 0, -1):
            if amount < .04:
                log(f'[visual] skip reverse {keys} residual={amount:.3f}s')
                break
            progress('回溯移动', f'按 {keys} 退出变焦区域，等待 HLoc')
            held = tap(keys, min(.46, amount / remaining))
            if not math.isfinite(held) or held <= 0:
                raise RuntimeError('回溯按键时长无效')
            amount -= held
            log(f'[visual] reverse {keys} held={held:.3f}s')
            if localized():
                return
    if global_fix is not None:
        progress('回溯结束，重新定位', '已确认 Interaction，静止等待 HLoc 全局匹配')
        log('[visual] reversal exhausted, requesting independent global HLoc fix')
        if global_fix():
            return
    raise RuntimeError('已确认 Interaction，但回溯已结束，HLoc 仍未恢复')
