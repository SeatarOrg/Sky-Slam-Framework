"""One live session, shared by the JSON dispatcher and the existing capture loop."""
import math
import os
import threading
import time
import uuid

from tools import live
from tools.ui_catalog import ApiError, fields, inspect_map, invalid, target_error, value


MODES = ('observe', 'navigation')
VIEWS = ('hloc', 'yolo')
RENDERERS = ('builtin', 'client', 'none')


def positive(obj, key, default):
    n = value(obj, key, int, default)
    if not 0 < n <= 2147483647:
        invalid(key)
    return n


class Session:
    def __init__(self, api, p):
        self.api = api
        self.lock = api.lock
        self.id = uuid.uuid4().hex
        self.state = 'idle'
        self.mode = value(p, 'mode', choices=MODES)
        nav = self.mode == 'navigation'
        self.map_id = value(p, 'map_id', default='yu_jing' if nav else None)
        if 'target_id' in p and not nav:
            invalid('target_id')
        token = value(p, 'window_id') if 'window_id' in p else None
        display = p.get('display', {})
        runtime = p.get('runtime', {})
        fields(display, 'view', 'acrylic', 'renderer')
        self.renderer = value(display, 'renderer', default='builtin', choices=RENDERERS)
        self.last_geometry = None
        self.next_geometry = 0
        fields(runtime, 'gpu_device', 'warmup_frames', 'yolo_fps')
        self.acrylic = value(display, 'acrylic', bool, True)
        self.view = value(display, 'view', default='hloc', choices=VIEWS)
        self.pending_view = None
        self.viewer_ready = False
        self.viewer_failed = False
        args = self.args = live.argument_parser().parse_args([])
        args.navigate_first = nav
        args.gpu_device = value(runtime, 'gpu_device', default='auto')
        if args.gpu_device != 'auto':
            if not (args.gpu_device.isascii() and args.gpu_device.isdecimal() and len(args.gpu_device) <= 10):
                invalid('gpu_device')
            from modules.yolo.dxgi import adapters
            adapter = adapters().get(int(args.gpu_device))
            if not adapter or adapter[1] != 0x10de:
                raise ApiError('GPU_UNAVAILABLE', '指定的 NVIDIA 适配器不可用', gpu_device=args.gpu_device)
        args.yolo_fps = positive(runtime, 'yolo_fps', 10)
        args.warmup = positive(runtime, 'warmup_frames', 30)
        info, self.targets, args.cloud = inspect_map(self.map_id)
        if not info['reference_ready']:
            raise ApiError('MAP_NOT_READY', '请先准备地图点云和 HLoc 缓存')
        self.tid = None
        if nav:
            if 'MAP_MISMATCH' in info['issues']:
                raise ApiError('MAP_MISMATCH', '地图和目标文件不匹配')
            if not self.targets:
                raise ApiError('TARGET_NOT_FOUND', '地图没有有效目标')
            self.tid = value(p, 'target_id', int, self.targets[0]['id'])
            reason = target_error(self.targets, self.tid)
            if reason:
                raise ApiError(reason, '当前仅支持遇境的第一个目标')
        self.window, self.item = api.windows.select(token, self.mode)
        self.models = {name: dict(state='unloaded', backend=None,
                                  warmup=dict(current=0, total=args.warmup), error=None) for name in VIEWS}
        self.labels = set()
        self.store = None
        self.calibration = None
        self.task = None
        self.stop_reason = self.cancel_reason = None
        self.thread = threading.Thread(target=self.run, name='SkyLive')

    def emit(self, name, **data):
        self.api.event(name, self.id, data)

    def state_to(self, state):
        if state != self.state:
            previous, self.state = self.state, state
            self.emit('session.state_changed', previous=previous, state=state)

    def run(self):
        previous = os.environ.get('SKY_ACRYLIC')
        try:
            with self.lock:
                os.environ['SKY_ACRYLIC'] = '1' if self.acrylic else '0'
            if not self.stop_reason:
                live.run_logged(self.args, ui=self)
        except Exception as exc:
            with self.lock:
                if not self.stop_reason:
                    error = exc if isinstance(exc, ApiError) else ApiError('INTERNAL_ERROR', str(exc))
                    self.api.last_error = error.error
                    self.emit('system.error', error=error.error, fatal=True)
                    self.state_to('error')
        finally:
            with self.lock:
                if previous is None:
                    os.environ.pop('SKY_ACRYLIC', None)
                else:
                    os.environ['SKY_ACRYLIC'] = previous
                self.stop('error')
                if self.task:
                    self.finish()
                self.state_to('idle')
                self.emit('session.stopped', reason=self.stop_reason)
                self.api.session = None

    def stop(self, reason):
        if not self.stop_reason:
            self.stop_reason = reason
            self.state_to('stopping')
            self.cancel('disconnected' if reason == 'disconnected' else 'session_stop')
        return dict(session_id=self.id, state=self.state)

    def open_capture(self, factory):
        self.api.windows.select(self.window['window_id'], self.mode)
        try:
            capture = factory(self.item[0])
        except Exception as exc:
            raise ApiError('WINDOW_NOT_CAPTURABLE', str(exc)) from exc
        with self.lock:
            if not self.stop_reason:
                self.state_to('loading')
                self.emit('window.changed', window=dict(self.window, hwnd=self.item[0]))
                self.sync_geometry()
                self.emit('map.loading', map_id=self.map_id)
        return self.item, capture

    def sync_geometry(self):
        name = 'window.geometry_changed'
        if name not in self.api.subscriptions or self.stop_reason:
            return
        now = time.monotonic()
        if now < self.next_geometry:
            return
        self.next_geometry = now + 1 / 60
        geometry = self.api.windows.geometry(self.item[0])
        with self.lock:
            if geometry and name in self.api.subscriptions and geometry != self.last_geometry:
                self.last_geometry = geometry
                self.emit(name, window_id=self.window['window_id'], **geometry)

    def publish_result(self, event):
        kind = event['kind']
        name = kind + '.result'
        if name not in self.api.subscriptions or self.stop_reason:
            return
        age = max(0, time.monotonic() - event['timestamp'])
        data = dict(frame_id=event['sequence'], captured_at_ms=int((time.time() - age) * 1000))
        result = event['result']
        if kind == 'hloc':
            # Publish the display contract only. Calibration and internal request IDs stay private.
            pose = result or {}
            for key in ('position', 'camera_position', 'camera_right', 'direction', 'distance',
                        'points', 'rotation_degrees', 'orbit_error'):
                data[key] = pose.get(key)
            data['localized'] = data['position'] is not None
        else:
            from capture import OUTPUT
            data.update(width=OUTPUT[0], height=OUTPUT[1], detections=result or [])
            if 'overlay' in event:
                data['overlay'] = event['overlay']
        self.emit(name, **data)

    def lost(self, exc):
        error = ApiError('WINDOW_NOT_CAPTURABLE', str(exc))
        with self.lock:
            self.emit('window.lost', window_id=self.window['window_id'], error=error.error)
        return error

    def mapped(self, store, destination):
        with self.lock:
            if destination is not None:
                first = self.targets[0]
                if (list(destination.position), destination.name, destination.condition) != (
                        first['position'], first['name'], first['condition']):
                    raise ApiError('MAP_MISMATCH', '启动期间目标发生变化')
            self.store = store
            self.emit('map.ready', map_id=self.map_id)
            self.sync_calibration()
            for name, model in self.models.items():
                model['state'] = 'loading'
                self.emit('model.loading', model=name)

    def sync_calibration(self):
        store = self.store
        if store is None:
            return
        m = store.movement
        current = dict(camera_distance=dict(available=store.saved_revision is not None, map_id=self.map_id),
                       view=dict(left_deg_per_count=store.rates.get('left'), right_deg_per_count=store.rates.get('right')),
                       movement=dict(available=m is not None, speed=m.speed if m else None,
                                     offset_deg=math.degrees(m.offset) if m else None))
        if self.calibration != current:
            self.calibration = current
            self.emit('calibration.changed', **current)

    def worker(self, event):
        kind, name = event['kind'], event['event']
        if name == 'result' and kind in VIEWS:
            self.publish_result(event)
            return
        if kind == 'map' and self.renderer != 'builtin':
            return
        if name not in ('loaded', 'ready', 'warmup', 'exited'):
            return
        with self.lock:
            if self.stop_reason:
                return
            if kind == 'map':
                self.viewer_ready = name == 'ready'
                self.viewer_failed = name == 'exited'
                if self.viewer_failed:
                    self.emit('system.error', fatal=False, error=ApiError('VIEW_UNAVAILABLE', '点云窗口不可用').error)
            else:
                model = self.models[kind]
                if name == 'loaded':
                    model['backend'] = 'cuda' if kind == 'hloc' else 'directml'
                    if kind == 'yolo':
                        self.labels = set(event['labels'])
                elif name == 'warmup':
                    model.update(state='warming_up', warmup=dict(current=event['count'], total=event['total']))
                    self.emit('model.warmup', model=kind, **model['warmup'])
                elif name == 'ready':
                    backend = 'cuda' if kind == 'hloc' else 'directml'
                    model.update(state='ready', backend=backend)
                    self.emit('model.ready', model=kind, backend=backend)
                elif name == 'exited':
                    code = 'MODEL_EXITED' if model['state'] == 'ready' else 'MODEL_LOAD_FAILED'
                    err = ApiError(code, f'{kind} 工作进程退出，请检查会话日志')
                    model.update(state='error', error=err.error)
                    self.api.last_error = err.error
                    self.emit('model.error', model=kind, error=err.error)
                    if kind == 'hloc':
                        raise err
            if self.ready('hloc') and (self.ready('yolo') or self.models['yolo']['state'] == 'error'):
                self.state_to('running' if self.ready('yolo') and not self.viewer_failed else 'degraded')
            elif name == 'warmup':
                self.state_to('warming_up')

    def ready(self, kind):
        return self.models[kind]['state'] == 'ready'

    def snapshot(self):
        return dict(session_id=self.id, state=self.state, mode=self.mode, window_id=self.window['window_id'],
                    map_id=self.map_id, target_id=self.tid, view=self.view, renderer=self.renderer, task=self.task,
                    models={k: v['state'] for k, v in self.models.items()}, last_error=self.api.last_error)

    def set_view(self, view):
        available = self.viewer_ready if view == 'hloc' and self.renderer == 'builtin' else self.ready(view)
        if self.renderer == 'none' or self.stop_reason or (view != self.view and not available):
            raise ApiError('VIEW_UNAVAILABLE', '视图不可用')
        if view != self.view:
            # The capture loop also tracks view changes from navigation and F12.
            self.pending_view = view
            self.view_changed(view, 'api')
        return dict(session_id=self.id, view=view)

    def apply_view(self, switch):
        if self.pending_view:
            with self.lock:
                switch(self.pending_view, 'api')
                self.pending_view = None

    def view_changed(self, view, source):
        with self.lock:
            if self.renderer == 'none':
                return
            if source != 'api':
                self.pending_view = None
            if self.view == view:
                return
            self.view = view
            self.emit('display.changed', view=view, source=source)

    def inputs(self):
        import win32api
        import win32gui
        focused = win32gui.GetForegroundWindow() == self.item[0]
        idle = not any(win32api.GetAsyncKeyState(ord(k)) & 0x8000 for k in 'WASD')
        return focused, idle

    def checks(self, tid, starting=False):
        focused, idle = self.inputs()
        try:
            window = self.api.windows.validate(self.window['window_id'])
            usable = window['capturable'] and window['class_name'] == 'TgcMainWindow'
        except ApiError:
            usable = False
        checks, reasons = {}, []

        def check(key, ok, code):
            checks[key] = bool(ok)
            if not ok and code not in reasons:
                reasons.append(code)

        check('task_idle', starting or not self.task, 'TASK_BUSY')
        check('window_ready', usable and not self.stop_reason, 'WINDOW_NOT_CAPTURABLE')
        check('game_foreground', focused, 'GAME_NOT_FOREGROUND')
        check('movement_idle', idle, 'MOVEMENT_NOT_IDLE')
        check('hloc_ready', self.ready('hloc'), 'MODEL_NOT_READY')
        if tid is not None:
            problem = target_error(self.targets, tid)
            check('target_valid', not problem, problem)
            check('yolo_ready', self.ready('yolo'), 'MODEL_NOT_READY')
            check('movement_calibrated', self.store and self.store.movement is not None, 'MOVEMENT_NOT_CALIBRATED')
            required = {self.targets[0]['name'], 'Interaction', 'player'}
            check('required_labels_available', self.ready('yolo') and required <= self.labels,
                  'MODEL_LABEL_MISSING' if self.ready('yolo') else 'MODEL_NOT_READY')
        return dict(session_id=self.id, target_id=tid, checks=checks, reasons=reasons, available=not reasons)

    def start_task(self, kind, p, source='api'):
        if (kind == 'camera') != (self.mode == 'observe'):
            raise ApiError('MODE_MISMATCH', '该操作与会话模式不匹配')
        tid = value(p, 'target_id', int, self.tid) if kind == 'navigation' else None
        execution = p.get('execution', {})
        fields(execution, 'wait_for_focus', 'timeout_ms')
        wait = value(execution, 'wait_for_focus', bool, False)
        timeout = positive(execution, 'timeout_ms', 10000)
        if not wait and 'timeout_ms' in execution:
            invalid('timeout_ms')
        reasons = self.checks(tid)['reasons']
        if wait and 'GAME_NOT_FOREGROUND' in reasons:
            reasons.remove('GAME_NOT_FOREGROUND')
        if reasons:
            raise ApiError(reasons[0], '暂时无法启动任务', reasons=reasons)
        self.cancel_reason = None
        self.task = dict(task_id=uuid.uuid4().hex, kind=kind, state='accepted', source=source,
                         target_id=tid, stage=None)
        self.step, self.distance = 0, None
        self.deadline = time.monotonic() + timeout / 1000 if wait else None
        self.timeout = timeout
        result = dict(session_id=self.id, task_id=self.task['task_id'], state='accepted')
        if tid is not None:
            result['target_id'] = tid
        return result

    def cancel(self, reason):
        with self.lock:
            if self.task and not self.cancel_reason:
                self.cancel_reason = reason
                self.task['state'] = 'cancelling'

    def poll(self, hotkey, escape, busy):
        """Run exclusively on the capture thread. Never inject virtual hotkeys."""
        with self.lock:
            focused, _ = self.inputs()
            if focused != self.window['foreground']:
                self.window['foreground'] = focused
                self.emit('window.focus_changed', window_id=self.window['window_id'], foreground=focused)
            self.sync_calibration()
            if hotkey and not escape and not busy and not self.task and not self.stop_reason:
                try:
                    self.start_task(hotkey, {}, 'hotkey')
                except ApiError as exc:
                    self.emit('system.error', fatal=False, error=exc.error)
            t = self.task
            if not t:
                return None
            if escape:
                self.cancel('escape')
            if busy:
                if not focused:
                    self.cancel('focus_lost')
                return None
            if self.cancel_reason:
                self.finish()
                return None
            if t['state'] == 'running':
                return None
            if self.deadline is not None:
                if time.monotonic() >= self.deadline:
                    self.finish(error=ApiError('TIMEOUT', '等待游戏前台超时', timeout_ms=self.timeout))
                    return None
                if not focused:
                    if t['state'] != 'waiting':
                        t['state'] = 'waiting'
                        self.emit('task.waiting', task=t.copy(), reason='GAME_NOT_FOREGROUND', timeout_ms=self.timeout)
                    return None
            reasons = self.checks(t['target_id'], starting=True)['reasons']
            if reasons:
                self.finish(error=ApiError(reasons[0], '任务启动复查未通过', reasons=reasons))
                return None
            t.update(state='running', stage='checking')
            self.emit('task.started', task=t.copy())
            return t['kind']

    def navigation(self):
        if self.task and self.task['kind'] == 'navigation':
            return dict(task_id=self.task['task_id'], target_id=self.tid, state=self.task['state'],
                        stage=self.task['stage'], step=self.step, remaining_distance=self.distance)

    def report_status(self, title, detail):
        self.emit('log.message', level='info', component='navigation', message=f'{title} · {detail}')

    def progress(self, stage, message, *, step=None, distance=None, current=None):
        with self.lock:
            t = self.task
            if not t or t['state'] != 'running':
                return
            if t['stage'] != stage:
                t['stage'] = stage
                self.emit('task.progress', task_id=t['task_id'], stage=stage, message=message)
            if t['kind'] == 'navigation':
                if step is not None:
                    self.step = step
                self.distance = distance
                self.emit('navigation.progress', **self.navigation())
            else:
                self.emit('calibration.progress', task_id=t['task_id'], kind=t['kind'], stage=stage,
                          current=current, total=4 if current is not None else None, message=message)

    def finish(self, result=None, error=None):
        with self.lock:
            if not self.task:
                return
            self.sync_calibration()
            kind = self.task['kind']
            params = dict(task_id=self.task['task_id'], kind=kind)
            if self.cancel_reason:
                self.emit('task.cancelled', **params, reason=self.cancel_reason)
            elif error:
                if not isinstance(error, ApiError):
                    code = 'NAVIGATION_FAILED' if kind == 'navigation' else 'CALIBRATION_FAILED'
                    error = ApiError(code, str(error))
                self.api.last_error = error.error
                self.emit('task.failed', **params, error=error.error)
            else:
                if kind == 'navigation':
                    output = dict(target_id=self.tid, interaction_sent=True,
                                  localization_recovered=True if self.targets[0]['condition'] == 'zoom' else None)
                elif kind == 'movement':
                    output = dict(speed=result.speed, offset_deg=math.degrees(result.offset))
                else:
                    output = dict(distance=result)
                self.emit('task.completed', **params, result=output)
            self.task = self.cancel_reason = None
