"""Local UI resources. Only accept identifiers issued by this process."""
import hashlib
import json
import math
import uuid

from tools import live
from tools.window_selection import find_window, is_sky, window_problem


class ApiError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.error = dict(code=code, message=str(message), details=details)


def invalid(field):
    raise ApiError('INVALID_PARAMS', f'参数无效或缺失：{field}', field=field)


def fields(obj, *names):
    if not isinstance(obj, dict):
        invalid('params')
    for key in obj:
        if key not in names:
            invalid(key)


def value(obj, key, kind=str, default=None, choices=None):
    v = obj.get(key, default)
    if type(v) is not kind or kind is str and not v.strip() or choices and v not in choices:
        invalid(key)
    return v


class Windows:
    def __init__(self):
        self.items = {}
        self.ids = {}

    def describe(self, item):
        import win32gui
        from capture import SOURCE
        hwnd, title, cls = item
        if item not in self.ids:
            token = uuid.uuid4().hex
            self.ids[item] = token
            self.items[token] = item
        reason = 'WINDOW_NOT_CAPTURABLE' if window_problem(item, SOURCE) else None
        width = height = None
        try:
            x, y, right, bottom = win32gui.GetClientRect(hwnd)
            width, height = right - x, bottom - y
            if win32gui.IsIconic(hwnd):
                reason = 'MINIMIZED'
            elif (width, height) != SOURCE:
                reason = 'INVALID_RESOLUTION'
            elif win32gui.FindWindow(cls, title) != hwnd:
                reason = 'AMBIGUOUS_WINDOW'
        except win32gui.error:
            reason = 'WINDOW_NOT_CAPTURABLE'
        return dict(window_id=self.ids[item], title=title, class_name=cls,
                    width=width, height=height, is_game=is_sky(item),
                    foreground=win32gui.GetForegroundWindow() == hwnd,
                    capturable=reason is None, reason=reason)

    def list(self):
        from capture import windows
        return [self.describe(item) for item in windows()]

    def detect(self, mode, title=None):
        from capture import windows
        try:
            saved = json.loads(live.CONFIG.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            saved = {}
        item = find_window(windows(), title, saved if isinstance(saved, dict) else {}, mode == 'navigation')
        if not item:
            raise ApiError('WINDOW_NOT_FOUND', '无法确定唯一窗口，请选择窗口')
        return self.describe(item)

    def validate(self, token):
        import win32gui
        item = self.items.get(token)
        try:
            if item and win32gui.IsWindow(item[0]) and (
                    win32gui.GetWindowText(item[0]), win32gui.GetClassName(item[0])) == item[1:]:
                return self.describe(item)
        except win32gui.error:
            pass
        if item:
            self.items.pop(token)
            self.ids.pop(item)
        raise ApiError('WINDOW_NOT_FOUND', '窗口已关闭或发生变化')

    def select(self, token, mode):
        info = self.validate(token) if token else self.detect(mode)
        if not info['capturable'] or mode == 'navigation' and info['class_name'] != 'TgcMainWindow':
            code = 'INVALID_RESOLUTION' if info['reason'] == 'INVALID_RESOLUTION' else 'WINDOW_NOT_CAPTURABLE'
            raise ApiError(code, '请选择可用的 1920×1080 游戏窗口', reason=info['reason'])
        return info, self.items[info['window_id']]

    def geometry(self, hwnd):
        import win32api
        import win32con
        import win32gui
        from tools.window_primitives import monitor_dpi
        try:
            x, y = win32gui.ClientToScreen(hwnd, (0, 0))
            _, _, width, height = win32gui.GetClientRect(hwnd)
            monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            return dict(x=x, y=y, width=width, height=height, dpi=monitor_dpi(monitor),
                        visible=bool(win32gui.IsWindowVisible(hwnd)), minimized=bool(win32gui.IsIconic(hwnd)))
        except (OSError, win32gui.error):
            return None  # The capture loop owns window-loss handling.


def maps():
    if not live.DEFAULT_MAPS.is_dir():
        raise ApiError('MAP_NOT_FOUND', '没有地图目录')
    return {p.name: p / 'fused.ply' for p in sorted(live.DEFAULT_MAPS.iterdir())
            if p.is_dir() and p.resolve().parent == live.DEFAULT_MAPS.resolve()}


def map_resource(key):
    cloud = maps().get(key)
    if cloud is None:
        raise ApiError('MAP_NOT_FOUND', '未找到地图', map_id=key)
    if not cloud.is_file() or cloud.resolve().parent != cloud.parent.resolve():
        raise ApiError('MAP_NOT_READY', '地图点云文件不可用', map_id=key)
    return dict(map_id=key, format='ply', coordinate_system='map',
                cloud_path=cloud.relative_to(live.ROOT).as_posix())


def inspect_map(key, *, verify=True):
    from run_hloc import map_reference, ready_reference
    cloud = maps().get(key)
    if not cloud:
        raise ApiError('MAP_NOT_FOUND', '未找到地图', map_id=key)
    try:
        _, cache = map_reference(cloud, cache_root=cloud.parent / '.hloc-cache')
        ready = ready_reference(cache) is not None
    except (OSError, ValueError):
        ready = False
    issues, targets, match = [], [], None
    if not ready:
        issues.append('MAP_NOT_READY')
    path = live.ROOT / 'map_targets' / (key + '.json')
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if verify and cloud.is_file():
                with cloud.open('rb') as stream:
                    match = hashlib.file_digest(stream, 'sha256').hexdigest() == data['cloud_sha256'].lower()
                if not match:
                    issues.append('MAP_MISMATCH')
            seen = set()
            for point in data['targets']:
                tid, name, xyz = point['id'], point['name'], point['position']
                condition = point.get('condition', 'none')
                if (type(tid) is not int or tid in seen or not isinstance(name, str) or not name.strip()
                        or condition not in ('zoom', 'none') or not isinstance(xyz, list) or len(xyz) != 3
                        or any(type(n) not in (float, int) or not math.isfinite(n) for n in xyz)):
                    raise ValueError('Invalid map target')
                seen.add(tid)
                targets.append(dict(id=tid, name=name.strip(), position=xyz, condition=condition,
                                    supported=key == 'yu_jing' and not targets))
        except (KeyError, ValueError, TypeError, OSError, AttributeError, OverflowError):
            issues.append('TARGET_NOT_FOUND')
            targets.clear()
    modes = ['observe'] if ready else []
    if ready and targets and targets[0]['supported'] and (match or not verify):
        modes.append('navigation')
    info = dict(id=key, name='遇境' if key == 'yu_jing' else key, cloud_available=cloud.is_file(),
                reference_ready=ready, targets_available=bool(targets), target_count=len(targets), modes=modes)
    if verify:
        info.update(digest_match=match, issues=issues)
    return info, targets, cloud


def target_error(targets, tid):
    for target in targets:
        if target['id'] == tid:
            return None if target['supported'] else 'NOT_SUPPORTED'
    return 'TARGET_NOT_FOUND'
