"""Optional Windows/GPU smoke test: python -m tests.smoke_ui_rendering in sky-capture.

Use a local map image, a test-only window and temporary settings. No game input or game capture.
"""
import json
import os
from pathlib import Path
import queue
import tempfile
import time
from unittest.mock import patch

from tools import live
from tools.ui_api import Server, STREAMS


def run():
    import capture
    import cv2
    import win32con
    import win32gui

    image = next((live.DEFAULT_MAPS / 'yu_jing' / 'images').rglob('*.jpg'))
    rgb = cv2.cvtColor(cv2.resize(cv2.imread(str(image)), capture.OUTPUT), cv2.COLOR_BGR2RGB)

    class Source:
        sequence = 0
        last = 0

        def __init__(self, hwnd):
            assert hwnd == target

        def read(self):
            now = time.monotonic()
            if now - self.last < .05:
                return None
            self.last = now
            self.sequence += 1
            return self.sequence, now, rgb

        def close(self):
            pass

    incoming = queue.SimpleQueue()
    api = Server(lambda m: incoming.put(json.loads(json.dumps(m, allow_nan=False))))
    counter = 0

    def call(method, **params):
        nonlocal counter
        counter += 1
        request = dict(type='request', id=str(counter), method=method, params=params)
        with api.lock:
            api.receive(json.dumps(request).encode())
            while True:
                response = incoming.get(timeout=3)
                if response['type'] == 'response':
                    assert response['success'], response
                    return response['result']

    title = f'Overlay test {os.getpid()}'
    target = win32gui.CreateWindowEx(win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE,
        'STATIC', title, win32con.WS_POPUP, -16000, -16000, *capture.SOURCE, 0, 0, 0, None)
    win32gui.ShowWindow(target, win32con.SW_SHOWNOACTIVATE)
    try:
        with (tempfile.TemporaryDirectory() as tmp, patch('capture.Capture', Source),
              patch.object(live, 'CONFIG', Path(tmp)/'settings.json'),
              patch.object(live, 'DATA_DIR', Path(tmp)/'data'), patch.object(live, 'LOG_DIR', Path(tmp)/'logs'),
              patch.dict(os.environ, HLOC_LOCAL_REFRESH='0'), patch('win32api.GetAsyncKeyState', return_value=0)):
            info = call('window.detect', mode='observe', title=title)['window']
            assert call('map.resource', map_id='yu_jing')['cloud_path'] == 'map/yu_jing/fused.ply'
            call('event.subscribe', subscriptions=[dict(event=name) for name in STREAMS])
            for renderer in ('client', 'none'):
                sid = call('session.start', mode='observe', window_id=info['window_id'], map_id='yu_jing',
                           display=dict(renderer=renderer), runtime=dict(warmup_frames=1))['session_id']
                session = api.session
                try:
                    seen = set()
                    deadline = time.monotonic() + 100
                    while time.monotonic() < deadline and (seen != set(STREAMS) or session.state != 'running'):
                        win32gui.PumpWaitingMessages()
                        api.flush_progress()
                        try:
                            message = incoming.get(timeout=.05)
                        except queue.Empty:
                            continue
                        event = message['event']
                        assert event not in ('model.error','system.error','session.stopped'), message
                        if event in STREAMS:
                            assert message['session_id'] == sid
                            seen.add(event)
                    assert seen == set(STREAMS) and session.state == 'running', (seen, session.state)
                    assert not session.viewer_ready and not session.viewer_failed
                    if renderer == 'client':
                        for view in ('yolo','hloc'):
                            call('display.set_view',session_id=sid, view=view)
                    assert call('session.status')['renderer'] == renderer
                finally:
                    if api.session:
                        call('session.stop', session_id=sid)
                    session.thread.join(20)
                    assert not session.thread.is_alive()
                print(f'PASS {renderer} with both real workers, geometry, and clean shutdown')
    finally:
        win32gui.DestroyWindow(target)


if __name__ == '__main__':
    run()
