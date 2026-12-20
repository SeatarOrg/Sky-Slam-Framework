"""Run camera calibration and navigation while capture keeps feeding HLoc."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import math
import queue
import random
from statistics import fmean
import threading
import time
import uuid

from modules.control.calibration import (JITTER, RecordedCameraTurn, calibrate_orbit,
                                         measure_orbit_with_pitch_retry)
from modules.hloc.player_localization.geometry import (
    dot, horizontal_angle, horizontal_basis, length, mul, sub, unit,
)
from skyframework.visual_navigation import CENTER, HANDOFF_RADIUS, approach, recover
from skyframework.navigation import (CALIBRATION_SAMPLES, FORWARD_TOLERANCE, RADIUS, CameraMovement,
                                     NavigationFix, PositionMeasurement, calibrate_movement, navigate,
                                     stable_center, stationary_measurement)

CAMERA_ANGLE_TOLERANCE = 3.0
PLAYER_HEADING_TOLERANCE = 15.0
CAMERA_PROBE_MIN_ANGLE = 8.0
PLAYER_POSITION_TOLERANCE = 0.12


class LocalizationTimeout(RuntimeError):
    """A fresh pose did not arrive before the observation deadline."""


def zoom_localized(observe, refresh, *, force=False, log=print):
    try:
        if not force:
            observe(player=False, timeout=.65)
        # refresh already enforces a 400 ms rest, a new request ID and
        # stationary player observations. It can restart a lost camera track.
        result = refresh(None, timeout=8 if force else 3)
    except LocalizationTimeout as error:
        log(f'[visual] HLoc timeout force={force} reason={error}')
        return False
    log(f'[visual] HLoc recovered position={result["position"]} force={force}')
    return True


def finish_visual_navigation(condition, actions, tap, turn, tilt, report, observe, refresh, *, log=print, ui=None):
    # approach only returns after confirming the prompt and closing the last
    # motion sample. Interaction can change the view and must never be undone.
    report('已确认交互提示', '按 F 交互')
    held = tap('F', .075)
    log(f'[visual] Interaction key=F held={held:.3f}s')
    if condition == 'zoom':
        if ui:
            ui.progress('recovering', '恢复定位')
        recover(actions, lambda: zoom_localized(observe, refresh, log=log), tap, turn, tilt, report, log,
                global_fix=lambda: zoom_localized(observe, refresh, force=True, log=log))


class CameraDistanceChanged(RuntimeError):
    """A stationary camera probe disagreed with the calibrated orbit."""


def horizontal_turn(current, reference, up):
    right, forward = horizontal_basis(current['camera_right'], up)
    _, reference_forward = horizontal_basis(reference['camera_right'], up)
    return -math.degrees(math.atan2(dot(reference_forward, right), dot(reference_forward, forward)))


def camera_view_error(current, reference, up):
    def pitch(pose):
        vertical = dot(unit(pose['direction']), up)
        return math.degrees(math.asin(max(-1.0, min(1.0, vertical))))

    return horizontal_turn(current, reference, up), pitch(reference) - pitch(current)


def rear_side(camera):
    """The fitted axis and its ground intersection have the same horizontal projection."""
    if not has_player_distance(camera):
        return None
    right, back = horizontal_basis(camera['camera_right'], unit(camera['orbit_up']))
    offset = sub(camera['camera_position'], camera['position'])
    lateral, depth = dot(offset, right), dot(offset, back)
    if depth <= 0 or abs(lateral) <= depth * math.tan(math.radians(1)):
        return None
    return '左后方' if lateral < 0 else '右后方'


@dataclass
class ViewCalibration:
    left: float | None = None
    right: float | None = None

    def rate(self, camera=None):
        side = rear_side(camera) if camera is not None else None
        if side == '左后方' and self.left is not None:
            return self.left
        if side == '右后方' and self.right is not None:
            return self.right
        if self.left is not None and self.right is not None:
            return (self.left + self.right) / 2 if self.left * self.right > 0 else .18
        return self.left or self.right or .18

    def summary(self):
        def show(value):
            return '未测' if value is None else f'{value:.3f}°/count'
        return f'左后方 {show(self.left)}，右后方 {show(self.right)}'

    def measure_orbit(self, baseline, observe_camera, turn, progress, log=print):
        # Keep strokes local to this attempt. A pitch retry starts with a fresh list.
        strokes = []

        def record(counts, before, after):
            strokes.append((counts, before, after))

        orbit = calibrate_orbit(baseline, observe_camera, turn, log, progress=progress,
                                fit_failure_limit=3, on_turn=record)
        side = rear_side(orbit)
        if side is None:
            log('[nav] view skipped: 无法区分旋转点左后方或右后方')
            return orbit
        up = unit(orbit['orbit_up'])
        rates = []
        for counts, before, after in strokes:
            yaw = horizontal_turn(before, after, up)
            rate = yaw / counts
            valid = abs(yaw) >= 2 and .05 <= abs(rate) <= .75
            log(f'[nav] view side={side} counts={counts} yaw={yaw:.2f}° rate={rate:.4f}°/count valid={valid}')
            if valid:
                rates.append(rate)
        if not rates or min(rates) * max(rates) < 0:
            log(f'[nav] view skipped: {side}缺少有效转角或转向不一致')
            return orbit
        mean = fmean(rates)
        if side == '左后方':
            self.left = mean
        else:
            self.right = mean
        log(f'[nav] view mean side={side} rate={mean:.4f}°/count samples={len(rates)} '
            f'orbit_revision={orbit["orbit_revision"]}')
        progress('绕转测距完成', f'{side}，水平转角 {mean:.3f}°/count')
        return orbit


def restore_camera_view(current, reference, up, turn, tilt, observe_camera, progress, *,
                        title='恢复测距前视角', view=None):
    """Undo a distance probe using the camera pose before the probe."""
    rates = [0.18, -0.18]
    previous_rate = None
    for _ in range(8):
        errors = camera_view_error(current, reference, up)
        axis = max(range(2), key=lambda index: abs(errors[index]))
        error = errors[axis]
        if abs(error) <= CAMERA_ANGLE_TOLERANCE:
            return current
        if axis == 0 and view is not None:
            calibrated = view.rate(current)
            if calibrated != previous_rate:
                previous_rate = rates[0] = calibrated
        magnitude = max(8, min(96, round(abs(error / rates[axis]))))
        counts = int(math.copysign(magnitude, error / rates[axis]))
        progress(title, f'水平偏差 {errors[0]:.1f}°，俯仰偏差 {errors[1]:.1f}°')
        (turn, tilt)[axis](counts)
        current = observe_camera()
        updated_error = camera_view_error(current, reference, up)[axis]
        traveled = (error - updated_error + 180) % 360 - 180
        if abs(traveled) >= 1:
            rates[axis] = traveled / counts
    if max(map(abs, camera_view_error(current, reference, up))) <= CAMERA_ANGLE_TOLERANCE:
        return current
    raise RuntimeError(f'{title}失败：镜头方向仍偏离保存方向')


def ensure_calibration_direction(current, reference, turn, tilt, observe_camera,
                                 locate_player, progress, log=print, *, view=None, checked_position=None):
    """Restore the fixed calibration view, then measure the player at that view."""
    for _ in range(3):
        up = unit(current['orbit_up'])
        yaw, pitch = camera_view_error(current, reference, up)
        log(f'[nav] calibration direction yaw_error={yaw:.1f}° pitch_error={pitch:.1f}°')
        if max(abs(yaw), abs(pitch)) <= CAMERA_ANGLE_TOLERANCE:
            return current
        restored = restore_camera_view(current, reference, up, turn, tilt, observe_camera,
                                       progress, title='恢复移动校准方向', view=view)
        try:
            current = confirm_stationary_turn(current, restored, locate_player)
        except CameraDistanceChanged:
            if checked_position is None:
                raise
            current = checked_position()
    if max(map(abs, camera_view_error(current, reference, unit(current['orbit_up'])))) > CAMERA_ANGLE_TOLERANCE:
        raise RuntimeError('移动前未能确认保存的校准方向，请重新校准')
    return current


def has_player_distance(result):
    """A player estimate implies HLoc has both distance and camera-relative bearing."""
    distance = result.get('distance')
    return (distance is not None and math.isfinite(distance) and distance > 0
            and result.get('orbit_revision', 0) > 0
            and all(result.get(key) is not None and len(result[key]) == 3
                    and all(map(math.isfinite, result[key]))
                    for key in ('position', 'orbit_up'))
            and length(result['orbit_up']) > 0)


def calibrate_player_distance(measure_distance, locate_player):
    """Always fit a fresh orbit, then confirm the player position on that orbit."""
    orbit = measure_distance()
    if not has_player_distance(orbit):
        raise RuntimeError('距离校准未取得有效的摄像头距离及方位')
    return locate_player(orbit)


def stationary_player_result(frames):
    """Use the same settled frames for both camera-to-player offsets."""
    result = dict(frames[-1])
    for key in ('position', 'mirror_position'):
        if result.get(key) is None:
            continue
        points = [frame[key] for frame in frames]
        measurement = stationary_measurement(points)
        if measurement is None:
            return None
        result[key] = measurement.position
        result[key + '_measurement'] = PositionMeasurement(
            measurement.position, measurement.jitter, result['orbit_revision'])
    return result


def position_shift(first, second):
    shift = math.dist(first.position, second.position)
    tolerance = max(PLAYER_POSITION_TOLERANCE, 3 * max(first.jitter, second.jitter))
    return shift, tolerance


def confirm_stationary_turn(before, camera, locate_player):
    """An alignment turn after the probe can itself change the camera side."""
    if camera['orbit_revision'] != before['orbit_revision']:
        raise CameraDistanceChanged('对准方向时测距版本已变化')
    result = locate_player(camera)
    if result['orbit_revision'] != before['orbit_revision']:
        raise CameraDistanceChanged('确认方向时测距版本已变化')
    shift, tolerance = position_shift(before['position_measurement'], result['position_measurement'])
    if shift > tolerance:
        raise CameraDistanceChanged('对准方向时玩家位置偏移，需要重新验证镜头方位')
    return result


def probe_side(before, after, log):
    """Compare like offsets across poses, never the two sides of one pose."""
    if before['orbit_revision'] != after['orbit_revision']:
        raise CameraDistanceChanged('HLoc 的测距版本已变化')
    shift, tolerance = position_shift(before['position_measurement'], after['position_measurement'])
    log(f'[nav] distance validation 随机转镜头后 player_shift={shift:.3f} '
        f'tolerance={tolerance:.3f} orbit_revision={before["orbit_revision"]}')
    current_ok = shift <= tolerance
    side = rear_side(before)
    mirror = before.get('mirror_position_measurement')
    if mirror is None or side is None:
        return 'current' if current_ok else 'invalid'
    other = after.get('mirror_position_measurement')
    if other is None or side != rear_side(after):
        return 'invalid'
    separation = math.dist(before['position'], mirror.position)
    mirrored_shift, mirrored_tolerance = position_shift(mirror, other)
    log(f'[nav] mirror probe side={side} separation={separation:.3f} '
        f'mirror_shift={mirrored_shift:.3f} tolerance={mirrored_tolerance:.3f}')
    if separation <= PLAYER_POSITION_TOLERANCE:
        return 'current' if current_ok else 'invalid'
    mirror_ok = mirrored_shift <= mirrored_tolerance
    if not (current_ok or mirror_ok):
        return 'invalid'
    # Never favor a noisier candidate just because its own tolerance is larger.
    noise = max(before['position_measurement'].jitter, after['position_measurement'].jitter,
                mirror.jitter, other.jitter)
    if current_ok and not mirror_ok and shift + noise < mirrored_shift:
        return 'current'
    if mirror_ok and not current_ok and mirrored_shift + noise < shift:
        return 'mirror'
    return 'ambiguous'


def ensure_player_distance(observe_camera, locate_player, measure_distance, turn, tilt,
                           progress, log=print, *, view=None, switch_side=None, restore_view=True):
    """Reuse the offset only if a random camera turn leaves the player in place."""
    current = observe_camera()

    def recalibrate(reason):
        progress('正在校准摄像头距离及方位', reason)
        log(f'[nav] distance calibration required: {reason}')
        return calibrate_player_distance(measure_distance, locate_player)

    if not has_player_distance(current):
        return recalibrate('尚无有效距离及方位，开始完整绕转测距')

    progress('正在验证距离及方位', '角色保持原地，随机转动镜头检查反推玩家位置')
    try:
        before = locate_player(current)
        counts = random.choice((-1, 1)) * random.randint(64, 128)
        for attempt in range(2):
            turn(counts)
            after = locate_player(before)
            if horizontal_angle(before['camera_right'], after['camera_right']) < CAMERA_PROBE_MIN_ANGLE:
                if attempt == 0:
                    continue
                raise RuntimeError('距离及方位验证时镜头转角不足，无法确认校准有效')
            side = probe_side(before, after, log)
            if side == 'invalid':
                raise CameraDistanceChanged('随机转镜头后玩家位置偏移，无法复用测距结果')
            if side != 'ambiguous':
                break
            progress('正在确认镜头侧别', '左右位置都可能成立，继续向同一方向转动镜头')
        else:
            raise CameraDistanceChanged('补转后仍无法区分左右方位')

        baseline = before['position_measurement']
        if side == 'mirror':
            if switch_side is None:
                raise CameraDistanceChanged('无法同步镜像方位')
            baseline = before['mirror_position_measurement']
            revision = switch_side(before['orbit_revision'])
            if revision != before['orbit_revision'] + 1:
                raise CameraDistanceChanged('切换镜像方位时测距版本不一致')
            # Only pass pose data to the controller until the worker returns a fresh fix.
            before = {**before, 'orbit_revision': revision}
            after = {**after, 'position': after['mirror_position'], 'orbit_revision': revision}
            selected = rear_side(after)
            log(f'[nav] mirror switch side={selected} orbit_revision={revision}')
            progress('已切换镜头方位', f'{selected}，确认玩家位置')

        if restore_view:
            restore_camera_view(after, before, unit(before['orbit_up']), turn, tilt,
                                observe_camera, progress, view=view)
        if restore_view or side == 'mirror':
            # The probe fix predates the side switch, even when the camera stays put.
            stage = '恢复视角后' if restore_view else '切换方位后'
            result = locate_player(before)
            if result['orbit_revision'] != before['orbit_revision']:
                raise CameraDistanceChanged(f'{stage}测距版本已变化')
            shift, tolerance = position_shift(baseline, result['position_measurement'])
            log(f'[nav] distance validation {stage} player_shift={shift:.3f} '
                f'tolerance={tolerance:.3f} orbit_revision={before["orbit_revision"]}')
            if shift > tolerance:
                raise CameraDistanceChanged(f'{stage}玩家位置偏移 {shift:.3f}，超过允许误差 {tolerance:.3f}')
        else:
            result = after
    except CameraDistanceChanged as error:
        return recalibrate(str(error))
    progress('距离及方位验证通过', '反推玩家位置保持一致，复用已有校准')
    return result


def navigation_fix(result):
    measurement = result['position_measurement']
    return NavigationFix(measurement.position, result['camera_right'], result['orbit_up'], measurement.jitter)


def prepare_forward_move(target, movement, checked_position, observe_camera, locate_player,
                         turn, progress, log=print, *, start=None, view=None, handoff_radius=None):
    """Turn in place, then confirm the W heading from a fresh player fix before moving."""
    reference = start if start is not None else checked_position()
    rate = .18
    for attempt in range(4):
        fix = navigation_fix(reference)
        distance = math.dist(fix.position, target)
        if handoff_radius is None and distance <= RADIUS:
            return fix
        handoff = handoff_radius is not None and distance <= handoff_radius
        # Face the target before visual handoff unless its bearing is indeterminate.
        if handoff and length(right_of(sub(target, fix.position), unit(fix.up))) <= JITTER:
            return fix
        error = movement.heading_error(fix, target)
        log(f'[nav] forward alignment error={error:.1f}° orbit_revision={reference["orbit_revision"]}')
        if abs(error) <= FORWARD_TOLERANCE:
            return fix
        if attempt == 3:
            raise RuntimeError('重新定位后仍未对准前进方向，已停止移动')

        # Only the camera changes during these short turns. Use the stationary player
        # position until an independent fix can confirm both position and heading.
        camera = reference
        previous_rate = None
        for _ in range(14):
            if view is not None:
                calibrated = view.rate(camera)
                if calibrated != previous_rate:
                    previous_rate = rate = calibrated
                    log(f'[nav] forward view rate={rate:.4f}°/count')
            counts = max(-192, min(192, round(error / rate)))
            action = '对准后进入视觉导航' if handoff else '对准后按 W 前进'
            progress('正在对准前进方向', f'水平偏差 {error:.1f}°，{action}')
            turn(counts)
            camera = observe_camera()
            if camera.get('orbit_revision') != reference['orbit_revision']:
                break
            current = NavigationFix(fix.position, camera['camera_right'], fix.up)
            updated = movement.heading_error(current, target)
            traveled = (error - updated + 180) % 360 - 180
            if abs(traveled) >= 1:
                rate = math.copysign(max(.05, min(.75, abs(traveled / counts))), traveled / counts)
            error = updated
            if abs(error) <= FORWARD_TOLERANCE:
                break
        else:
            raise RuntimeError('镜头未能对准前进方向，已停止移动')

        try:
            reference = confirm_stationary_turn(reference, camera, locate_player)
        except CameraDistanceChanged as error:
            log(f'[nav] alignment recheck: {error}')
            reference = checked_position()


def navigate_forward(target, movement, checked_position, observe_camera, locate_player,
                     turn, tap, progress, log=print, *, history=None, view=None, handoff_radius=None, ui=None):
    # The preceding endpoint is also the next start while the player is stationary.
    endpoint = None

    def observe_endpoint():
        nonlocal endpoint
        endpoint = checked_position()
        return navigation_fix(endpoint)

    def prepare():
        nonlocal endpoint
        if ui:
            ui.progress('aligning', '对准目标')
        start, endpoint = endpoint, None
        return prepare_forward_move(target, movement, checked_position, observe_camera,
                                    locate_player, turn, progress, log, start=start, view=view,
                                    handoff_radius=handoff_radius)

    def on_step(step, distance):
        ui.progress('hloc_moving', '按地图定位移动', step=step, distance=distance)

    navigate(target, observe_endpoint, tap, log, progress=progress, movement=movement,
             prepare_forward=prepare, history=history, handoff_radius=handoff_radius,
             on_step=on_step if ui else None)


def project_point(camera, point):
    offset = sub(point, camera['camera_position'])
    right, forward = camera['camera_right'], camera['direction']
    down = right_of(forward, right)
    depth = dot(offset, forward)
    if depth <= 0:
        return None
    scale = camera['focal_px'] / depth
    return CENTER[0] + dot(offset, right) * scale, CENTER[1] + dot(offset, down) * scale


def project_player(camera):
    hint = project_point(camera, camera['position'])
    if hint is None:
        raise RuntimeError('玩家不在镜头前方，请重新测距')
    return hint


def aim_at_point(target, camera, turn, tilt, observe_camera, progress, view, log=print, *, single_step=False):
    """Recompute the line of sight after each orbit, since the camera moves too."""
    up = unit(camera['orbit_up'])
    for attempt in range(13):
        right, back = horizontal_basis(camera['camera_right'], up)
        ray = unit(sub(target, camera['camera_position']))
        yaw = math.degrees(math.atan2(dot(ray, right), -dot(ray, back)))
        pitch = math.degrees(math.asin(max(-1., min(1., dot(ray, up)))) -
                             math.asin(max(-1., min(1., dot(unit(camera['direction']), up)))))
        log(f'[nav] target aim yaw={yaw:.1f}° pitch={pitch:.1f}°')
        error = max(abs(yaw), abs(pitch))
        if error <= CAMERA_ANGLE_TOLERANCE:
            return camera
        if attempt == 12:
            # Very close third-person targets may not reach the optical axis on this orbit.
            if error < 12:
                return camera
            break
        progress('镜头对准地图目标', f'水平偏差 {yaw:.1f}°，俯仰偏差 {pitch:.1f}°')
        if abs(yaw) > abs(pitch):
            turn(max(-128, min(128, round(yaw / view.rate(camera)))))
        else:
            tilt(max(-64, min(64, round(pitch / -.18))))
        camera = observe_camera()
        if single_step:
            return camera
    raise RuntimeError('无法将地图目标对准画面中心')


def ground_direction(vector, up):
    return unit(sub(vector, mul(up, dot(vector, up))))


def right_of(forward, up):
    x, y, z = forward
    a, b, c = up
    return (y * c - z * b, z * a - x * c, x * b - y * a)


def align_player_heading(key, reference_forward, up, measure, turn, progress):
    """Steer with the camera and verify the player's movement in map coordinates."""
    forward = ground_direction(reference_forward, up)
    right = right_of(forward, up)
    desired = {'W': forward, 'S': mul(forward, -1), 'D': right, 'A': mul(right, -1)}[key]
    rate = 0.18
    previous_error = counts = None
    for attempt in range(7):
        speed = measure()
        actual = ground_direction(speed, up)
        error = math.degrees(math.atan2(dot(desired, right_of(actual, up)), dot(desired, actual)))
        if abs(error) <= PLAYER_HEADING_TOLERANCE:
            return speed
        if attempt == 6:
            raise RuntimeError(f'{key} 实测行进方向仍偏离玩家基准 {abs(error):.0f}°')
        if previous_error is not None:
            response = (previous_error - error + 180) % 360 - 180
            if abs(response) >= 2:
                rate = math.copysign(max(0.05, min(0.75, abs(response / counts))), response / counts)
        magnitude = max(8, min(192, round(abs(error / rate))))
        counts = int(math.copysign(magnitude, error / rate))
        previous_error = error
        progress('正在校准玩家朝向', f'{key} 实测方向偏差 {error:.1f}°，转动镜头后再次移动验证')
        print(f'[nav] player heading key={key} error={error:.1f}° camera_turn={counts}', flush=True)
        turn(counts)


def start_hotkey_pressed(down, was_down, enabled, game_focused, movement_idle):
    """Return true only for a fresh hotkey press while its start conditions hold."""
    return down and not was_down and enabled and game_focused and movement_idle

def run_navigation(hwnd, update_live, target, duration, send_command, *, history, store, report_status,
                   set_mode, visual_history=None, log_event=None, ui=None, on_overlay=None):
    import win32api
    import win32con
    import win32gui

    view = ViewCalibration(**store.rates)
    movement_model = store.movement
    if movement_model is not None:
        print(f'[nav] 已恢复移动校准 speed={movement_model.speed:.3f} '
              f'W offset={math.degrees(movement_model.offset):.2f}°', flush=True)
    print(f'[nav] {view.summary()}，短按 {len(history.short)} 条，长按 {len(history.long)} 条', flush=True)
    updates = queue.SimpleQueue()
    last_report = ('正在启动导航', '等待 HLoc 加载')

    def report(title, detail):
        nonlocal last_report
        message = title, detail
        if message != last_report:
            updates.put(message)
            last_report = message

    def report_event(title, detail):
        # Only the UI loop writes to the console. Worker progress stays in the queue.
        report(title, detail)
        if log_event is not None:
            log_event(f'{title} · {detail}')

    stop = threading.Event()
    visual_started = threading.Event()
    previous_mode = None
    observations = queue.Queue()
    last_timestamp = -math.inf
    calibration_id = None

    def check():
        if ui and (ui.cancel_reason or ui.stop_reason):
            raise InterruptedError('已取消任务')
        if stop.is_set() or win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
            raise InterruptedError('已停止本次操作')
        if win32gui.GetForegroundWindow() != hwnd:
            if ui:
                ui.cancel('focus_lost')
            raise RuntimeError('光·遇已失去前台焦点')

    def check_input():
        check()
        if any(win32api.GetAsyncKeyState(ord(k)) & 0x8000 for k in 'WASD'):
            raise RuntimeError('请松开 WASD，让角色保持静止')

    turn = RecordedCameraTurn(
        lambda delta: win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, delta, 0, 0, 0), check_input)
    tilt = RecordedCameraTurn(
        lambda delta: win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, 0, delta, 0, 0), check_input, vertical=True)

    @contextmanager
    def hold(keys):
        check_input()
        if keys == 'F' and win32api.GetAsyncKeyState(ord('F')) & 0x8000:
            raise RuntimeError('F 键已按下，已停止自动交互')
        with ExitStack() as releases:
            for key in keys:
                check()
                vk = ord(key)
                scan = win32api.MapVirtualKey(vk, 0)
                releases.callback(win32api.keybd_event, vk, scan, win32con.KEYEVENTF_KEYUP, 0)
                win32api.keybd_event(vk, scan, 0, 0)
            yield

    def tap(keys, seconds):
        with hold(keys):
            started = time.monotonic()
            while time.monotonic() - started < seconds:
                check()
                time.sleep(0.005)
            return time.monotonic() - started

    def observe(*, player, timeout=8, movement_id=None, movement_state=None,
                measure_jitter=False, allow_completion=False, orbit_reference=None,
                position_fix_id=None, since=None):
        nonlocal last_timestamp
        coordinate = 'position' if player else 'camera_position'
        if since is None:
            since = time.monotonic() + (0.40 if measure_jitter else 0.20)
        deadline = since + timeout
        samples = deque(maxlen=CALIBRATION_SAMPLES if measure_jitter else 5)
        sample_interval = 0.06 if measure_jitter else 0.025
        check_observation = check_input if measure_jitter or allow_completion else check
        while time.monotonic() < deadline:
            check_observation()
            try:
                event = observations.get(timeout=0.05)
            except queue.Empty:
                continue
            name = event['event']
            if name == 'calibration' and event.get('error'):
                if event.get('request_id') in (calibration_id, movement_id, position_fix_id):
                    raise RuntimeError(event['error'])
            if name != 'result':
                continue
            stamp = event['timestamp']
            now = time.monotonic()
            if stamp < since or stamp <= last_timestamp or not 0 <= now - stamp <= 0.5:
                continue
            if stamp - last_timestamp > 0.5:
                samples.clear()
            last_timestamp = stamp
            result = event['result'] or {}
            if calibration_id is not None and result.get('calibration_id') != calibration_id:
                samples.clear()
                continue
            if movement_id is not None and result.get('movement_calibration_id') != movement_id:
                samples.clear()
                continue
            if (movement_state is not None
                    and result.get('movement_calibration_state') != movement_state):
                samples.clear()
                continue
            if position_fix_id is not None and result.get('position_fix_id') != position_fix_id:
                samples.clear()
                continue
            point, right = result.get(coordinate), result.get('camera_right')
            if (point is None or right is None or len(point) != 3
                    or not all(map(math.isfinite, point))):
                samples.clear()
                continue
            if (allow_completion and calibration_id is not None
                    and result.get('calibration_state') == 'complete'
                    and result.get('position') is not None):
                return result
            if samples and stamp - samples[-1][0] < sample_interval:
                continue
            samples.append((stamp, point, right, result))
            if len(samples) != samples.maxlen:
                continue
            if orbit_reference is not None:
                if any(sample[3]['orbit_revision'] != orbit_reference['orbit_revision'] for sample in samples):
                    raise CameraDistanceChanged('HLoc 的测距版本已变化')
                up = orbit_reference['orbit_up']
                if any(max(map(abs, camera_view_error(sample[3], result, up))) > CAMERA_ANGLE_TOLERANCE
                       for sample in samples):
                    continue
            elif not all(horizontal_angle(right, s[2]) <= CAMERA_ANGLE_TOLERANCE for s in samples):
                continue
            if player and measure_jitter:
                fixed = stationary_player_result([sample[3] for sample in samples])
                if fixed is not None:
                    return fixed
                continue
            center = stable_center([sample[1] for sample in samples])
            if center is not None:
                return {**result, coordinate: center}
        if position_fix_id is not None:
            raise LocalizationTimeout('等待 HLoc 重新匹配地图并确认玩家位置超时')
        raise LocalizationTimeout('等待稳定的玩家位置超时' if player else '等待稳定的相机位姿超时')

    def refresh_player_result(orbit, movement_id=None, *, timeout=8):
        check_input()
        request_id = uuid.uuid4().hex
        since = time.monotonic() + 0.40
        send_command({'action': 'request_player_position', 'request_id': request_id, 'not_before': since})
        try:
            result = observe(player=True, movement_id=movement_id, measure_jitter=True, timeout=timeout,
                             orbit_reference=orbit, position_fix_id=request_id, since=since)
            if orbit and 'measured_view' in orbit:
                candidate = orbit['measured_view']
                view.left, view.right = candidate.left, candidate.right
                store.save_controls(view)
                store.save_distance(result)
            return result
        except BaseException:
            try:
                send_command({'action': 'cancel_player_position', 'request_id': request_id})
            except (OSError, ValueError) as error:
                print(f'[nav] player position cancel command failed: {error}', flush=True)
            raise

    def switch_side(revision):
        check_input()
        request_id = uuid.uuid4().hex
        send_command({'action': 'switch_orbit_side', 'request_id': request_id,
                      'orbit_revision': revision})
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            check_input()
            try:
                event = observations.get(timeout=.05)
            except queue.Empty:
                continue
            if event['event'] == 'calibration' and event.get('request_id') == request_id:
                if event.get('error'):
                    raise CameraDistanceChanged(f'HLoc 无法切换镜像方位：{event["error"]}')
                return event.get('orbit_revision')
        raise RuntimeError('等待 HLoc 确认镜像方位超时')

    def measure_camera_distance():
        if ui:
            ui.progress('calibrating', '绕转测距')
        # Keep provisional rates out of the live profile until the independent fix succeeds.
        candidate = ViewCalibration(view.left, view.right)

        def measure():
            nonlocal calibration_id
            calibration_id = uuid.uuid4().hex
            send_command({'action': 'begin_calibration', 'request_id': calibration_id})
            try:
                baseline = observe(player=False, allow_completion=True)
                return candidate.measure_orbit(baseline, lambda: observe(player=False, allow_completion=True),
                                               turn, report)
            finally:
                try:
                    send_command({'action': 'cancel_calibration', 'request_id': calibration_id})
                except (OSError, ValueError) as error:
                    print(f'[nav] calibration cancel command failed: {error}', flush=True)

        def tilt_and_restart(counts):
            nonlocal calibration_id
            calibration_id = None
            tilt(counts)

        orbit = measure_orbit_with_pitch_retry(measure, tilt_and_restart, lambda: observe(player=False),
                                              report, log=lambda message: print(message, flush=True))
        return {**orbit, 'measured_view': candidate}

    def verified_position(observe_camera, locate_player, *, restore_view):
        if ui:
            ui.progress('verifying_distance', '检查距离及方位')
        result = ensure_player_distance(observe_camera, locate_player, measure_camera_distance,
                                        turn, tilt, report, view=view, switch_side=switch_side,
                                        restore_view=restore_view)
        store.save_distance(result)
        return result

    def calibrate_distance_only():
        check_input()
        result = calibrate_player_distance(measure_camera_distance, refresh_player_result)
        print(f'[nav] F9 distance={result["distance"]:.3f} orbit_revision={result["orbit_revision"]} '
              f'position={result["position_measurement"].position}', flush=True)
        return result['distance']

    def calibrate_route():
        nonlocal calibration_id
        calibration_id = None
        movement_id = uuid.uuid4().hex
        orbit = None
        first_observation = True

        def observe_camera():
            nonlocal first_observation
            check_input()
            current = observe(player=False, movement_id=movement_id,
                              timeout=120 if first_observation else 8)
            first_observation = False
            return current

        def checked_position():
            return verified_position(observe_camera, lambda reference: refresh_player_result(reference, movement_id),
                                     restore_view=True)

        def measure_position():
            nonlocal orbit
            orbit = checked_position()
            return orbit['position_measurement']

        def prepare_position():
            nonlocal orbit
            measure_position()
            orbit = ensure_calibration_direction(
                orbit, reference_view, turn, tilt, observe_camera,
                lambda reference: refresh_player_result(reference, movement_id), report,
                view=view, checked_position=checked_position)
            return orbit['position_measurement']

        report('WS 移动校准开始', '按 W、S、W、S 测量四次，八向共用平均速度')
        send_command({'action': 'begin_movement_calibration', 'request_id': movement_id})
        try:
            report('记录移动校准方向', '保存当前镜头方向，四次移动前均恢复到此方向')
            reference_view = dict(observe_camera())
            print(f'[nav] calibration direction saved camera_right={reference_view["camera_right"]} '
                  f'direction={reference_view["direction"]}', flush=True)
            def measured(index):
                ui.progress('measuring_movement', f'已完成 {index}/4 段移动', current=index)

            speeds = calibrate_movement(measure_position, tap, progress=report,
                                        ground_up=lambda: orbit['orbit_up'],
                                        observe_before=prepare_position, on_measurement=measured if ui else None)
            movement = CameraMovement.from_calibration(speeds['W'], reference_view['camera_right'],
                                                       orbit['orbit_up'])
            orbit = ensure_calibration_direction(
                orbit, reference_view, turn, tilt, observe_camera,
                lambda reference: refresh_player_result(reference, movement_id), report,
                view=view, checked_position=checked_position)
            send_command({'action': 'complete_movement_calibration', 'request_id': movement_id})
            observe(player=True, movement_id=movement_id, movement_state='complete',
                    measure_jitter=True, orbit_reference=orbit)
            print(f'[nav] camera-relative W offset={math.degrees(movement.offset):.2f}° '
                  f'speed={movement.speed:.3f}', flush=True)
            store.save_controls(view, movement)
            return movement
        except BaseException:
            try:
                send_command({'action': 'cancel_movement_calibration', 'request_id': movement_id})
            except (OSError, ValueError) as error:
                print(f'[nav] movement calibration cancel command failed: {error}', flush=True)
            raise

    def navigate_to_target(movement):
        def observe_camera():
            check_input()
            return observe(player=False)

        def checked_position():
            return verified_position(observe_camera, refresh_player_result, restore_view=False)

        if ui:
            ui.progress('localizing', '获取稳定定位')
        navigate_forward(target.position, movement, checked_position, observe_camera, refresh_player_result,
                         turn, tap, report, history=history, view=view, handoff_radius=HANDOFF_RADIUS, ui=ui)
        visual_started.set()
        if ui:
            ui.progress('visual_searching', '寻找视觉目标')

        def visual_hold(keys):
            if ui:
                ui.progress('visual_approaching', '视觉接近目标')
            return hold(keys)

        actions = approach(target.name, frames, visual_hold, turn, tilt, check, report,
                           rate=view.rate(), history=visual_history, on_overlay=on_overlay)
        if ui:
            ui.progress('interacting', '确认交互提示')
        finish_visual_navigation(target.condition, actions, tap, turn, tilt, report, observe, refresh_player_result, ui=ui)

    print(f'[nav] first target={target}. F9 measures distance and turn rate; F11 calibrates WSWS movement; '
          'F10 navigates; F12 switches HLoc/YOLO. '
          'Esc cancels the current operation; Ctrl+C exits.', flush=True)
    report_status(*last_report)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = None
        task_kind = None
        outcome = None
        hloc_ready = yolo_ready = False
        missing = set()
        frames = queue.Queue(maxsize=4)
        f9_was_down = f11_was_down = f10_was_down = False
        try:
            while not duration or time.monotonic() - start < duration:
                if ui and ui.stop_reason:
                    break
                if not updates.empty():
                    current_status = updates.get_nowait()
                    while not updates.empty():
                        current_status = updates.get_nowait()
                    report_status(*current_status)

                f9_down = bool(win32api.GetAsyncKeyState(win32con.VK_F9) & 0x8000)
                f11_down = bool(win32api.GetAsyncKeyState(win32con.VK_F11) & 0x8000)
                f10_down = bool(win32api.GetAsyncKeyState(win32con.VK_F10) & 0x8000)
                focused = win32gui.GetForegroundWindow() == hwnd
                movement_idle = not any(
                    win32api.GetAsyncKeyState(ord(key)) & 0x8000 for key in 'WASD')
                f9_pressed = start_hotkey_pressed(f9_down, f9_was_down, hloc_ready, focused, movement_idle)
                f11_pressed = start_hotkey_pressed(f11_down, f11_was_down, hloc_ready, focused, movement_idle)
                f10_pressed = start_hotkey_pressed(f10_down, f10_was_down, hloc_ready and movement_model is not None,
                                                   focused, movement_idle)
                f9_was_down, f11_was_down, f10_was_down = f9_down, f11_down, f10_down

                # Apply the handoff once on the UI thread, before polling F12.
                if task_kind == 'navigation' and visual_started.is_set():
                    visual_started.clear()
                    if not task.done():
                        set_mode('yolo')
                for event in update_live():
                    name = event['event']
                    if event['kind'] == 'yolo':
                        if name == 'loaded':
                            missing = {target.name, 'player', 'Interaction'} - set(event['labels'])
                        elif name in ('ready', 'exited'):
                            yolo_ready = name == 'ready'
                        if task_kind == 'navigation' and name in ('result', 'exited'):
                            if frames.full():
                                try:
                                    frames.get_nowait()
                                except queue.Empty:
                                    pass
                            frames.put_nowait(event)
                        continue
                    if name == 'warmup':
                        report('正在预热 HLoc', f"已处理 {event['count']} / {event['total']} 帧")
                    elif name == 'ready':
                        hloc_ready = True
                    elif task is not None and name in ('result', 'calibration'):
                        observations.put(event)

                if ui:
                    hotkey = ('distance' if f9_pressed else 'movement' if f11_pressed else
                              'navigation' if f10_pressed else None)
                    escape = bool(win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000)
                    action = ui.poll(hotkey, escape, task is not None)
                    f9_pressed = action == 'distance'
                    f11_pressed = action == 'movement'
                    f10_pressed = action == 'navigation'
                if task is not None:
                    if (ui and ui.cancel_reason) or win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                        stop.set()
                    if task.done():
                        if previous_mode is not None:
                            set_mode(previous_mode)
                            previous_mode = None
                        operation = {'distance': '距离校准', 'calibration': '综合校准',
                                     'navigation': '导航'}[task_kind]
                        retry = {'distance': 'F9', 'calibration': 'F11', 'navigation': 'F10'}[task_kind]
                        try:
                            result = task.result()
                        except InterruptedError:
                            if ui:
                                ui.cancel('escape')
                                ui.finish()
                            outcome = (f'{operation}已停止', f'请回到光·遇，按 {retry} 重试')
                        except (RuntimeError, ValueError, OSError, win32api.error) as error:
                            if ui:
                                if isinstance(error, LocalizationTimeout):
                                    from tools.ui_catalog import ApiError
                                    ui.finish(error=ApiError('LOCALIZATION_LOST', str(error)))
                                else:
                                    ui.finish(error=error)
                            print(f'[nav] {operation}失败：{error}', flush=True)
                            detail = str(error)
                            if 'does not share a stationary orbit center' in detail:
                                detail = '镜头旋转中心拟合未通过。请在开阔处站定。'
                            outcome = (f'{operation}失败，请按 {retry} 重试', detail)
                        else:
                            if ui:
                                ui.finish(result)
                            if task_kind == 'distance':
                                hint = '按 F10 导航' if movement_model is not None else '按 F11 校准移动速度'
                                outcome = (f'镜头距离 {result:.3f}，{hint}', view.summary())
                            elif task_kind == 'calibration':
                                movement_model = result
                                outcome = ('综合校准完成，按 F10 导航', view.summary())
                            else:
                                detail = 'HLoc 已恢复定位' if target.condition == 'zoom' else '已停止移动'
                                outcome = ('已确认提示并按 F', f'{detail}，按 F10 再次导航')
                        report_event(*outcome)
                        task = task_kind = None
                elif f9_pressed:
                    outcome = None
                    observations = queue.Queue()
                    stop.clear()
                    report_event('距离校准开始', '正在绕转测距并记录水平转角，请保持角色静止')
                    task_kind = 'distance'
                    task = executor.submit(calibrate_distance_only)
                elif f11_pressed:
                    outcome = None
                    observations = queue.Queue()
                    stop.clear()
                    report_event('综合校准开始', '按 W、S、W、S 测速，绕转测距时同步记录视角')
                    task_kind = 'calibration'
                    task = executor.submit(calibrate_route)
                elif f10_pressed and (not yolo_ready or missing):
                    reason = '模型缺少类别 ' + ', '.join(sorted(missing)) if missing else '等待 YOLO 就绪后再按 F10'
                    if ui:
                        ui.finish(error=RuntimeError(reason))
                    outcome = ('无法启动视觉导航', reason)
                    report_event(*outcome)
                elif f10_pressed:
                    frames = queue.Queue(maxsize=4)
                    outcome = None
                    observations = queue.Queue()
                    stop.clear()
                    report_event('开始导航', '正在前往第一个目标点')
                    task_kind = 'navigation'
                    visual_started.clear()
                    previous_mode = set_mode('hloc')
                    task = executor.submit(navigate_to_target, movement_model)
                elif hloc_ready and outcome is None:
                    if not focused:
                        report('等待游戏前台', '请切回光·遇并保持角色站定')
                    elif not movement_idle:
                        report('等待角色站定', '请松开 WASD，角色静止后再开始校准或导航')
                    elif movement_model is not None:
                        if missing:
                            report('无法启动视觉导航', '模型缺少类别 ' + ', '.join(sorted(missing)))
                        elif not yolo_ready:
                            report('等待 YOLO 就绪', 'F9 测距，F11 综合校准')
                        else:
                            report('已恢复移动校准，按 F10 导航', view.summary())
                    else:
                        report('等待校准', 'F9 绕转测距并记录视角，F11 综合校准移动速度')
                time.sleep(0.005)
        finally:
            stop.set()
            if previous_mode is not None:
                set_mode(previous_mode)
