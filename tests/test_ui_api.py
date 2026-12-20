"""Protocol contract tests. No game input, GPU or live desktop is needed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools.ui_api import DEFAULT_EVENTS, METHODS, RATES, Server, Outbox
from tools.ui_session import Session


ROOT = Path(__file__).resolve().parents[1]


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.messages = []
        self.api = Server(lambda m: self.messages.append(json.loads(json.dumps(m, allow_nan=False))))
        self.calls = set()
        self.win = dict(window_id='w1', title='游戏', class_name='TgcMainWindow',
                        capturable=True, foreground=True, reason=None)
        self.api.windows = Mock()
        self.api.windows.validate.return_value = self.api.windows.detect.return_value = self.win
        self.api.windows.select.return_value = (self.win, (42, '游戏', 'TgcMainWindow'))
        self.api.windows.list.return_value = [self.win]
        self.api.windows.geometry.return_value = dict(x=40, y=60, width=1920, height=1080,
                                                      dpi=120, visible=True, minimized=False)
        targets = [dict(id=i, name='candle', condition='zoom', supported=i == 1, position=[1, 2, 3])
                   for i in (1, 2)]
        info = dict(reference_ready=True, issues=[])
        for target in ('tools.ui_api.inspect_map', 'tools.ui_session.inspect_map'):
            self.enterContext(patch(target, return_value=(info, targets, Path('fake.ply'))))
        self.enterContext(patch('tools.ui_api.maps', return_value=['yu_jing']))
        self.inputs = self.enterContext(patch.object(Session, 'inputs', return_value=(True, True)))
        self.enterContext(patch.dict(os.environ))
        self.release = threading.Event()
        self.enterContext(patch('tools.live.run_logged', side_effect=lambda *a, **kw: self.release.wait(15)))
        self.addCleanup(self.cleanup_session)
        self.store = SimpleNamespace(saved_revision=None, rates={}, movement=None)

    def cleanup_session(self):
        s = self.api.session
        self.release.set()
        if s:
            s.thread.join(2)
            self.assertFalse(s.thread.is_alive())

    def call(self, method, expected=None, **params):
        self.calls.add(method)
        before = len(self.messages)
        rid = str(before)
        self.api.receive(json.dumps(dict(type='request', method=method, id=rid, params=params)).encode())
        response = self.messages[before]
        self.assertEqual((response['type'], response['id']), ('response', rid))
        self.assertEqual(response['success'], expected is None, response)
        if expected:
            self.assertEqual(response['error']['code'], expected)
        else:
            return response['result']

    def start(self, mode='navigation', **kwargs):
        self.sid = self.call('session.start', mode=mode, map_id='yu_jing', **kwargs)['session_id']
        s = self.api.session
        s.open_capture(Mock())
        s.mapped(self.store, None)
        if s.renderer == 'builtin':
            s.worker(dict(kind='map', event='ready'))
        self.assertEqual(s.state, 'loading')
        s.worker(dict(kind='hloc', event='warmup', count=10, total=30))
        s.worker(dict(kind='hloc', event='ready'))
        self.assertEqual(s.state, 'warming_up')
        s.worker(dict(kind='yolo', event='loaded', labels=['Interaction', 'player', 'candle']))
        s.worker(dict(kind='yolo', event='ready'))
        self.assertEqual(s.state, 'running')
        return s

    def events(self, name):
        return [m['data'] for m in self.messages if m.get('event') == name]

    def test_all_methods_and_lifecycle(self):
        self.assertTrue(self.call('system.ping')['pong'])
        self.assertEqual(self.call('system.info')['state'], 'idle')
        caps = self.call('system.capabilities')
        self.assertEqual(len(caps['methods']), 25)
        self.assertEqual(caps['renderers'], ['builtin', 'client', 'none'])
        self.assertEqual(caps['default_events'], list(DEFAULT_EVENTS))
        self.assertEqual(caps['optional_events'], list(RATES))
        self.call('event.subscribe', subscriptions=[dict(event=k) for k in RATES])
        self.call('window.list')
        self.call('window.detect', mode='observe')
        self.call('window.validate', window_id='w1')
        self.call('map.list')
        self.call('map.info', map_id='yu_jing')
        with (tempfile.TemporaryDirectory() as tmp, patch('tools.live.ROOT', Path(tmp)),
              patch('tools.live.DEFAULT_MAPS', Path(tmp) / 'map')):
            directory = Path(tmp) / 'map' / 'yu_jing'
            directory.mkdir(parents=True)
            self.call('map.resource', 'MAP_NOT_FOUND', map_id='../yu_jing')
            self.call('map.resource', 'MAP_NOT_READY', map_id='yu_jing')
            (directory / 'fused.ply').touch()
            self.assertEqual(self.call('map.resource', map_id='yu_jing')['cloud_path'], 'map/yu_jing/fused.ply')
        self.assertFalse(self.call('target.list', map_id='yu_jing')['targets'][1]['supported'])
        s = self.start()
        sid = self.sid
        self.assertEqual(self.call('session.status')['session_id'], sid)
        self.assertEqual(list(self.call('model.status', model='hloc')['models']), ['hloc'])
        self.assertFalse(self.call('calibration.status')['movement']['available'])
        self.assertIn('MOVEMENT_NOT_CALIBRATED', self.call('navigation.check')['reasons'])
        self.call('calibration.start', type='movement', session_id=sid)
        self.assertEqual(s.poll(None, False, False), 'movement')
        s.progress('measuring_movement', '移动', current=1)
        self.store.movement = SimpleNamespace(speed=1.0, offset=0)
        s.finish(self.store.movement)
        self.assertTrue(self.events('calibration.changed')[-1]['movement']['available'])
        self.assertTrue(self.call('navigation.check')['available'])
        self.inputs.return_value = False, True
        tid = self.call('navigation.start', session_id=sid, execution=dict(wait_for_focus=True))['task_id']
        s.poll(None, False, False)
        self.assertEqual(self.call('task.current')['task']['state'], 'waiting')
        self.inputs.return_value = True, True
        self.assertEqual(s.poll(None, False, False), 'navigation')
        s.progress('hloc_moving', '移动', step=2, distance=1.5)
        self.assertEqual(self.call('navigation.status')['navigation']['remaining_distance'], 1.5)
        self.call('display.set_view', session_id=sid, view='yolo')
        s.apply_view(s.view_changed)
        self.assertEqual(self.events('display.changed')[-1]['view'], 'yolo')
        self.call('task.cancel', session_id=sid, task_id=tid)
        s.finish()
        self.assertEqual(self.events('task.cancelled')[-1]['reason'], 'requested')
        self.call('event.unsubscribe', events=['log.message'])
        self.call('session.stop', session_id=sid)
        self.cleanup_session()
        self.assertEqual(self.events('session.stopped'), [{'reason': 'requested'}])
        self.call('system.shutdown')
        self.assertEqual(self.calls, set(METHODS))
        seq = [m['seq'] for m in self.messages if m['type'] == 'event']
        self.assertEqual(seq, list(range(1, len(seq)+1)))

    def test_client_streams_independent_of_view_and_task(self):
        self.call('event.subscribe', subscriptions=[dict(event=k, max_fps=1) for k in
                  ('window.geometry_changed', 'hloc.result', 'yolo.result')])
        s = self.start(display=dict(renderer='client'))
        self.assertFalse(s.viewer_ready)
        self.assertEqual(self.events('window.changed')[0]['window']['hwnd'], 42)
        self.assertEqual(self.events('window.geometry_changed')[0]['dpi'], 120)
        self.assertEqual(self.call('session.status')['renderer'], 'client')
        self.call('display.set_view', session_id=s.id, view='yolo')
        self.call('display.set_view', session_id=s.id, view='hloc')
        pose = dict(position=[1,2,3], direction=[0,0,1], orbit_model='private')
        s.worker(dict(kind='hloc', event='result', sequence=1, timestamp=time.monotonic(), result=pose))
        self.assertTrue(self.events('hloc.result')[0]['localized'])
        self.assertNotIn('orbit_model', self.events('hloc.result')[0])
        with patch.dict(sys.modules, capture=SimpleNamespace(OUTPUT=(1280,720))):
            s.worker(dict(kind='yolo', event='result', sequence=1, timestamp=time.monotonic(), result=[]))
        self.assertEqual(self.events('yolo.result')[0]['width'],1280)
        for seq in (2,3):
            s.worker(dict(kind='hloc', event='result', sequence=seq, timestamp=time.monotonic(), result=None))
        s.emit('task.cancelled', task_id='t')
        self.api.next_emit['hloc.result'] = 0
        self.api.flush_progress()
        self.assertEqual([d['frame_id'] for d in self.events('hloc.result')], [1,3])
        self.assertFalse(self.events('hloc.result')[-1]['localized'])
        self.call('event.unsubscribe', events=['hloc.result'])
        s.worker(dict(kind='hloc', event='result', sequence=4, timestamp=time.monotonic(), result=pose))
        self.assertNotIn('hloc.result', self.api.latest)
        self.assertEqual(len(self.events('hloc.result')),2)

    def test_client_receives_grouped_boxes_with_lock_and_unchanged_raw_detections(self):
        from skyframework.visual_navigation import candle_overlay

        self.call('event.subscribe', subscriptions=[dict(event='yolo.result', max_fps=1)])
        s = self.start(display=dict(renderer='client'))
        raw = [dict(label='small_red_candle', score=.8, xyxy=[x, 360, x+10, 375])
               for x in (618, 623, 628)]
        display = candle_overlay(raw)
        self.assertEqual(display, [dict(raw[0], xyxy=[618, 360, 638, 375])])
        frame = dict(kind='yolo', event='result', sequence=7, timestamp=time.monotonic(),
                     result=raw, overlay=[dict(display[0], locked=True)])
        with patch.dict(sys.modules, capture=SimpleNamespace(OUTPUT=(1280,720))):
            s.worker(frame)
            s.worker(dict(frame, sequence=8))
        data, = self.events('yolo.result')
        self.assertEqual(data['frame_id'], 7)
        self.assertEqual(data['detections'], raw)
        self.assertEqual(data['overlay'], frame['overlay'])
        self.assertIn('yolo.result', self.api.latest)
        s.emit('task.cancelled', task_id='t')
        self.assertNotIn('yolo.result', self.api.latest)

    def test_headless_and_late_geometry(self):
        self.call('session.start', 'INVALID_PARAMS', mode='navigation', display=dict(renderer='invalid'))
        s = self.start(display=dict(renderer='none'))
        self.call('display.set_view','VIEW_UNAVAILABLE',session_id=s.id,view='yolo')
        self.assertFalse(self.events('window.geometry_changed'))
        self.call('event.subscribe',subscriptions=[dict(event='window.geometry_changed')])
        s.sync_geometry()
        s.next_geometry = 0
        s.sync_geometry()
        self.assertEqual(len(self.events('window.geometry_changed')),1)
        self.api.windows.geometry.return_value = dict(self.api.windows.geometry.return_value, x=-100)
        s.next_geometry = 0
        self.api.next_emit['window.geometry_changed'] = 0
        s.sync_geometry()
        self.assertEqual(self.events('window.geometry_changed')[-1]['x'],-100)

    def test_invalid_messages_and_atomic_subscriptions(self):
        for bad in [b'{', b'{"id":"a","id":"b"}', b'NaN', b'1e999', b'\xff']:
            self.api.receive(bad)
            self.assertEqual(self.messages[-1]['error']['code'], 'INVALID_JSON')
        self.call('unknown', 'METHOD_NOT_FOUND')
        self.call('window.detect', 'INVALID_PARAMS', mode='x')
        self.call('session.start', 'INVALID_PARAMS', mode='navigation', runtime=dict(yolo_fps=True))
        self.call('session.start', 'INVALID_PARAMS', mode='observe')
        self.call('session.start', 'NOT_SUPPORTED', mode='navigation', target_id=2)
        self.call('session.start', 'TARGET_NOT_FOUND', mode='navigation', target_id=999)
        self.call('event.subscribe', 'EVENT_NOT_SUPPORTED', subscriptions=[
            dict(event='log.message'), dict(event='task.failed')])
        self.assertEqual(self.api.subscriptions, {})
        self.call('event.subscribe', 'INVALID_PARAMS', subscriptions=[dict(event='log.message', max_fps=0)])
        self.call('session.stop', 'SESSION_NOT_RUNNING', session_id='s')
        self.call('system.ping')

    def test_recheck_and_cancel_on_focus_loss(self):
        s = self.start()
        self.call('session.start', 'SESSION_ALREADY_RUNNING', mode='navigation')
        self.call('session.stop', 'SESSION_MISMATCH', session_id='old')
        self.call('calibration.start', 'MODE_MISMATCH', session_id=s.id, type='camera')
        self.inputs.return_value = False, True
        self.call('calibration.start', 'GAME_NOT_FOREGROUND', session_id=s.id, type='distance')
        self.call('calibration.start', session_id=s.id, type='distance', execution=dict(wait_for_focus=True))
        self.call('calibration.start', 'TASK_BUSY', session_id=s.id, type='distance')
        self.call('task.cancel', 'TASK_NOT_FOUND', session_id=s.id, task_id='old')
        s.poll(None, False, False)
        s.deadline = 0
        s.poll(None, False, False)
        self.assertEqual(self.events('task.failed')[-1]['error']['code'], 'TIMEOUT')
        self.inputs.return_value = True, True
        self.assertEqual(s.poll('distance', False, False), 'distance')
        self.assertEqual(s.task['source'], 'hotkey')
        self.inputs.return_value = False, True
        s.poll(None, False, True)
        s.finish(error=InterruptedError())
        self.assertEqual(self.events('task.cancelled')[-1]['reason'], 'focus_lost')
        self.assertFalse(s.task)

    def test_observation_and_degraded_session(self):
        s = self.start('observe')
        self.call('navigation.start', 'MODE_MISMATCH', session_id=s.id)
        s.worker(dict(kind='yolo', event='exited'))
        self.assertEqual(s.state, 'degraded')
        self.call('display.set_view', 'VIEW_UNAVAILABLE', session_id=s.id, view='yolo')
        self.call('calibration.start', session_id=s.id, type='camera')
        self.assertEqual(s.poll(None, False, False), 'camera')
        s.finish(2.3)
        self.assertEqual(self.events('task.completed')[-1]['result'], dict(distance=2.3))
        self.call('system.shutdown')
        self.cleanup_session()
        self.assertEqual(self.events('session.stopped')[-1]['reason'], 'shutdown')

    def test_throttling_keeps_latest_and_never_replays_after_terminal(self):
        s = self.start()
        self.call('event.subscribe', subscriptions=[dict(event='calibration.progress', max_fps=1)])
        self.assertEqual(s.poll('movement', False, False), 'movement')
        for count in (1, 2, 3):
            s.progress('measuring_movement', '移动', current=count)
        self.api.next_emit['calibration.progress'] = 0
        self.api.flush_progress()
        s.progress('measuring_movement', '移动', current=4)
        s.finish(error=RuntimeError('invalid measurement'))
        self.api.next_emit['calibration.progress'] = 0
        self.api.flush_progress()
        self.assertEqual([e['current'] for e in self.events('calibration.progress')], [1, 3])

    @unittest.skipUnless(sys.platform == 'win32', 'Win32 navigation loop')
    def test_json_reaches_real_navigation_loop_without_keyboard_input(self):
        from tools import live_navigation
        s = self.start()
        self.store.movement = SimpleNamespace(speed=1.0, offset=0.0)
        self.call('navigation.start', session_id=s.id, target_id=1)
        first = True

        def tick():
            nonlocal first
            if first:
                first = False
                return [dict(kind='hloc', event='ready'), dict(kind='yolo', event='ready')]
            if self.events('task.completed'):
                s.stop('requested')
            return []

        with (patch('win32api.GetAsyncKeyState', return_value=0),
              patch('win32gui.GetForegroundWindow', return_value=42),
              patch.object(live_navigation, 'RecordedCameraTurn'),
              patch.object(live_navigation, 'navigate_forward') as cruise,
              patch.object(live_navigation, 'approach', return_value=[]),
              patch.object(live_navigation, 'finish_visual_navigation') as interact):
            live_navigation.run_navigation(42, tick, SimpleNamespace(**s.targets[0]), 1, Mock(),
                history=Mock(short=[], long=[]), store=self.store, report_status=Mock(),
                set_mode=Mock(return_value='hloc'), ui=s)
        cruise.assert_called_once()
        interact.assert_called_once()
        self.assertEqual(self.events('task.started')[0]['task']['source'], 'api')
        self.assertTrue(self.events('task.completed')[0]['result']['localization_recovered'])


class TransportTests(unittest.TestCase):
    def test_published_contract_and_rendering_examples(self):
        messages = []
        for path in ('SkyFramework-UI-API-v1.md', 'SkyFramework-Rendering-API-v1.1.md'):
            blocks = (ROOT / 'docx' / path).read_text(encoding='utf-8').split('```jsonl')[1:]
            self.assertTrue(blocks)
            for block in blocks:
                messages.extend(json.loads(line) for line in block.split('```')[0].splitlines() if line.strip())
        methods = {m['method'] for m in messages if m['type'] == 'request'}
        self.assertEqual(methods, set(METHODS))
        caps = next(m['result'] for m in messages if 'methods' in m.get('result', {}))
        expected = Server(None).dispatch('system.capabilities', {})
        self.assertEqual(caps, json.loads(json.dumps(expected)))
        self.assertTrue(set(RATES) <= {m.get('event') for m in messages})

    def test_slow_transport_replaces_only_frames_in_sequence_order(self):
        out = Outbox()
        out.put(1, 'hloc.result')
        out.put(2, 'task.completed')
        for i in range(3,1000):
            out.put(i, 'hloc.result')
        out.put(1000)
        self.assertEqual([out.get() for _ in range(3)], [2,999,1000])

    def test_interactive_json_and_shutdown_with_stdin_open(self):
        with subprocess.Popen([sys.executable, '-u', '-m', 'tools.ui_api'], cwd=ROOT,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            timeout = threading.Timer(15, p.kill)
            timeout.start()
            try:
                self.assertEqual(json.loads(p.stdout.readline())['event'], 'system.ready')
                methods = ['system.ping', 'system.shutdown']
                if sys.platform == 'win32' and (ROOT / 'modules/capture/capture.py').is_file():
                    methods.insert(1, 'window.list')
                for name in methods:
                    p.stdin.write(json.dumps(dict(id=name, method=name, type='request')).encode() + b'\r\n')
                    p.stdin.flush()
                    msg = json.loads(p.stdout.readline())
                    self.assertEqual(msg['id'], name)
                    self.assertTrue(msg['success'], msg)
                self.assertEqual(p.wait(timeout=5), 0)
            finally:
                timeout.cancel()
                if p.poll() is None:
                    p.kill()
