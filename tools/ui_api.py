"""SkyFramework v1 JSON Lines endpoint. Run from the project root with -m tools.ui_api."""
from collections import OrderedDict
import json
import math
import os
import queue
import sys
import threading
import time
import traceback

from tools.ui_catalog import ApiError, Windows, fields, inspect_map, invalid, maps, map_resource, value
from tools.ui_session import Session, MODES, VIEWS, RENDERERS, positive

VERSION = '1.1'

METHODS = {
    'system.info': (), 'system.capabilities': (), 'system.ping': (), 'system.shutdown': (),
    'session.start': ('mode', 'window_id', 'map_id', 'target_id', 'display', 'runtime'),
    'session.stop': ('session_id',), 'session.status': (),
    'window.list': (), 'window.detect': ('mode', 'title'), 'window.validate': ('window_id',),
    'map.list': (), 'map.info': ('map_id',), 'target.list': ('map_id',),
    'model.status': ('model',), 'calibration.status': (),
    'calibration.start': ('session_id', 'type', 'execution'), 'navigation.check': ('target_id',),
    'navigation.start': ('session_id', 'target_id', 'execution'), 'navigation.status': (),
    'task.current': (), 'task.cancel': ('session_id', 'task_id'),
    'display.set_view': ('session_id', 'view'), 'event.subscribe': ('subscriptions',),
    'event.unsubscribe': ('events',), 'map.resource': ('map_id',),
}
DEFAULT_EVENTS = (
    'system.ready', 'system.error', 'session.state_changed', 'session.stopped',
    'window.changed', 'window.lost', 'window.focus_changed', 'map.loading', 'map.ready',
    'model.loading', 'model.warmup', 'model.ready', 'model.error', 'task.waiting',
    'task.started', 'task.progress', 'task.completed', 'task.failed', 'task.cancelled',
    'calibration.changed', 'display.changed',
)
STREAMS = {'hloc.result': 15, 'yolo.result': 10, 'window.geometry_changed': 30}
RATES = {'navigation.progress': 5, 'calibration.progress': 2, 'log.message': 10, **STREAMS}


class Outbox:
    """Move replaced frames to the tail so seq remains increasing across control messages."""
    def __init__(self):
        self.items = OrderedDict()
        self.ready = threading.Condition()

    def put(self, data, name=None):
        with self.ready:
            if name in STREAMS:
                self.items.pop(name, None)
                key = name
            else:
                if data is not None and len(self.items) >= 512:
                    raise queue.Full
                key = object()
            self.items[key] = data
            self.ready.notify()

    def get(self):
        with self.ready:
            self.ready.wait_for(lambda: self.items)
            return self.items.popitem(last=False)[1]


def unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError('duplicate key')
        obj[k] = v
    return obj


def reject_number(token):
    raise ValueError(token)


def finite_float(token):
    number = float(token)
    if not math.isfinite(number):
        reject_number(token)
    return number


class Server:
    def __init__(self, send):
        self.lock = threading.RLock()
        self.send = send
        self.windows = Windows()
        self.session = self.last_error = None
        self.seq = 0
        self.closing = False
        self.subscriptions = {}
        self.next_emit = {}
        self.latest = {}
        self.pending = None

    def event(self, name, sid, data):
        with self.lock:
            if name in RATES:
                fps = self.subscriptions.get(name)
                now = time.monotonic()
                if not fps:
                    return
                if self.next_emit.get(name, 0) > now:
                    if name != 'log.message':
                        self.latest[name] = (sid, data)
                    return
                self.latest.pop(name, None)
                self.next_emit[name] = now + 1 / fps
            if name in ('task.failed', 'task.cancelled', 'task.completed'):
                for key in ('navigation.progress', 'calibration.progress'):
                    self.latest.pop(key, None)
                # A throttled frame must not restore a lock after the task ends.
                pending = self.latest.get('yolo.result')
                if pending and any(d.get('locked') for d in pending[1].get('overlay', ())):
                    self.latest.pop('yolo.result')
            if name == 'session.stopped':
                self.latest.clear()
            if name == 'model.error':
                self.latest.pop(data['model'] + '.result', None)
            self.seq += 1
            event = dict(type='event', event=name, session_id=sid, seq=self.seq,
                         timestamp=time.time_ns() // 1000000, data=data)
            if self.pending is None:
                self.send(event)
            else:
                self.pending.append(event)

    def flush_progress(self):
        with self.lock:
            for name, (sid, data) in list(self.latest.items()):
                if self.next_emit[name] <= time.monotonic():
                    self.event(name, sid, data)

    def receive(self, line):
        req_id = None
        try:
            request = json.loads(line.decode('utf-8'), object_pairs_hook=unique, parse_constant=reject_number,
                                 parse_float=finite_float)
        except (ValueError, RecursionError):
            self.send(dict(type='response', id=None, success=False,
                           error=ApiError('INVALID_JSON', '无效的 UTF-8 JSON 报文').error))
            return
        # Queue state events behind the acknowledgement, even when a worker starts immediately.
        with self.lock:
            self.pending = []
            try:
                if not isinstance(request, dict):
                    invalid('request')
                req_id = value(request, 'id')
                fields(request, 'type', 'method', 'id', 'params')
                value(request, 'type', choices=('request',))
                method = value(request, 'method')
                if method not in METHODS:
                    raise ApiError('METHOD_NOT_FOUND', '未知接口', method=method)
                params = request.get('params', {})
                fields(params, *METHODS[method])
                result = self.dispatch(method, params)
                response = dict(success=True, result=result)
            except ApiError as exc:
                response = dict(success=False, error=exc.error)
            except Exception as exc:
                traceback.print_exc(file=sys.__stderr__)
                response = dict(success=False, error=ApiError('INTERNAL_ERROR', str(exc)).error)
            self.send(dict(type='response', id=req_id, **response))
            events, self.pending = self.pending, None
            for event in events:
                self.send(event)

    def subscribe(self, p, add):
        key = 'subscriptions' if add else 'events'
        entries = value(p, key, list)
        if not entries:
            invalid(key)
        updates = {}
        for entry in entries:
            if add:
                fields(entry, 'event', 'max_fps')
                name = value(entry, 'event')
            else:
                name = entry
            if not isinstance(name, str) or name in updates:
                invalid(key)
            if name not in RATES:
                raise ApiError('EVENT_NOT_SUPPORTED', '该事件不可订阅', event=name)
            updates[name] = positive(entry, 'max_fps', RATES[name]) if add else None
        for name, rate in updates.items():
            if name == 'window.geometry_changed' and self.session:
                self.session.last_geometry = None
            self.next_emit.pop(name, None)
            self.latest.pop(name, None)
            if add:
                self.subscriptions[name] = rate
            else:
                self.subscriptions.pop(name, None)
        return dict(subscriptions=[dict(event=k, max_fps=v) for k, v in self.subscriptions.items()])

    def dispatch(self, method, p):
        s = self.session
        if method == 'system.info':
            return dict(name='SkyFramework', protocol_version=VERSION, state=s.state if s else 'idle',
                        modes=MODES, modules=['capture', 'hloc', 'yolo', 'control'])
        if method == 'system.capabilities':
            return dict(methods=list(METHODS), default_events=DEFAULT_EVENTS,
                        optional_events=list(RATES), target_selection='first_only', views=VIEWS, renderers=RENDERERS)
        if method == 'system.ping':
            return dict(pong=True)
        if method == 'system.shutdown':
            self.closing = True
            if s:
                s.stop('shutdown')
            return dict(state='shutting_down')
        if method.startswith('event.'):
            return self.subscribe(p, method == 'event.subscribe')
        if method == 'window.list':
            return dict(windows=self.windows.list())
        if method == 'window.detect':
            return dict(window=self.windows.detect(value(p, 'mode', default='navigation', choices=MODES),
                                                   value(p, 'title') if 'title' in p else None))
        if method == 'window.validate':
            return dict(window=self.windows.validate(value(p, 'window_id')))
        if method == 'map.list':
            return dict(maps=[inspect_map(key, verify=False)[0] for key in maps()])
        if method == 'map.resource':
            return map_resource(value(p, 'map_id'))
        if method in ('map.info', 'target.list'):
            key = value(p, 'map_id')
            info, targets, _ = inspect_map(key)
            if method == 'map.info':
                return dict(map=info)
            if 'MAP_MISMATCH' in info['issues']:
                raise ApiError('MAP_MISMATCH', '地图和目标文件不匹配')
            return dict(map_id=key, targets=targets)
        if method == 'session.start':
            if s:
                raise ApiError('SESSION_ALREADY_RUNNING', '请先结束当前会话')
            s = Session(self, p)
            self.session, self.last_error = s, None
            self.next_emit.clear()
            try:
                s.thread.start()
            except RuntimeError:
                self.session = None
                raise
            s.state_to('starting')
            return dict(session_id=s.id, state='starting')
        if method == 'session.status':
            return s.snapshot() if s else dict(session_id=None, state='idle', mode=None, window_id=None,
                                               map_id=None, target_id=None, view=None, renderer=None, models={}, task=None,
                                               last_error=self.last_error)
        if method == 'task.current':
            return dict(session_id=s.id if s else None, task=s.task if s else None)
        if not s:
            raise ApiError('SESSION_NOT_RUNNING', '没有活动会话')
        if 'session_id' in METHODS[method] and value(p, 'session_id') != s.id:
            raise ApiError('SESSION_MISMATCH', '会话编号已经过期')
        if method.startswith('navigation.') and s.mode != 'navigation':
            raise ApiError('MODE_MISMATCH', '当前是观测模式')
        if method == 'session.stop':
            return s.stop('requested')
        if method == 'model.status':
            keys = [value(p, 'model', choices=VIEWS)] if 'model' in p else VIEWS
            return dict(session_id=s.id, models={k: s.models[k] for k in keys})
        if method == 'calibration.status':
            if s.calibration is None:
                raise ApiError('MAP_NOT_READY', '地图尚未加载')
            return dict(session_id=s.id, **s.calibration)
        if method == 'calibration.start':
            return s.start_task(value(p, 'type', choices=('camera', 'distance', 'movement')), p)
        if method == 'navigation.check':
            return s.checks(value(p, 'target_id', int, s.tid))
        if method == 'navigation.start':
            return s.start_task('navigation', p)
        if method == 'navigation.status':
            return dict(session_id=s.id, navigation=s.navigation())
        if method == 'task.cancel':
            tid = value(p, 'task_id')
            if not s.task or tid != s.task['task_id']:
                raise ApiError('TASK_NOT_FOUND', '任务不存在或已结束')
            s.cancel('requested')
            return dict(session_id=s.id, task_id=tid, state='cancelling')
        if method == 'display.set_view':
            return s.set_view(value(p, 'view', choices=VIEWS))
        raise AssertionError(method)


def main():
    # Keep native libraries, subprocess diagnostics and the session Tee off the wire.
    # Own a separate reader so an open client pipe cannot lock sys.stdin at shutdown.
    incoming = os.fdopen(os.dup(sys.stdin.fileno()), 'rb')
    wire = os.fdopen(os.dup(sys.stdout.fileno()), 'wb', buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.__stdout__ = sys.stderr
    # The Windows NumPy DLL checks CRT descriptors on import. Initialize it
    # before the reader can block indefinitely on an open JSON input pipe.
    if os.name == 'nt':
        import numpy  # noqa: F401
    inbox = queue.Queue(128)
    outbox = Outbox()
    disconnected = threading.Event()

    def reader():
        try:
            while True:
                line = incoming.readline()
                if not line:
                    break
                if line.strip():
                    inbox.put(line)
        finally:
            inbox.put(None)

    def writer():
        try:
            while True:
                data = outbox.get()
                if data is None:
                    return
                remaining = memoryview(data)
                while remaining:
                    written = wire.write(remaining)
                    if not written:
                        raise BrokenPipeError()
                    remaining = remaining[written:]
        except OSError:
            disconnected.set()

    def send(message):
        if disconnected.is_set():
            return
        data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        try:
            outbox.put((data + '\n').encode('utf-8', 'backslashreplace'), message.get('event'))
        except queue.Full:
            disconnected.set()

    server = Server(send)
    output = threading.Thread(target=writer, daemon=True)
    output.start()
    threading.Thread(target=reader, daemon=True).start()
    server.event('system.ready', None, dict(protocol_version=VERSION))
    try:
        while not server.closing and not disconnected.is_set():
            server.flush_progress()
            try:
                line = inbox.get(timeout=.02)
            except queue.Empty:
                continue
            if line is None:
                break
            server.receive(line)
    finally:
        with server.lock:
            session = server.session
            if session:
                session.stop('disconnected')
        if session:
            session.thread.join()
        if not disconnected.is_set():
            outbox.put(None)
            output.join(timeout=3)


if __name__ == '__main__':
    main()
