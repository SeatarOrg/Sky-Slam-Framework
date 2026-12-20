"""Interactive Sky benchmark launcher. A command line without --test keeps the quick preset."""
import json
import math
import time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import live
from tests.benchmark_comparison import compare, history
from tests.performance import PerformanceRecorder
from tests.video_source import VideoSource

MENU = '''
========== Sky 性能测试 ==========

 1. 快速性能测试       (60秒)
 2. 完整性能测试       (5分钟)
 3. 单独测试 HLoc
 4. 单独测试 YOLO
 5. 双模型竞争测试
 6. YOLO 限帧对比测试
 7. 长时间稳定性测试   (30分钟)
 8. 离线视频基准测试
 9. 历史性能对比
'''


def choose_test():
    print(MENU)
    while True:
        answer = input('请选择测试项目：').strip()
        if answer in tuple('123456789'):
            return int(answer)
        print('请输入 1 到 9 之间的数字。')


def choose_video():
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    try:
        path = filedialog.askopenfilename(parent=root, title='选择游戏录像', filetypes=[
            ('视频文件', '*.mp4 *.avi *.mkv *.mov *.wmv *.webm'), ('所有文件', '*.*')])
        return Path(path) if path else None
    finally:
        root.destroy()


def rounds(test, fps):
    if test == 5:
        return [('hloc', fps), ('yolo', fps), ('both', fps)]
    if test == 6:
        return [('both', limit) for limit in (5, 10, 15, 30)]
    return [({3: 'hloc', 4: 'yolo', 8: 'both'}.get(test, 'full'), fps)]


class BenchmarkRun:
    """One observe-only session. The live pipeline owns capture and process cleanup."""
    def __init__(self, args):
        self.args = args
        self.workers = (args.profile,) if args.profile in ('hloc', 'yolo') else ('hloc', 'yolo')
        self.display = args.display
        self.video = None
        self.recorder = None
        self.status = 'partial'

    def open_source(self):
        if self.args.video is not None:
            self.video = VideoSource(self.args.video)
        return self.video

    def start(self, cloud, reference, show_map, show_overlay, *, hwnd=None):
        self.hwnd = hwnd
        args = self.args
        source = (f'视频 {args.video.name} ({self.video.fps:g} FPS)' if self.video is not None
                  else f'窗口 {args.title}')
        self.recorder = PerformanceRecorder(
            args.benchmark_dir, args.duration, map_name=cloud.parent.name if cloud else '—',
            reference=reference or '', workers=self.workers, map_viewer=show_map, source=source,
            yolo_overlay=show_overlay, yolo_fps=args.yolo_fps, test=args.test,
            warmup_timeout=args.warmup_timeout)
        print(f'[benchmark] Output: {self.recorder.run_dir}', flush=True)

    def worker_command(self):
        return [str(Path(__file__).with_name('benchmark_worker.py')), str(self.recorder.run_dir.resolve())]

    def on_event(self, kind, event):
        name = event['event']
        if name == 'exited':
            raise RuntimeError(f'{kind} exited during benchmark, see output above')
        if name == 'loaded':
            self.recorder.mark_loaded(kind, event['device'])
        elif name == 'ready' and self.recorder.mark_ready(kind):
            if self.video is not None:
                self.video.start_playback()
                self.recorder.mouse_status = 'video'
            elif 'hloc' in self.workers and self.hwnd:
                try:
                    from tools.window_mouse import WindowMouse
                    self.recorder.mouse = WindowMouse(self.hwnd)
                    print('[benchmark] 已启用鼠标相对位移诊断，仅统计采集窗口在前台的时段。', flush=True)
                except Exception as error:
                    self.recorder.mouse_status = 'unavailable'
                    print(f'[benchmark] 鼠标诊断不可用，继续采集视觉指标。{error}', flush=True)
            print('[benchmark] 预热完成，开始计时。', flush=True)
        elif name == 'result':
            self.recorder.record(kind, event)

    def mouse_path(self, captured):
        mouse = self.recorder.mouse
        if mouse is not None:
            mouse.pump()
            return mouse.samples.preview_path(captured)

    def run(self, update_live, processes):
        benchmark = self.recorder
        print('[benchmark] Observe-only mode; calibration and navigation input are disabled.', flush=True)
        last_progress = 0.0
        while not benchmark.expired:
            if benchmark.mouse is not None:
                benchmark.mouse.pump()
            update_live()
            now = time.monotonic()
            if benchmark.started_at is None:
                if now - last_progress >= 1:
                    print('[benchmark] 等待就绪：' + ', '.join(benchmark.required_ready), flush=True)
                    last_progress = now
            elif now - last_progress >= 1:
                print(f'[benchmark] elapsed={benchmark.elapsed:.1f}/{benchmark.duration:.1f}s', flush=True)
                last_progress = now
            time.sleep(0.005)
        if benchmark.warmup_timed_out:
            self.status = 'warmup_timeout'
            raise RuntimeError('Benchmark warmup timed out')
        if any(process.poll() is not None for process in processes):
            raise RuntimeError('A benchmark process exited early')
        missing = [kind for kind in benchmark.workers if not benchmark.frame_counts[kind]]
        if missing:
            raise RuntimeError(f'No measured results from {missing}')
        self.status = 'complete'
        return benchmark.run_dir

    def finish(self):
        if self.recorder is not None:
            summary_path = self.recorder.finish(self.status)
            print(f'[benchmark] Summary: {summary_path}', flush=True)
            print(f'[benchmark] HTML report: {self.recorder.html_path}', flush=True)


def argument_parser():
    parser = live.argument_parser()
    parser.add_argument('--benchmark', action='store_true', help='兼容旧版命令行')
    parser.add_argument('--benchmark-dir', type=Path, default=live.LOG_DIR / 'performance', help='性能报告目录')
    parser.add_argument('--warmup-timeout', type=float, default=300, help='预热超时秒数')
    parser.description = 'Sky 性能测试。无参数时显示菜单，带参数时默认快速测试。'
    parser.add_argument('--test', type=int, choices=range(1, 10), help='菜单编号 1 到 9')
    parser.add_argument('--video', type=Path, help='直接读取本地视频，可配合单模型或对比测试')
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argument_parser()
    args = parser.parse_args(argv)
    args.benchmark = True
    if args.navigate_first:
        parser.error('性能测试不能同时启动导航')
    if not argv:
        args.test = choose_test()
    if args.test is None:
        args.test = 8 if args.video else 1
    if args.test == 9:
        return history(args.benchmark_dir)
    if args.test == 8 and args.video is None:
        args.video = choose_video()
        if not args.video:
            print('已取消视频选择。')
            return
    if args.video:
        if not args.video.is_file():
            parser.error(f'视频文件不存在：{args.video}')
        if args.title or args.select_window:
            parser.error('视频输入不能同时选择窗口')
    if args.duration is None:
        args.duration = {2: 300, 7: 1800}.get(args.test, 60)
    if not math.isfinite(args.duration) or args.duration <= 0:
        parser.error('--duration 必须为正数')
    if not math.isfinite(args.warmup_timeout) or args.warmup_timeout <= 0:
        parser.error('--warmup-timeout 必须为正数')
    plan = rounds(args.test, args.yolo_fps)
    # Keep all rounds of a comparison free of rendering overhead, including solo baselines.
    args.display = args.video is None and len(plan) == 1
    results = []
    for index, (profile, limit) in enumerate(plan, 1):
        args.profile = profile
        args.yolo_fps = limit
        label = {'hloc': 'HLoc', 'yolo': 'YOLO', 'both': 'HLoc + YOLO', 'full': 'HLoc + YOLO'}[profile]
        if args.display:
            label += ' + 检测框（请将采集窗口切到前台）' if profile == 'yolo' else ' + 点云'
        cap = f'，YOLO 上限 {limit} FPS' if profile != 'hloc' else ''
        print(f'\n第 {index}/{len(plan)} 轮　{label}{cap}，计时 {args.duration:g} 秒')
        directory = live.run_logged(args, observer=BenchmarkRun(args), log_dir=args.benchmark_dir)
        if directory is None:
            print('已取消，后续轮次停止。')
            return
        # live.main remembers the selected title and point cloud on args for the next round.
        args.select_window = False
        summary = json.loads((directory / 'summary.json').read_text(encoding='utf-8'))
        results.append((directory, summary))
    if len(results) > 1:
        compare(args.benchmark_dir, results, '双模型竞争测试' if args.test == 5 else 'YOLO 限帧对比测试')


if __name__ == '__main__':
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print('\n已取消。')
        sys.exit(130)
