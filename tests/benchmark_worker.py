"""Attach timing and HLoc diagnostics only to performance-test workers."""
from datetime import datetime
import json
from pathlib import Path
import sys
from threading import Lock
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import live_worker


class ZoomLog:
    """Write one line per map match without sending estimates to the live event queue."""
    def __init__(self, path):
        self.stream = None
        try:
            self.stream = path.open('x', encoding='utf-8', buffering=1)
        except OSError as error:
            print(f'无法创建变焦记录 {error}', file=sys.stderr, flush=True)

    def __call__(self, sample):
        if self.stream is None:
            return
        captured = datetime.fromtimestamp(time.time() - (time.monotonic() - sample['timestamp'])).astimezone()
        try:
            self.stream.write(json.dumps({'captured_at': captured.isoformat(timespec='milliseconds'), **sample},
                                         allow_nan=False, separators=(',', ':')) + '\n')
        except (OSError, ValueError) as error:
            print(f'变焦记录已停止 {error}', file=sys.stderr, flush=True)
            self.close()

    def close(self):
        if self.stream is not None:
            try:
                self.stream.close()
            except OSError:
                pass
            self.stream = None


class SessionTrace:
    """One match in flight per session, including deferred foreground replay."""
    def __init__(self, session):
        self.session = session
        self.lock = Lock()
        self.events = []
        self.request_id = None

    def __call__(self, event, sequence, **data):
        # Both threads append here. Never serialize or touch disk in the replay loop.
        with self.lock:
            if event == 'request':
                self.request_id = sequence
            if data.get('stage') != 'live':
                data['request_id'] = self.request_id
            self.events.append(dict(event=event, sequence=sequence, at=time.perf_counter(), **data))

    def drain(self):
        with self.lock:
            events, self.events = self.events, []
        active = self.session.active
        pose = getattr(active, 'pose', None)
        rotation = pose.rotation.matrix() if pose is not None else None
        return dict(sequence=self.session.sequence, active_points=len(active.pixels) if active is not None else 0,
                    cam_from_world=rotation.tolist() if rotation is not None else None, events=events,
                    forecast=getattr(self.session, 'forecast', None))


class WorkerObserver:
    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.zoom_log = None
        self.trace = None

    def on_model(self, kind, model):
        if kind == 'hloc':
            self.trace = SessionTrace(model.session)
            model.session.trace = self.trace
            self.zoom_log = ZoomLog(self.run_dir / 'hloc.zoom.jsonl')
            if self.zoom_log.stream is not None:
                model.session.zoom_log = self.zoom_log

    def before_frame(self):
        self.started = time.perf_counter()

    def result_fields(self):
        fields = dict(processed_at=time.monotonic(),
                      processing_ms=(time.perf_counter() - self.started) * 1000)
        if self.trace is not None:
            fields['tracking'] = self.trace.drain()
        return fields

    def close(self):
        if self.zoom_log is not None:
            self.zoom_log.close()


if __name__ == '__main__':
    observer = WorkerObserver(Path(sys.argv[1]))
    try:
        live_worker.main(sys.argv[2:], observer=observer)
    finally:
        observer.close()
