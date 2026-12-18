"""Capture once and keep HLoc and YOLO alive in separate environments."""
import argparse
from contextlib import ExitStack
import math
from datetime import datetime
import hashlib
import json
import mmap
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CONFIG = ROOT / '.sky-live.json'
LOG_DIR = ROOT / 'logs'
DATA_DIR = ROOT / 'data'
from tools.live_frame import HEADER, SIZE
DEFAULT_MAPS = ROOT / 'map'
sys.path.insert(0, str(ROOT / 'modules' / 'capture'))
sys.path.insert(0, str(ROOT / 'modules' / 'hloc'))


def reader(process, kind, events):
    for line in process.stdout:
        try:
            events.put(json.loads(line))
        except json.JSONDecodeError:
            print(f'[{kind}] {line.rstrip()}', flush=True)
    events.put({'kind': kind, 'event': 'exited'})


class Tee:
    """Write console output to both the terminal and the session log."""
    def __init__(self, console, log):
        self.console = console
        self.log = log

    def write(self, value):
        self.console.write(value)
        self.log.write(value)
        self.flush()
        return len(value)

    def flush(self):
        self.console.flush()
        self.log.flush()

    def isatty(self):
        return self.console.isatty()

    @property
    def encoding(self):
        return self.console.encoding


def prepare_reference(cloud, images, conda):
    cloud = Path(cloud).resolve()
    images = Path(images).resolve()
    cache_root = cloud.parent / '.hloc-cache'
    if not images.is_dir():
        raise RuntimeError(f'Reference images directory does not exist: {images}')
    command = [conda, 'run', '--no-capture-output', '-n', 'hloc-sky', 'python', '-u',
               str(ROOT / 'modules' / 'hloc' / 'run_hloc.py'), '--prepare', '--ply', str(cloud),
               '--images', str(images), '--cache-root', str(cache_root)]
    print(f'No HLoc cache found for {cloud.parent.name}. Preparing it under {cache_root}', flush=True)
    process = subprocess.Popen([os.environ['COMSPEC'], '/c', *command], cwd=ROOT,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding='utf-8', errors='replace')
    for line in process.stdout:
        print(f'[prepare] {line}', end='', flush=True)
    return_code = process.wait()
    if return_code:
        raise RuntimeError(f'HLoc cache preparation failed with exit code {return_code}')


def prepare_data_directory():
    """Move only known legacy calibration and learning files, preserving newer data."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for source in LOG_DIR.glob('*.json'):
        if not re.fullmatch(r'(?:calibration|visual|forward|(?:forward|orbit)-[0-9a-fA-F]{64})\.json', source.name):
            continue
        destination = DATA_DIR / source.name
        if source.is_file() and not source.is_symlink() and not destination.exists():
            source.rename(destination)
            print(f'[data] 已迁移 {source.name} 到 {DATA_DIR}', flush=True)


def argument_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument('--title', help='Exact window title')
    parser.add_argument('--select-window', action='store_true', help='Always show the window picker')
    parser.add_argument('--reference', type=Path, help='HLoc reference map directory')
    parser.add_argument('--cloud', type=Path, help='Point cloud with matching sparse model and prepared HLoc cache; skips map selection')
    parser.add_argument('--maps-dir', type=Path, default=DEFAULT_MAPS, help='Directory containing map folders')
    parser.add_argument('--gpu-device', default='auto', help='NVIDIA DirectML adapter index (default: first NVIDIA GPU)')
    parser.add_argument('--warmup', type=int, default=30)
    parser.add_argument('--duration', type=float, default=None, help='Stop after this many seconds, for testing')
    parser.add_argument('--navigate-first', action='store_true', help='F9 measures distance and horizontal turn rate in one orbit, F11 averages W,S,W,S speeds with distance checks, F10 navigates to the first yu_jing target')
    parser.add_argument('--yolo-fps', type=int, default=10, help='YOLO prediction rate limit')
    return parser


def main(args=None, *, observer=None):
    parser = argument_parser()
    if args is None:
        args = parser.parse_args()
    if args.yolo_fps <= 0:
        parser.error('--yolo-fps must be positive')
    workers = observer.workers if observer is not None else ('hloc', 'yolo')
    display_enabled = observer is None or observer.display
    show_map = display_enabled and 'hloc' in workers
    show_overlay = display_enabled and 'yolo' in workers
    if args.duration is None:
        args.duration = 0
    if args.navigate_first and args.cloud is None:
        args.cloud = DEFAULT_MAPS / 'yu_jing' / 'fused.ply'
    if args.warmup < 1 or not math.isfinite(args.duration) or args.duration < 0:
        parser.error('warmup must be positive and duration nonnegative')
    import win32api
    import win32con
    import win32gui
    import win32job
    conda = shutil.which('conda.bat')
    if conda is None:
        raise RuntimeError('conda.bat was not found on PATH')
    config = {}
    if CONFIG.exists():
        try:
            saved = json.loads(CONFIG.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            print('窗口配置无法读取，将重新检查可用窗口。', flush=True)
        else:
            if isinstance(saved, dict):
                config = saved
    capture = overlay = mapping = job = mouse = None
    calibration = None
    calibration_status = None
    processes = []
    command_lock = threading.Lock()
    hloc_worker = None
    events = queue.Queue()

    def launch(command, **kwargs):
        process = subprocess.Popen(command, **kwargs)
        try:
            win32job.AssignProcessToJobObject(job, int(process._handle))
        except BaseException:
            process.kill()
            process.wait()
            raise
        processes.append(process)
        return process

    try:
        target = None
        if observer is not None:
            capture = observer.open_source()
        if capture is None:
            from capture import Capture, SOURCE, windows
            from tools.window_selection import open_window, window_problem
            opened = open_window(windows, Capture, lambda item: window_problem(item, SOURCE),
                                 title=args.title, saved=config, navigate=args.navigate_first,
                                 force_select=args.select_window)
            if opened is None:
                print('已取消窗口选择。', flush=True)
                return
            target, capture = opened
            args.title = target[1]
        cloud = reference = store = None
        if 'hloc' in workers:
            from run_hloc import map_reference, ready_reference
            from tools.map_selection import resolve_map, select_map

            selected = (resolve_map(args.cloud, map_reference, ready_reference,
                                    cache_root=args.cloud.resolve().parent / '.hloc-cache') if args.cloud
                        else select_map(args.maps_dir, map_reference, ready_reference,
                                        prepare_missing=lambda cloud, images: prepare_reference(cloud, images, conda)))
            if selected is None:
                print('Map selection cancelled.', flush=True)
                return
            cloud, reference = selected
            if args.reference and args.reference.resolve() != reference:
                raise RuntimeError(f'Reference does not match the selected point cloud. Expected: {reference}')
            if args.navigate_first:
                from skyframework.navigation import read_destination
                destination, cloud_digest = read_destination(ROOT / 'map_targets' / 'yu_jing.json', cloud)
            else:
                with cloud.open('rb') as stream:
                    cloud_digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            from skyframework.calibration_store import CalibrationStore
            if observer is None:
                prepare_data_directory()
            store = CalibrationStore(DATA_DIR, cloud_digest)
            args.cloud = cloud
        if observer is not None:
            observer.start(cloud, reference, show_map, show_overlay, hwnd=target[0] if target else None)
        else:
            window_config = {'title': target[1], 'class': target[2]}
            if args.navigate_first:
                config['navigation_window'] = window_config
            else:
                config.update(window_config)
            if reference is not None:
                config['reference'] = str(reference)
            try:
                CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            except OSError as error:
                print(f'无法保存窗口选择：{error}', flush=True)

        mapping_name = f'SkyLive_{uuid.uuid4().hex}'
        mapping = mmap.mmap(-1, HEADER.size + SIZE, tagname=mapping_name)
        job = win32job.CreateJobObject(None, '')
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)

        if show_overlay:
            from tools.overlay import NavigationStatus, Overlay
            overlay = Overlay()
        child_env = dict(os.environ, PYTHONIOENCODING='utf-8')
        worker = observer.worker_command() if observer is not None else [str(ROOT / 'tools' / 'live_worker.py')]
        for kind in workers:
            env = f'{kind}-sky'
            command = [os.environ['COMSPEC'], '/c', conda, 'run', '--no-capture-output', '-n', env, 'python', '-u', *worker, kind,
                       '--mapping', mapping_name, '--gpu-device', args.gpu_device, '--warmup', str(args.warmup)]
            if kind == 'hloc':
                command.extend(['--reference', str(reference)])
            else:
                command.extend(['--yolo-fps', str(args.yolo_fps)])
            process = launch(command, cwd=ROOT, env=child_env, stdin=subprocess.PIPE if kind == 'hloc' else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
            if kind == 'hloc':
                hloc_worker = process
            threading.Thread(target=reader, args=(process, kind, events), daemon=True).start()

        def send_hloc_command(command):
            with command_lock:
                hloc_worker.stdin.write(json.dumps(command) + '\n')
                hloc_worker.stdin.flush()

        if store is not None:
            store.restore_distance(send_hloc_command)

        if (observer is None and target and 'hloc' in workers
                and os.environ.get('HLOC_LOCAL_REFRESH') != '0'
                and os.environ.get('HLOC_ADAPTIVE_REFRESH') != '0'):
            try:
                from tools.window_mouse import WindowMouse
                mouse = WindowMouse(target[0])
            except Exception as error:
                print(f'鼠标位移不可用，使用视觉预测。{error}', flush=True)

        def publish():
            item = capture.read()
            if item is not None:
                sequence, timestamp, image = item
                path = None
                if mouse is not None:
                    path = mouse.sample(timestamp).get('path_100ms')
                elif observer is not None and 'hloc' in workers:
                    path = observer.mouse_path(timestamp)
                counts = -1.0 if path is None else path
                version = sequence * 2
                mapping.seek(0)
                mapping.write(HEADER.pack(version - 1, timestamp, counts))
                mapping.write(image.tobytes())
                mapping.seek(0)
                mapping.write(HEADER.pack(version, timestamp, counts))

        if show_map:
            command = [os.environ['COMSPEC'], '/c', conda, 'run', '--no-capture-output', '-n', 'hloc-sky', 'python', '-u', str(ROOT / 'tools' / 'map_viewer.py'), '--cloud', str(cloud)]
            viewer = launch(command, cwd=ROOT, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
            threading.Thread(target=reader, args=(viewer, 'map', events), daemon=True).start()

        mode = workers[0]
        f12_down = False
        map_available = show_map
        yolo_available = 'yolo' in workers
        map_ready = False
        yolo_result, yolo_time = [], 0.0
        last_print = 0.0

        def display(message):
            nonlocal map_available
            if map_available and map_ready:
                try:
                    viewer.stdin.write(json.dumps(message) + '\n')
                    viewer.stdin.flush()
                except (OSError, ValueError) as error:
                    map_available = False
                    if observer is not None:
                        raise RuntimeError('Map viewer connection lost') from error
                    print(f'[map] 无法向点云地图发送数据：{error}', flush=True)

        def request_display(mode):
            # Navigation runs on a worker thread. Change both windows in the UI loop.
            events.put({'kind': 'display', 'event': 'mode', 'mode': mode})

        def set_mode(next_mode):
            nonlocal mode, last_print
            if not (yolo_available if next_mode == 'yolo' else map_available):
                print(f'[{next_mode}] 当前显示不可用，请查看工作进程日志。', flush=True)
                return
            mode = next_mode
            last_print = 0.0
            display({'event': 'mode', 'mode': mode})
            print(f'Mode: {mode.upper()}', flush=True)

        def update_live():
            nonlocal f12_down, map_available, map_ready, yolo_available
            nonlocal yolo_result, yolo_time, last_print
            pressed = (show_map and show_overlay
                       and bool(win32api.GetAsyncKeyState(win32con.VK_F12) & 0x8000))
            if pressed and not f12_down:
                set_mode('yolo' if mode == 'hloc' else 'hloc')
            f12_down = pressed
            publish()
            live_events = []
            latest_pose = None
            for _ in range(128):
                try:
                    event = events.get_nowait()
                except queue.Empty:
                    break
                kind, name = event['kind'], event['event']
                if kind == 'display':
                    set_mode(event['mode'])
                    continue
                if args.navigate_first and kind == 'yolo':
                    live_events.append(event)
                if observer is not None:
                    observer.on_event(kind, event)
                if name == 'exited':
                    if kind == 'hloc':
                        raise RuntimeError('HLoc worker exited; see output above')
                    if kind == 'map':
                        map_available = False
                    elif kind == 'yolo':
                        yolo_available = False
                        yolo_result = []
                    print(f'[{kind}] 显示进程已退出，请查看上方日志。', flush=True)
                    if mode == 'yolo' and not yolo_available and map_available:
                        set_mode('hloc')
                    elif mode == 'hloc' and not map_available and yolo_available:
                        set_mode('yolo')
                    continue
                if kind == 'hloc':
                    if name == 'calibration' and event.get('request_id') == 'startup-orbit':
                        if event.get('error'):
                            print(f'[calibration] 忽略无效测距参数：{event["error"]}', flush=True)
                        else:
                            store.saved_revision = event['orbit_revision']
                            print('[calibration] 已恢复镜头距离及左右方位', flush=True)
                        continue
                    live_events.append(event)
                if name == 'loaded':
                    print(f'[{kind}] GPU: {event["device"]}', flush=True)
                elif name == 'warmup' and (event['count'] == 1 or event['count'] % 5 == 0):
                    print(f'[{kind}] warmup {event["count"]}/{event["total"]}', flush=True)
                elif name == 'ready':
                    print(f'[{kind}] ready', flush=True)
                    if kind == 'map':
                        map_ready = True
                        display({'event': 'mode', 'mode': mode})
                elif name == 'result':
                    if kind == 'hloc':
                        latest_pose = event
                    elif kind == 'yolo':
                        yolo_result, yolo_time = event['result'], event['timestamp']
                    if not args.navigate_first and kind == mode and time.monotonic() - last_print >= 1:
                        age = time.monotonic() - event['timestamp']
                        result = event['result']
                        if kind == 'hloc' and result is not None:
                            # Keep camera intrinsics available to navigation, out of session logs.
                            result = {key: value for key, value in result.items() if key != 'focal_px'}
                        if observer is not None and kind == 'yolo':
                            result = f'{len(result or [])} 个检测目标'
                            if show_overlay and win32gui.GetForegroundWindow() != target[0]:
                                result += '（采集窗口在后台，切回前台即可显示检测框）'
                        print(f'[{kind}] frame={event["sequence"]} age={age:.2f}s result={result}', flush=True)
                        last_print = time.monotonic()
            if latest_pose is not None and mode == 'hloc':
                display({'event': 'result', 'timestamp': latest_pose['timestamp'],
                         'result': latest_pose['result']})
            if overlay is not None:
                overlay.update(target[0], mode == 'yolo', yolo_result if time.monotonic() - yolo_time < 1 else [])
            return live_events

        if observer is not None:
            return observer.run(update_live, processes)

        if args.navigate_first:
            from tools.live_navigation import run_navigation
            from skyframework.navigation import ForwardHistory
            from skyframework.calibration_store import VisualHistory
            run_navigation(target[0], update_live, destination, args.duration, send_hloc_command,
                           history=ForwardHistory.shared(DATA_DIR), store=store, request_display=request_display,
                           visual_history=VisualHistory(DATA_DIR))
            return

        from modules.control.calibration import CameraCalibration, RecordedCameraTurn

        def check_calibration_input():
            if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                raise InterruptedError('Camera calibration stopped')
            if win32gui.GetForegroundWindow() != target[0]:
                raise RuntimeError('游戏已失去前台焦点')
            if any(win32api.GetAsyncKeyState(ord(key)) & 0x8000 for key in 'WASD'):
                raise RuntimeError('校准时请松开 WASD，让角色保持原地')

        turn_camera = RecordedCameraTurn(
            lambda delta: win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, delta, 0, 0, 0),
            lambda: calibration.check())

        tilt_camera = RecordedCameraTurn(
            lambda delta: win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, 0, delta, 0, 0),
            lambda: calibration.check(), vertical=True)
        calibration = CameraCalibration(turn_camera, check_calibration_input, send_hloc_command, tilt=tilt_camera)
        print('Loading and warming up. F9 or F11 calibrates camera; Esc cancels calibration; '
              'F12 switches HLoc/YOLO; Ctrl+C exits.', flush=True)
        def save_observation(task):
            if not task.cancelled():
                result = task.result()
                if result is not None:
                    store.save_distance(result)

        ready = False
        start = time.monotonic()
        while not args.duration or time.monotonic() - start < args.duration:
            can_calibrate = (ready and target[2] == 'TgcMainWindow'
                             and win32gui.GetForegroundWindow() == target[0])
            calibrate_down = any(win32api.GetAsyncKeyState(key) & 0x8000 for key in (win32con.VK_F9, win32con.VK_F11))
            if calibration.hotkey(calibrate_down, can_calibrate):
                calibration.pending.add_done_callback(save_observation)
                if calibration_status is None:
                    calibration_status = NavigationStatus(target[0])
                calibration_status.update('镜头自动校准', '等待稳定的相机位姿，请让角色保持原地')
            if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                calibration.cancel()
            for event in update_live():
                calibration.feed(event)
                if event['event'] == 'ready':
                    ready = True
            while not calibration.updates.empty():
                title, detail = calibration.updates.get_nowait()
                calibration_status.update(title, detail)
            time.sleep(0.005)
    finally:
        # Register cleanup before writing reports so an I/O failure cannot orphan workers.
        with ExitStack() as cleanup:
            for resource in (mouse, mapping, overlay, capture):
                if resource is not None:
                    cleanup.callback(resource.close)
            for process in processes:
                cleanup.callback(process.wait, timeout=10)
            if job is not None:
                cleanup.callback(job.Close)
            for resource in (calibration_status, calibration):
                if resource is not None:
                    cleanup.callback(resource.close)
            if observer is not None:
                observer.finish()


def run_logged(args=None, *, observer=None, log_dir=None):
    log_dir = LOG_DIR if log_dir is None else log_dir
    session_started = datetime.now().astimezone()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f'sky-live-{session_started:%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:8]}.log'
    log = log_file.open('x', encoding='utf-8', buffering=1)
    sys.stdout = Tee(sys.__stdout__, log)
    sys.stderr = Tee(sys.__stderr__, log)
    print(f'\n===== Sky live session {session_started.isoformat(timespec="seconds")} =====', flush=True)
    print(f'Full session log: {log_file}', flush=True)
    try:
        return main(args, observer=observer)
    except KeyboardInterrupt:
        print('\nStopped.', flush=True)
        if args is not None:
            raise SystemExit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
    finally:
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__
        log.flush()
        log.close()


if __name__ == '__main__':
    if '--benchmark' in sys.argv[1:]:
        # Compatibility for the original command-line entry point.
        from tests.benchmark import main as run_benchmark
        run_benchmark()
    else:
        run_logged()
