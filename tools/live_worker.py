"""Model worker. Launched in the model's own Conda environment."""
import argparse
from datetime import datetime
import json
import math
import mmap
import queue
import struct
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SIZE = 1280 * 720 * 3
HEADER = struct.Struct('<Qd')
YOLO_FPS = 10


def lower_yolo_gpu_priority():
    """Set the Windows GPU scheduling class for this worker only, before DirectML starts."""
    import ctypes
    below_normal = 1  # D3DKMT_SCHEDULINGPRIORITYCLASS_BELOW_NORMAL
    try:
        set_priority = ctypes.windll.gdi32.D3DKMTSetProcessSchedulingPriorityClass
        set_priority.argtypes = (ctypes.c_void_p, ctypes.c_int)
        set_priority.restype = ctypes.c_long
        status = set_priority(ctypes.c_void_p(-1), below_normal)  # current process
    except (AttributeError, OSError) as error:
        return f'GPU priority unchanged ({error})'
    if status != 0:
        return f'GPU priority unchanged (NTSTATUS {status & 0xffffffff:#010x})'
    return 'GPU priority below normal'


def send(**message):
    print(json.dumps(message, ensure_ascii=False), flush=True)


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


def player_result(pose):
    if pose is None or pose.player is None:
        return None
    return {**pose.player.to_dict(), 'camera_right': list(pose.right)}


def read_commands(stream, commands):
    for line in stream:
        try:
            command = json.loads(line)
        except ValueError:
            continue
        if isinstance(command, dict):
            commands.put(command)


def apply_hloc_command(model, command):
    action = command.get('action')
    request_id = command.get('request_id')
    if not isinstance(request_id, str) or not request_id:
        raise ValueError('Calibration request ID must be a nonempty string')
    if action == 'restore_orbit':
        return model.session.player_tracker.restore_orbit(command.get('orbit'))
    if action == 'switch_orbit_side':
        return model.session.player_tracker.switch_orbit_side(command.get('orbit_revision'))
    if action == 'request_player_position':
        not_before = command.get('not_before')
        if type(not_before) not in (int, float) or not math.isfinite(not_before):
            raise ValueError('Player position request requires a finite capture timestamp')
        model.request_player_position(request_id, not_before)
        return {}
    if action == 'cancel_player_position':
        model.cancel_player_position(request_id)
        return {}
    if action == 'begin_calibration':
        model.begin_player_calibration(request_id)
    elif action == 'cancel_calibration':
        model.cancel_player_calibration(request_id)
    elif action == 'begin_movement_calibration':
        model.begin_player_movement_calibration(request_id)
    elif action == 'complete_movement_calibration':
        model.complete_player_movement_calibration(request_id)
    elif action == 'cancel_movement_calibration':
        model.cancel_player_movement_calibration(request_id)
    else:
        raise ValueError(f'Unknown HLoc command: {action}')
    if action.endswith('_movement_calibration'):
        return model.session.player_tracker.movement_calibration_status()
    return model.session.player_tracker.calibration_status()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('kind', choices=('hloc', 'yolo'))
    parser.add_argument('--mapping', required=True)
    parser.add_argument('--reference')
    parser.add_argument('--zoom-log', type=Path)
    parser.add_argument('--gpu-device', default='auto')
    parser.add_argument('--warmup', type=int, default=30)
    args = parser.parse_args()
    import numpy as np
    import cv2
    from skyframework.core import Frame

    if args.kind == 'hloc':
        from skyframework.adapters import HlocAdapter
        model = HlocAdapter(ROOT / 'modules' / 'hloc', Path(args.reference))
        if model.localizer.device != 'cuda':
            raise RuntimeError('HLoc CUDA GPU is unavailable')
        device = model.localizer.torch.cuda.get_device_name(0)
    else:
        priority = lower_yolo_gpu_priority()
        sys.path.insert(0, str(ROOT / 'modules' / 'yolo'))
        from detect import DirectMLDetector
        from dxgi import adapters
        available = adapters()
        nvidia = [index for index, (_, vendor) in available.items() if vendor == 0x10de]
        if not nvidia:
            raise RuntimeError(f'No NVIDIA discrete GPU found for YOLO; available adapters: {available}')
        if args.gpu_device == 'auto':
            gpu_index = nvidia[0]
        else:
            gpu_index = int(args.gpu_device)
            if gpu_index not in nvidia:
                raise RuntimeError(f'YOLO requires an NVIDIA GPU; available adapters: {available}')
        model = DirectMLDetector('sky.onnx', str(gpu_index))
        device = f'{model.device_name} | sky.onnx input {model.input_shape} | max {YOLO_FPS} FPS | {priority}'
        next_prediction = 0.0
    labels = list(model.names.values()) if args.kind == 'yolo' else None
    send(kind=args.kind, event='loaded', device=device, labels=labels)
    mapping = mmap.mmap(-1, HEADER.size + SIZE, tagname=args.mapping)
    previous = 0
    warmed = 0
    commands = queue.SimpleQueue()
    zoom_log = None
    if args.kind == 'hloc':
        if args.zoom_log is not None:
            zoom_log = ZoomLog(args.zoom_log)
            model.session.zoom_log = zoom_log
        threading.Thread(target=read_commands, args=(sys.stdin, commands), daemon=True).start()
    try:
        while True:
            if args.kind == 'yolo':
                # Wait before copying the latest frame. Never queue or replay skipped frames.
                delay = next_prediction - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                    continue
            while not commands.empty():
                command = commands.get_nowait()
                try:
                    status = apply_hloc_command(model, command)
                except ValueError as error:
                    send(kind='hloc', event='calibration', request_id=command.get('request_id'), error=str(error))
                else:
                    send(kind='hloc', event='calibration', request_id=command['request_id'], **status)
            mapping.seek(0)
            version, timestamp = HEADER.unpack(mapping.read(HEADER.size))
            if version == previous or version == 0 or version & 1:
                time.sleep(0.005)
                continue
            data = mapping.read(SIZE)
            mapping.seek(0)
            if HEADER.unpack(mapping.read(HEADER.size))[0] != version:
                continue
            previous = version
            image = np.frombuffer(data, dtype=np.uint8).reshape((720, 1280, 3))
            frame = Frame(version // 2, timestamp, image)
            if args.kind == 'hloc':
                if warmed < args.warmup:
                    model.localizer.locate(image)
                    model.localizer.torch.cuda.synchronize()
                    result = None
                else:
                    pose = model.update(frame)
                    result = player_result(pose)
                    if result is not None:
                        result['focal_px'] = float(model.session.active.camera.params[0])
                        result['position_fix_id'] = model.session.position_fix_id
                        if result['position_fix_id'] or result['calibration_state'] == 'complete':
                            result['orbit_model'] = model.session.player_tracker.export_orbit()
            else:
                bgr = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
                next_prediction = time.perf_counter() + 1 / YOLO_FPS
                result = model.predict(bgr)
            if warmed < args.warmup:
                warmed += 1
                send(kind=args.kind, event='warmup', count=warmed, total=args.warmup)
                if warmed == args.warmup:
                    send(kind=args.kind, event='ready')
            else:
                send(kind=args.kind, event='result', sequence=frame.sequence, timestamp=timestamp, result=result)
    finally:
        mapping.close()
        if args.kind == 'hloc':
            model.close()
        if zoom_log is not None:
            zoom_log.close()


if __name__ == '__main__':
    main()
