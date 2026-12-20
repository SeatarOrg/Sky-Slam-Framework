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
from skyframework.visual_navigation import MAX_AGE, candle_overlay
DEFAULT_MAPS = ROOT / 'map'
sys.path.insert(0, str(ROOT / 'modules' / 'capture'))
sys.path.insert(0, str(ROOT / 'modules' / 'hloc'))


def overlay_frame(now, latest, tracked):
    # The navigation thread processes frames just after the UI receives them.
    # Use its complete snapshot so a lock never colours a different frame.
    if tracked is not None and 0 <= now - tracked['timestamp'] <= MAX_AGE:
        return tracked
    if latest is not None and now - latest['timestamp'] < 1:
        return latest


def reader(process, kind, events):
    for line in process.stdout:
        try:
            events.put(json.loads(line))
        except json.JSONDecodeError:
            print(f'[{kind}] {line.rstrip()}', flush=True)
    events.put({'kind': kind, 'event': 'exited'})


class Tee:
    """Write console output to both the terminal and the session log."""
    def __init__(self, console, log, ui=None, level='info'):
        self.console = console
        self.log = log
        self.ui = ui
        self.level = level

    def write(self, value):
        self.console.write(value)
        self.log.write(value)
        if self.ui and value.strip():
            self.ui.emit('log.message', level=self.level, component='live', message=value.strip())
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


def main(args=None, *, observer=None, ui=None):
    parser = argument_parser()
    if args is None:
        args = parser.parse_args()
    if args.yolo_fps <= 0:
        parser.error('--yolo-fps must be positive')
    workers = observer.workers if observer is not None else ('hloc', 'yolo')
    display_enabled = (observer is None or observer.display) and (ui is None or ui.renderer == 'builtin')
    client_display = ui is not None and ui.renderer == 'client'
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
    capture = yolo_window = console = navigation_status = mapping = job = mouse = None
    calibration = None
    viewer = None
    map_ready = False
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
            if ui:
                opened = ui.open_capture(Capture)
            else:
                opened = open_window(windows, Capture, lambda item: window_problem(item, SOURCE),
                                     title=args.title, saved=config,
                                     navigate=args.navigate_first,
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
            if ui:
                if ui.stop_reason:
                    return
                ui.mapped(store, destination if args.navigate_first else None)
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

        if display_enabled and target is not None:
            from tools.overlay import ConsoleDisplay, NavigationStatus
            console = ConsoleDisplay(target[0])
            console.append('会话已启动 · ' + ('导航' if args.navigate_first else '观测'))
            if observer is None:
                navigation_status = NavigationStatus(target[0])
                navigation_status.update('正在启动导航' if args.navigate_first else '正在启动观测',
                                         '等待 HLoc 加载')
        if show_overlay and target is not None:
            from modules.yolo.window import YoloWindow
            yolo_window = YoloWindow(target[0])
        child_env = dict(os.environ, PYTHONIOENCODING='utf-8')
        worker = observer.worker_command() if observer is not None else [str(ROOT / 'tools' / 'live_worker.py')]
        for kind in workers:
            if ui and ui.stop_reason:
                return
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
            try:
                item = capture.read()
            except Exception as exc:
                if ui:
                    raise ui.lost(exc) from exc
                raise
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
            command = [os.environ['COMSPEC'], '/c', conda, 'run', '--no-capture-output', '-n', 'hloc-sky', 'python', '-u', str(ROOT / 'modules' / 'hloc' / 'window.py'), '--cloud', str(cloud)]
            if target is not None:
                command.extend(['--target', str(target[0])])
            viewer = launch(command, cwd=ROOT, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
            threading.Thread(target=reader, args=(viewer, 'map', events), daemon=True).start()

        mode = ui.view if ui else workers[0]
        f12_down = False
        map_available = show_map or client_display
        yolo_available = 'yolo' in workers
        latest_yolo = None
        published_yolo = -1
        tracked_overlay = None
        last_print = 0.0

        def set_overlay(snapshot):
            nonlocal tracked_overlay
            tracked_overlay = snapshot

        def display(message):
            nonlocal map_available
            if map_available and map_ready:
                try:
                    viewer.stdin.write(json.dumps(message) + '\n')
                    viewer.stdin.flush()
                except (OSError, ValueError) as error:
                    map_available = False
                    if ui:
                        ui.worker(dict(kind='map', event='exited'))
                    if observer is not None:
                        raise RuntimeError('Map viewer connection lost') from error
                    print(f'[map] 无法向点云地图发送数据：{error}', flush=True)

        def set_mode(next_mode, source='navigation'):
            nonlocal mode, last_print
            previous = mode
            if next_mode == mode or (ui and ui.renderer == 'none'):
                return previous
            if not (yolo_available if next_mode == 'yolo' else map_available):
                print(f'[{next_mode}] 当前显示不可用，请查看工作进程日志。', flush=True)
                return previous
            mode = next_mode
            if ui:
                ui.view_changed(mode, source)
            last_print = 0.0
            display({'event': 'mode', 'mode': mode})
            print(f'Mode: {mode.upper()}', flush=True)
            return previous

        def update_live():
            nonlocal f12_down, map_available, map_ready, yolo_available
            nonlocal latest_yolo, published_yolo, last_print
            if ui:
                ui.apply_view(set_mode)
                ui.sync_geometry()
            pressed = ((client_display or (show_map and show_overlay))
                       and bool(win32api.GetAsyncKeyState(win32con.VK_F12) & 0x8000))
            if pressed and not f12_down:
                set_mode('yolo' if mode == 'hloc' else 'hloc', 'hotkey')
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
                if ui and not (kind == 'yolo' and name == 'result'):
                    ui.worker(event)
                if args.navigate_first and kind == 'yolo':
                    live_events.append(event)
                if observer is not None:
                    observer.on_event(kind, event)
                if name == 'exited':
                    if console:
                        console.append(f'{kind.upper()} · 显示进程已退出', console.WARNING)
                    if kind == 'hloc':
                        raise RuntimeError('HLoc worker exited; see output above')
                    if kind == 'map':
                        map_available = False
                    elif kind == 'yolo':
                        yolo_available = False
                        latest_yolo = None
                    print(f'[{kind}] 显示进程已退出，请查看上方日志。', flush=True)
                    if mode == 'yolo' and not yolo_available and map_available:
                        set_mode('hloc', 'fallback')
                    elif mode == 'hloc' and not map_available and yolo_available:
                        set_mode('yolo', 'fallback')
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
                    if console:
                        console.append(f'{kind.upper()} · GPU 已连接')
                elif name == 'warmup' and (event['count'] == 1 or event['count'] % 5 == 0):
                    print(f'[{kind}] warmup {event["count"]}/{event["total"]}', flush=True)
                    if console:
                        console.append(f'{kind.upper()} · 预热 {event["count"]}/{event["total"]}')
                elif name == 'ready':
                    print(f'[{kind}] ready', flush=True)
                    if console:
                        console.append(f'{kind.upper()} · 已就绪', console.READY)
                    if kind == 'map':
                        map_ready = True
                        display({'event': 'mode', 'mode': mode})
                elif name == 'result':
                    if kind == 'hloc':
                        latest_pose = event
                    elif kind == 'yolo':
                        latest_yolo = dict(event, overlay=candle_overlay(event['result']))
                    if not args.navigate_first and kind == mode and time.monotonic() - last_print >= 1:
                        age = time.monotonic() - event['timestamp']
                        result = event['result']
                        if kind == 'hloc' and result is not None:
                            # Keep camera intrinsics available to navigation, out of session logs.
                            result = {key: value for key, value in result.items() if key != 'focal_px'}
                        if observer is not None and kind == 'yolo':
                            result = f'{len(result or [])} 个检测目标'
                        print(f'[{kind}] frame={event["sequence"]} age={age:.2f}s result={result}', flush=True)
                        if console:
                            console.append(f'{kind.upper()} · {"已收到检测结果" if kind == "yolo" else "定位结果已更新"}')
                        last_print = time.monotonic()
            if viewer is not None and latest_pose is not None and mode == 'hloc':
                display({'event': 'result', 'timestamp': latest_pose['timestamp'],
                         'result': latest_pose['result']})
            if console is not None:
                console.sync()
            if navigation_status is not None:
                navigation_status.sync()
            frame = overlay_frame(time.monotonic(), latest_yolo, tracked_overlay if yolo_available else None)
            if ui and frame is not None and frame['sequence'] > published_yolo:
                ui.worker(frame)
                published_yolo = frame['sequence']
            if yolo_window is not None:
                yolo_window.update(mode == 'yolo', frame['overlay'] if frame else [])
            elif console is not None or mouse is not None:
                win32gui.PumpWaitingMessages()
            return live_events

        if observer is not None:
            return observer.run(update_live, processes)

        if args.navigate_first:
            from tools.live_navigation import run_navigation
            from skyframework.navigation import ForwardHistory
            from skyframework.calibration_store import VisualHistory
            run_navigation(target[0], update_live, destination, args.duration, send_hloc_command,
                           history=ForwardHistory.shared(DATA_DIR), store=store,
                           report_status=navigation_status.update if navigation_status else ui.report_status,
                           log_event=console.append if console else None, set_mode=set_mode,
                           visual_history=VisualHistory(DATA_DIR), ui=ui,
                           on_overlay=set_overlay if yolo_window is not None or ui else None)
            return

        from modules.control.calibration import CameraCalibration, RecordedCameraTurn

        def check_calibration_input():
            if ui and (ui.cancel_reason or ui.stop_reason):
                raise InterruptedError('Camera calibration stopped')
            if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                raise InterruptedError('Camera calibration stopped')
            if win32gui.GetForegroundWindow() != target[0]:
                if ui:
                    ui.cancel('focus_lost')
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
        previous_key = False
        active = None
        start = time.monotonic()
        while not args.duration or time.monotonic() - start < args.duration:
            if ui and ui.stop_reason:
                break
            can_calibrate = (ready and target[2] == 'TgcMainWindow'
                             and win32gui.GetForegroundWindow() == target[0])
            calibrate_down = any(win32api.GetAsyncKeyState(key) & 0x8000 for key in (win32con.VK_F9, win32con.VK_F11))
            if ui:
                hotkey = 'camera' if calibrate_down and not previous_key and can_calibrate else None
                previous_key = calibrate_down
                escape = bool(win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000)
                calibrate_down = ui.poll(hotkey, escape, active is not None) == 'camera'
                if ui.cancel_reason:
                    calibration.cancel()
                if active is not None and active.done():
                    result = active.result()
                    if result:
                        store.save_distance(result)
                        ui.finish(result['distance'])
                    else:
                        ui.finish(error=RuntimeError('镜头校准中断，请检查游戏窗口和定位'))
                    active = None
            if calibration.hotkey(calibrate_down, can_calibrate):
                if ui:
                    active = calibration.pending
                    ui.progress('calibrating', '镜头自动校准')
                else:
                    calibration.pending.add_done_callback(save_observation)
                if navigation_status:
                    navigation_status.update('镜头自动校准', '等待稳定的相机位姿，请让角色保持原地')
            elif ui and calibrate_down:
                ui.finish(error=RuntimeError('游戏未就绪'))
            if win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000:
                calibration.cancel()
            for event in update_live():
                calibration.feed(event)
                if event['event'] == 'warmup' and navigation_status:
                    navigation_status.update('正在预热 HLoc', f"已处理 {event['count']} / {event['total']} 帧")
                elif event['event'] == 'ready':
                    ready = True
                    hint = ('站定后按 F9 或 F11 校准镜头' if target[2] == 'TgcMainWindow'
                            else '按 F12 切换点云和检测框')
                    if navigation_status:
                        navigation_status.update('观测中', hint)
            while not calibration.updates.empty():
                title, detail = calibration.updates.get_nowait()
                if ui:
                    ui.progress('calibrating', f'{title} · {detail}')
                if navigation_status:
                    navigation_status.update(title, detail)
                if console:
                    console.append(f'{title} · {detail}')
            time.sleep(0.005)
    finally:
        # Register cleanup before writing reports so an I/O failure cannot orphan workers.
        with ExitStack() as cleanup:
            for resource in (mouse, mapping, yolo_window, navigation_status, console, capture):
                if resource is not None:
                    cleanup.callback(resource.close)
            for process in processes:
                cleanup.callback(process.wait, timeout=10)
            if job is not None:
                cleanup.callback(job.Close)
            if calibration is not None:
                cleanup.callback(calibration.close)
            if viewer is not None and map_ready and viewer.poll() is None:
                # EOF lets HLoc destroy its Tk and Win32 windows on the UI thread.
                try:
                    viewer.stdin.close()
                    viewer.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass  # Closing the job below also terminates a stalled viewer.
            if observer is not None:
                observer.finish()


def run_logged(args=None, *, observer=None, log_dir=None, ui=None):
    log_dir = LOG_DIR if log_dir is None else log_dir
    session_started = datetime.now().astimezone()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f'sky-live-{session_started:%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:8]}.log'
    log = log_file.open('x', encoding='utf-8', buffering=1)
    sys.stdout = Tee(sys.__stdout__, log, ui)
    sys.stderr = Tee(sys.__stderr__, log, ui, 'error')
    print(f'\n===== Sky live session {session_started.isoformat(timespec="seconds")} =====', flush=True)
    print(f'Full session log: {log_file}', flush=True)
    try:
        return main(args, observer=observer, ui=ui)
    except KeyboardInterrupt:
        print('\nStopped.', flush=True)
        if args is not None:
            raise SystemExit(130)
    except Exception:
        traceback.print_exc()
        if ui:
            raise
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
