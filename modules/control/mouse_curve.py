"""Move the system cursor along a recorded gesture."""
import time

if __package__:
    from .aim_curve import at_time, load_recording, recorded_path, recorded_segments
else:
    from aim_curve import at_time, load_recording, recorded_path, recorded_segments


def move_mouse(x, y, profile):
    """Move to (x, y) by replaying one complete gesture from a Studio recording."""
    segments = list(recorded_segments(load_recording(profile)))
    if not segments:
        raise ValueError('The profile has no complete recorded movement ending in a hit')

    import pyautogui as mouse
    if not mouse.FAILSAFE:
        raise RuntimeError('Enable pyautogui.FAILSAFE before playback')
    origin, target = mouse.position(), (x, y)
    w, h = mouse.size()

    def safe(route):
        for x, y in route:
            px, py = round(x), round(y)
            if not (0 <= px < w and 0 <= py < h) or (px, py) in mouse.FAILSAFE_POINTS:
                return False
        return True

    playback = recorded_path(segments, origin, target, safe)
    if playback is None:
        raise ValueError('Path leaves primary screen or touches a fail-safe corner')
    times, route = playback
    route = [(round(x), round(y)) for x, y in route]
    for px, py in playback_points(times, route):
        mouse.moveTo(px, py, _pause=False)


def playback_points(times, route):
    duration = times[-1]
    started = time.perf_counter()
    while True:
        t = min(duration, time.perf_counter() - started)
        px, py = at_time(times, route, t)
        yield round(px), round(py)
        if t >= duration:
            break
        time.sleep(min(1/120, max(0, duration - (time.perf_counter() - started))))


def move_camera_horizontal(counts, segments, emit, check):
    """Replay horizontal relative mouse counts without clicks."""
    move_camera_axis(counts, segments, emit, check, axis=0)


def move_camera_axis(counts, segments, emit, check, *, axis):
    """Project the recorded gesture onto one axis and replay its relative counts."""
    limit = abs(counts)
    end = (counts, 0) if axis == 0 else (0, counts)
    playback = recorded_path(segments, (0, 0), end,
                             lambda route: all(abs(point[axis]) <= 1.1 * limit for point in route))
    if playback is None:
        raise ValueError('No recorded gesture fits the camera turn')
    previous = 0
    for point in playback_points(*playback):
        check()
        current = point[axis]
        if current != previous:
            emit(current - previous)
            previous = current
