"""Select a visible Windows window and place its camera on the COLMAP point cloud."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import threading
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

ROOT = Path(__file__).resolve().parent
if str(ROOT.parents[1]) not in sys.path:
    sys.path.insert(0, str(ROOT.parents[1]))
from modules.hloc.prepare_progress import PrepareProgress
from modules.hloc.status import LocalizationStatus
from tools.acrylic import apply_tk_acrylic

USER32 = ct.WinDLL('user32', use_last_error=True)
ENUM_CALLBACK = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
USER32.EnumWindows.argtypes = [ENUM_CALLBACK, wt.LPARAM]
USER32.GetClientRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
USER32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
USER32.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
USER32.SetProcessDpiAwarenessContext.argtypes = [wt.HANDLE]
for name in ('IsWindow', 'IsWindowVisible', 'IsIconic'):
    getattr(USER32, name).argtypes = [wt.HWND]

PANEL = '#F5FAFF'
BORDER = '#CADBEF'
CONTROL = '#E8F0FC'
BG = '#EFF5FC'
TEXT = '#1D2C43'
MUTED = '#42536B'
ACCENT = '#175BC9'
STALE = '#556983'
CLOUD_RGB = (15, 24, 39)
CLOUD_BG = '#%02x%02x%02x' % CLOUD_RGB
CAPTURE_PERIOD = 1 / 30


def windows():
    found = {}

    @ENUM_CALLBACK
    def visit(hwnd, _):
        pid = wt.DWORD()
        USER32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        if pid.value != os.getpid() and USER32.IsWindowVisible(hwnd):
            title = ct.create_unicode_buffer(512)
            if USER32.GetWindowTextW(hwnd, title, len(title)) and title.value.strip():
                found[f'{title.value.strip()}  [{hwnd:X}]'] = hwnd
        return True

    USER32.EnumWindows(visit, 0)
    return dict(sorted(found.items(), key=lambda item: item[0].casefold()))


def client_size(hwnd):
    if not USER32.IsWindow(hwnd):
        return None, '窗口已关闭'
    if USER32.IsIconic(hwnd) or not USER32.IsWindowVisible(hwnd):
        return None, '窗口已最小化或隐藏'
    rect = wt.RECT()
    if not USER32.GetClientRect(hwnd, ct.byref(rect)):
        return None, '无法读取窗口区域'
    width, height = rect.right, rect.bottom
    if width < 64 or height < 64:
        return None, '窗口区域太小'
    return (width, height), ''


def capture_loop(app):
    capture = WindowCapture()
    cv2.setNumThreads(4)
    source = None
    samples = deque()
    next_capture = monotonic()
    try:
        while not app.exit.is_set():
            began = monotonic()
            selected = app.request
            if selected != source:
                capture.close()
                source = selected
                samples.clear()
                next_capture = began
            if selected is None:
                app.exit.wait(0.10)
                continue

            generation, hwnd, _ = selected
            try:
                size, status = client_size(hwnd)
                raw = capture.grab(hwnd, size) if size is not None else None
                if raw is None:
                    samples.clear()
                else:
                    samples.append(began)
                    while samples[0] < began - 1:
                        samples.popleft()
                capture_fps = (len(samples) - 1) / (began - samples[0]) if len(samples) > 1 else 0.0
            except Exception as exc:
                samples.clear()
                raw, status, capture_fps = None, f'截取错误：{exc}', 0.0
            # A slow pose update can skip a frame without building a queue of old screenshots.
            try:
                app.frames.get_nowait()
            except Empty:
                pass
            app.frames.put_nowait((generation, raw, status, capture_fps))
            next_capture = max(next_capture + CAPTURE_PERIOD, monotonic())
            app.exit.wait(max(0, next_capture - monotonic()))
    finally:
        capture.close()


def localization_loop(app):
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='HLoc')
    source = None
    engine_reference = None
    engine = initialization = session = None
    last_pose = None
    samples = deque()
    try:
        while not app.exit.is_set():
            selected = app.request
            if selected != source:
                if session is not None:
                    session.pause()
                source = selected
                if selected is not None and selected[2] != engine_reference:
                    if initialization is not None:
                        initialization.cancel()
                    engine = initialization = None
                    engine_reference = selected[2]
                session = TrackingSession(executor)
                last_pose = None
                samples.clear()
            try:
                generation, raw, status, capture_fps = app.frames.get(timeout=0.10)
            except Empty:
                continue
            if selected is None or selected != app.request or generation != selected[0]:
                continue
            active = None
            last_frame = None
            try:
                if raw is None:
                    session.pause()
                    samples.clear()
                else:
                    height, width = raw.shape[:2]
                    if abs(width / height / (16 / 9) - 1) > .02:
                        last_frame = Image.fromarray(raw)
                        session.pause()
                        status = f'当前 {width}×{height}，定位需要 16:9 游戏画面'
                    else:
                        frame = cv2.resize(raw, (1280, 720), interpolation=cv2.INTER_AREA)
                        last_frame = Image.fromarray(frame)
                        if initialization is None:
                            initialization = executor.submit(Localizer, engine_reference)
                        if initialization.done():
                            if engine is None:
                                engine = initialization.result()
                            active = session.update(frame, engine)
                            if active is None:
                                status = '正在重新定位' if last_pose is not None else '正在匹配参考地图'
                            else:
                                last_pose = active.pose
                                status = f'跟踪中 · {len(active.pixels)} 个地图点'
                        else:
                            status = '正在加载定位模型'
            except Exception as exc:
                session.pause()
                status = f'定位错误：{exc}'
            now = monotonic()
            samples.append((now, active is not None))
            while samples[0][0] < now - 1:
                samples.popleft()
            pose_fps = 0.0
            if len(samples) > 1:
                pose_fps = (sum(valid for _, valid in samples) - samples[0][1]) / (now - samples[0][0])
            app.latest = generation, last_frame, last_pose, active is not None, status, capture_fps, pose_fps
    finally:
        if session is not None:
            session.pause()
        executor.shutdown(wait=False, cancel_futures=True)


def render_cloud(pixels, order, colors, w, h):
    """Expand point IDs before assigning colors so the background cannot erase points."""
    # order is nearest first. Larger IDs win when expanded points overlap.
    linear = pixels[order, 1] * w + pixels[order, 0]
    locations, first = np.unique(linear, return_index=True)
    ids = np.zeros((h, w), dtype=np.float32)
    ids.flat[locations] = len(order) - first
    expanded = cv2.dilate(ids, cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)))
    expanded.flat[locations] = ids.flat[locations]
    palette = np.empty((len(order) + 1, 3), dtype=np.uint8)
    palette[0] = CLOUD_RGB
    palette[1:] = colors[order[::-1]]
    return palette[expanded.astype(np.int32)]


class CloudView:
    def __init__(self, canvas):
        self.canvas = canvas
        self.xyz = None
        self.photo = None
        self.background = canvas.create_image(0, 0, anchor='nw')
        self.pose = None
        self.current = False
        self.arrow_edge = canvas.create_line(0, 0, 0, 0, fill='#000000', width=7, arrow=tk.LAST,
                                             arrowshape=(13, 15, 7), state='hidden')
        self.arrow = canvas.create_line(0, 0, 0, 0, width=3, arrow=tk.LAST, state='hidden')
        self.center_dot = canvas.create_oval(0, 0, 0, 0, outline='#000000', width=3, state='hidden')
        self._redraw_id = None
        canvas.bind('<Configure>', self.schedule)
        canvas.bind('<ButtonPress-1>', self.press)
        canvas.bind('<B1-Motion>', self.rotate)
        canvas.bind('<MouseWheel>', self.scroll)
        self.reset()

    def set_cloud(self, xyz, rgb):
        lo, hi = np.percentile(xyz, [2, 98], axis=0)
        center = lo * 0.5 + hi * 0.5
        radius = np.linalg.norm(hi - lo)
        self.xyz = xyz
        # Lift dark points without washing out the sunlit areas or hitting the color key.
        luma = cv2.cvtColor(rgb.reshape(-1, 1, 3), cv2.COLOR_RGB2GRAY).astype(np.float32)
        lift = 102 * (1 - luma / 255) ** 2
        self.rgb = np.minimum(rgb + lift, 254).astype(np.uint8)
        self.center = center
        self.radius = radius if radius > 0 else 1.0
        self.reset()

    def reset(self):
        # Columns are screen-right, screen-down, toward-eye: right x down points away from the eye.
        self.view = np.array([[-1., 0., 0.], [0., 0., -1.], [0., 1., 0.]])
        self.zoom = 1.0
        self.schedule()

    def press(self, event):
        self.drag = event.x, event.y

    def rotate(self, event):
        x, y = self.drag
        self.drag = event.x, event.y
        dx, dy = np.radians([event.x - x, event.y - y]) * .45
        # Rotate around the screen axes so near-side points follow the drag.
        rotation, _ = cv2.Rodrigues(np.array([-dy, dx, 0.0]))
        self.view = self.view @ rotation.T
        self.schedule()

    def scroll(self, event):
        self.zoom = float(np.clip(self.zoom * 1.15 ** (event.delta / 120), .6, 5))
        self.schedule()

    def schedule(self, _=None):
        if self._redraw_id is None:
            self._redraw_id = self.canvas.after(24, self.redraw)

    def redraw(self):
        self._redraw_id = None
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if self.xyz is None or w < 4 or h < 4:
            return
        self.axes = self.view[:, :2].astype(np.float32)
        eye = self.view[:, 2]
        self.scale = min(w, h) * 1.2 * self.zoom / self.radius
        self.offset = np.array([w, h]) / 2
        coords = self.xyz - self.center
        pixels = (coords @ self.axes * self.scale + self.offset).astype(np.int32)
        valid = np.flatnonzero(np.all((pixels >= 0) & (pixels < [w, h]), axis=1))
        order = valid[np.argsort(coords[valid] @ eye)[::-1]]
        render = render_cloud(pixels, order, self.rgb, w, h)
        self.photo = ImageTk.PhotoImage(Image.fromarray(render))
        self.canvas.itemconfigure(self.background, image=self.photo)
        self.draw_marker()

    def marker(self, pose, current=False):
        self.pose, self.current = pose, current
        self.draw_marker()

    def draw_marker(self):
        if self.pose is None or not hasattr(self, 'axes'):
            for item in (self.center_dot, self.arrow, self.arrow_edge):
                self.canvas.itemconfigure(item, state='hidden')
            return
        # pose 把地图点变换到相机系；取逆后的平移才是地图上的相机中心。
        center = self.pose.inverse().translation
        direction = self.pose.rotation.matrix()[2]
        pixel = (center - self.center) @ self.axes * self.scale + self.offset
        vector = direction @ self.axes
        length = np.linalg.norm(vector)
        color = '#42E6FF' if self.current else '#AEC0D8'
        x, y = pixel
        self.canvas.coords(self.center_dot, x - 6, y - 6, x + 6, y + 6)
        self.canvas.itemconfigure(self.center_dot, fill=color, state='normal')
        if length <= .05:
            for item in (self.arrow, self.arrow_edge):
                self.canvas.itemconfigure(item, state='hidden')
            return
        end = pixel + 35 * vector / length
        for item in (self.arrow_edge, self.arrow):
            self.canvas.coords(item, x, y, *end)
            self.canvas.itemconfigure(item, state='normal')
        self.canvas.itemconfigure(self.arrow, fill=color)


def prepared_reference(path):
    # The framework keeps prepared maps beside the PLY. Older standalone
    # installations keep the same map digest in the module cache.
    local = map_reference(path, cache_root=path.parent / '.hloc-cache')[1]
    return ready_reference(local) or ready_reference(map_reference(path)[1])


class App:
    def __init__(self, root):
        self.root = root
        self.request = self.latest = self.last_packet = None
        self.localization_status = None
        self.frames = Queue(maxsize=1)
        self.generation = 0
        self.exit = threading.Event()
        self.preview_image = None
        self.last_frame = None
        self.choice = tk.StringVar()
        self.status = tk.StringVar(value='未开始截取')
        self.position = tk.StringVar(value='相机坐标  —')
        self.speed = tk.StringVar()
        self.reference = self.preparing = None
        self.map_path = FUSED
        self.map_name = tk.StringVar(value='未加载点云')
        root.title('COLMAP · 窗口定位')
        root.geometry('1160x650')
        root.minsize(820, 480)
        root.configure(bg=PANEL)
        root.protocol('WM_DELETE_WINDOW', self.close)
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('.', background=PANEL, foreground=TEXT, font=('Microsoft YaHei UI', 10))
        style.configure('TButton', background=CONTROL, bordercolor=BORDER, padding=(10, 6))
        style.map('TButton', background=[('disabled', BG), ('active', '#D5E6FF')],
                  foreground=[('disabled', '#657994')])
        style.configure('Start.TButton', background=ACCENT, foreground='white')
        style.map('Start.TButton', background=[('disabled', BG), ('active', '#124DAE')])
        style.configure('TCombobox', background=CONTROL, arrowcolor=TEXT, padding=5)
        style.map('TCombobox', fieldbackground=[('readonly', BG)],
                  selectbackground=[('readonly', BG)], selectforeground=[('readonly', TEXT)])
        root.option_add('*TCombobox*Listbox.background', BG)
        root.option_add('*TCombobox*Listbox.foreground', TEXT)

        bar = tk.Frame(root, bg=PANEL, padx=14, pady=11)
        bar.pack(fill='x')
        tk.Label(bar, text='截取窗口', bg=PANEL, fg=TEXT, padx=7).pack(side='left')
        self.window_picker = ttk.Combobox(bar, textvariable=self.choice, state='readonly')
        self.window_picker.pack(side='left', fill='x', expand=True, padx=(3, 8))
        ttk.Button(bar, text='刷新', command=self.refresh).pack(side='left', padx=(0, 8))
        self.start_button = ttk.Button(bar, text='开始', style='Start.TButton', command=self.start)
        self.start_button.pack(side='left', padx=(0, 5))
        self.stop_button = ttk.Button(bar, text='停止', state='disabled', command=self.stop)
        self.stop_button.pack(side='left')

        body = tk.Frame(root, bg=PANEL, padx=12, pady=12)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1, uniform='views')
        body.columnconfigure(1, weight=1, uniform='views')
        body.rowconfigure(0, weight=1)
        self.preview = self.panel(body, '窗口画面', 0)
        self.preview_item = self.preview.create_image(0, 0, anchor='center')
        self.empty = self.preview.create_text(0, 0, text='等待窗口画面', fill=MUTED, font=('Microsoft YaHei UI', 11))
        self.preview.bind('<Configure>', lambda _: self.draw_preview())
        self.cloud = CloudView(self.panel(body, '点云 · 相机位置', 1, reset=True))

        footer = tk.Frame(root, bg=PANEL, padx=16, pady=9)
        footer.pack(fill='x')
        self.status_label = tk.Label(footer, textvariable=self.status, bg=PANEL, fg=MUTED, anchor='w')
        self.status_label.pack(side='left', fill='x', expand=True)
        tk.Label(footer, textvariable=self.speed, bg=PANEL, fg=MUTED, width=24).pack(side='right')
        tk.Label(footer, textvariable=self.position, bg=PANEL, fg=TEXT, font=('Consolas', 10), width=37).pack(side='right')
        try:
            # Prefer the project map when the original default cloud is unavailable.
            test2 = ROOT.parent.parent / "COLMAP-Sky" / "Map" / "test2" / "fused.ply"
            project_map = ROOT.parents[1] / 'map' / 'yu_jing' / 'fused.ply'
            self.load_map(next((p for p in (FUSED, project_map, test2) if p.is_file()), FUSED))
        except (OSError, ValueError, KeyError, IndexError):
            self.status.set('默认点云加载失败，请选择 PLY')
            self.start_button.configure(state='disabled')
        self.refresh()
        apply_tk_acrylic(root, PANEL)
        self.worker = threading.Thread(target=capture_loop, args=(self,), name='capture', daemon=True)
        self.locator = threading.Thread(target=localization_loop, args=(self,), name='tracking', daemon=True)
        self.worker.start()
        self.locator.start()
        root.after(16, self.poll)

    def panel(self, body, title, col, reset=False):
        frame = tk.Frame(body, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        frame.grid(row=0, column=col, padx=(0, 5) if col == 0 else (5, 0), sticky='nsew')
        header = tk.Frame(frame, bg=PANEL, height=39)
        header.pack(fill='x')
        header.pack_propagate(False)
        tk.Label(header, text=title, bg=PANEL, fg=TEXT, padx=12, font=('Microsoft YaHei UI', 10, 'bold')).pack(side='left', fill='y')
        if reset:
            ttk.Button(header, text='选择 PLY', command=self.select_map).pack(side='right', padx=(0, 6), pady=2)
            ttk.Button(header, text='重置视图', command=lambda: self.cloud.reset()).pack(side='right', padx=6, pady=2)
            tk.Label(header, textvariable=self.map_name, bg=PANEL, fg=MUTED, padx=4).pack(side='left', fill='y')
        view = tk.Canvas(frame, bg=CLOUD_BG if reset else BG, highlightthickness=0)
        view.pack(fill='both', expand=True)
        return view

    def refresh(self):
        self.windows = windows()
        self.window_picker.configure(values=list(self.windows))
        if self.choice.get() not in self.windows:
            self.choice.set(next(iter(self.windows), ''))

    def select_map(self):
        if self.preparing is not None:
            return
        selected = filedialog.askopenfilename(
            parent=self.root,
            title='选择点云地图（相机位置需要同一坐标系）',
            initialdir=str(self.map_path.parent if self.map_path.parent.is_dir() else ROOT),
            filetypes=[('PLY 点云', '*.ply')],
        )
        if not selected:
            return
        path = Path(selected)
        try:
            self.load_map(path)
            if self.reference is not None:
                return
            try:
                _, reference = map_reference(path)
            except FileNotFoundError:
                return  # Display-only PLY; no adjacent sparse model to prepare.
            images = filedialog.askdirectory(parent=self.root, title='选择 COLMAP 重建使用的原始图片文件夹')
            if not images:
                return
            fast = messagebox.askyesnocancel(
                '准备地图特征', '使用快速模式吗？\n\n是：每张图最多匹配 6 张邻图，耗时较短，但地图点可能较少。'
                '\n否：标准模式，最多 12 张邻图。\n续建上次中断的任务，请选上次的模式。', parent=self.root)
            if fast is None:
                return
            if self.request is not None:
                self.stop()
            reference.mkdir(parents=True, exist_ok=True)
            log_path = reference / 'prepare.log'
            log = log_path.open('w', encoding='utf-8')
            try:
                process = subprocess.Popen([str(Path(sys.executable).with_name('python.exe')),
                                            str(ROOT / 'run_hloc.py'), '--prepare', '--ply', str(path),
                                            '--images', images] + (['--fast-map'] if fast else []),
                                           cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                           env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            finally:
                log.close()
            self.preparing = (process, path, log_path, PrepareProgress())
            self.start_button.configure(state='disabled')
            self.status.set('启动建图环境…')
            self.root.after(500, self.check_prepare)
        except (OSError, ValueError, KeyError, IndexError) as exc:
            messagebox.showerror('无法加载点云', str(exc), parent=self.root)

    def check_prepare(self):
        process, path, log_path, progress = self.preparing
        if process.poll() is None:
            try:
                self.status.set(progress.update(log_path))
            except OSError:
                self.status.set('建图运行中，暂时无法读取进度日志')
            elapsed = int(monotonic() - progress.started)
            self.speed.set(f'已用 {elapsed // 60}:{elapsed % 60:02d}')
            self.root.after(500, self.check_prepare)
            return
        self.preparing = None
        self.speed.set('')
        if process.returncode:
            try:
                with log_path.open('rb') as log:
                    log.seek(max(0, log.seek(0, os.SEEK_END) - 4096))
                    detail = log.read().decode('utf-8', errors='replace')[-1800:]
            except OSError as exc:
                detail = str(exc)
            self.status.set('地图准备失败')
            messagebox.showerror('地图准备失败', detail, parent=self.root)
            return
        try:
            self.load_map(path)
            self.status.set('地图已准备完成，请开始截取')
        except (OSError, ValueError, KeyError, IndexError) as exc:
            messagebox.showerror('无法加载点云', str(exc), parent=self.root)

    def load_map(self, path):
        path = Path(path).resolve()
        cloud = load_display_cloud(path)
        try:
            reference = prepared_reference(path)
        except FileNotFoundError:
            reference = None
        if reference is None and path == FUSED.resolve() and all((REFERENCE / name).is_file() for name in
                ('model/images.bin', 'model/cameras.bin', 'model/points3D.bin', 'netvlad.h5', 'superpoint.h5')):
            reference = REFERENCE
        if self.request is not None:
            self.stop()
        self.generation += 1
        self.latest = self.last_packet = None
        self.cloud.marker(None)
        self.position.set('相机坐标  —')
        self.cloud.set_cloud(*cloud)
        self.reference = reference
        self.map_path = path
        self.map_name.set(f'{path.parent.name}/{path.name}')
        self.start_button.configure(state='normal' if reference else 'disabled')
        self.status.set('地图已就绪，请开始截取' if reference else '仅显示点云：没有对应的定位参考地图')

    def start(self):
        if self.request is not None or self.reference is None or self.preparing is not None:
            return
        hwnd = self.windows.get(self.choice.get())
        if hwnd is None or not USER32.IsWindow(hwnd):
            self.refresh()
            self.status.set('请选择仍在打开的窗口')
            return
        self.localization_status = LocalizationStatus(hwnd)
        self.localization_status.update('HLoc 定位', '正在截取')
        self.generation += 1
        # 把参考目录固定在本次截取请求中，避免切图后旧帧读到新地图。
        self.root.attributes('-topmost', True)
        self.request = self.generation, hwnd, self.reference
        self.last_frame = None
        self.draw_preview()
        self.cloud.marker(None)
        self.position.set('相机坐标  —')
        self.speed.set('')
        self.start_button.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.window_picker.configure(state='disabled')
        self.status.set('正在截取')

    def close_status(self):
        if self.localization_status is not None:
            self.localization_status.close()
            self.localization_status = None

    def stop(self):
        self.request = None
        self.close_status()
        self.root.attributes('-topmost', False)
        self.generation += 1
        self.start_button.configure(state='normal')
        self.stop_button.configure(state='disabled')
        self.window_picker.configure(state='readonly')
        self.status.set('已停止截取')
        self.status_label.configure(fg=MUTED)
        self.speed.set('')
        self.cloud.marker(self.cloud.pose, False)

    def close(self):
        self.exit.set()
        self.close_status()
        self.root.destroy()

    def poll(self):
        packet = self.latest
        if packet is not None and packet is not self.last_packet and packet[0] == self.generation:
            self.last_packet = packet
            _, frame, pose, fresh, status, capture_fps, pose_fps = packet
            self.status.set(status)
            self.status_label.configure(fg=ACCENT if fresh else STALE)
            self.speed.set(f'采集 {capture_fps:.0f} · 定位 {pose_fps:.0f} FPS' if capture_fps else '')
            if frame is not self.last_frame:
                self.last_frame = frame
                self.draw_preview()
            self.cloud.marker(pose, fresh)
            if pose is not None:
                x, y, z = pose.inverse().translation
                self.position.set(('' if fresh else '上次 ') + f'X {x:+.2f}   Y {y:+.2f}   Z {z:+.2f}')
        if self.localization_status is not None:
            self.localization_status.update(self.status.get(), self.position.get())
        self.root.after(16, self.poll)

    def draw_preview(self):
        w, h = self.preview.winfo_width(), self.preview.winfo_height()
        for item in (self.empty, self.preview_item):
            self.preview.coords(item, w // 2, h // 2)
        if self.last_frame is None:
            self.preview.itemconfigure(self.preview_item, state='hidden')
            self.preview.itemconfigure(self.empty, state='normal')
            return
        frame = ImageOps.contain(self.last_frame, (max(2, w), max(2, h)), Image.Resampling.BILINEAR)
        self.preview_image = ImageTk.PhotoImage(frame)
        self.preview.itemconfigure(self.preview_item, image=self.preview_image, state='normal')
        self.preview.itemconfigure(self.empty, state='hidden')


def start_app():
    if Path(sys.prefix).name.casefold() != 'hloc-sky' or not (Path(sys.prefix) / 'conda-meta').is_dir():
        messagebox.showerror('HLoc Sky', '请运行 run_point_cloud_live.bat，或先激活 Conda 环境 hloc-sky。')
        return
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')
    USER32.SetProcessDpiAwarenessContext(ct.c_void_p(-4))
    root = tk.Tk()
    try:
        load_dependencies()
        App(root)
    except Exception as exc:
        messagebox.showerror('COLMAP', str(exc), parent=root)
        root.destroy()
        return
    root.mainloop()


def load_dependencies():
    global WindowCapture
    from window_capture import WindowCapture
    global cv2, np, Image, ImageOps, ImageTk, FUSED, Localizer, TrackingSession, load_display_cloud
    import cv2
    import numpy as np
    from PIL import Image, ImageOps, ImageTk
    global REFERENCE, map_reference, ready_reference
    from run_hloc import map_reference, ready_reference
    from live_hloc import REFERENCE, FUSED, Localizer, TrackingSession, load_display_cloud


if __name__ == '__main__':
    start_app()
