"""Mouse Path Studio: python aim_curve.py (Python 3 + Tk).

A recording stores [seconds, along, sideways] relative to its starting click and final hit.
Importing this module neither creates a window nor controls the system mouse.
"""
import bisect
import json
import math
import random
import time
from pathlib import Path

FORMAT = 'aim-curve/1'
RADIUS = 20
HOLD_INTERVAL_MS = 12
BG, INK, MINT, GOLD = '#10212b', '#e7f2f4', '#65debb', '#ffba6b'


def normalize(raw):
    t0, ax, ay = raw[0]
    dx, dy = raw[-1][1] - ax, raw[-1][2] - ay
    d2 = dx*dx + dy*dy
    if not d2 or raw[-1][0] <= t0:
        raise ValueError('起点与命中点必须不同，且录制时长不能为零。')
    return [(t-t0, ((x-ax)*dx+(y-ay)*dy)/d2, ((y-ay)*dx-(x-ax)*dy)/d2) for t,x,y in raw]


def project(samples, start, end):
    dx, dy = end[0]-start[0], end[1]-start[1]
    return [(start[0]+u*dx-v*dy, start[1]+u*dy+v*dx) for _,u,v in samples]


def recorded_path(segments, start, end, fits):
    """Project a recorded segment that fits the playback area."""
    candidates = list(segments)
    random.shuffle(candidates)
    for segment in candidates:
        path = project(segment, start, end)
        if fits(path):
            return [t for t, _, _ in segment], path
    return None


def at_time(times, points, t):
    i = bisect.bisect_right(times,t)-1
    if i < 0: return points[0]
    if i >= len(times)-1: return points[-1]
    f = (t-times[i])/(times[i+1]-times[i])
    return tuple(a+(b-a)*f for a,b in zip(points[i],points[i+1]))


def load_recording(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise ValueError('这不是点球工作台保存的录制。')
    takes = data.get('takes')
    if not isinstance(takes, list) or not takes:
        raise ValueError('该文件缺少原始鼠标录制。')

    result = []
    for take in takes:
        events = take.get('events') if isinstance(take, dict) else None
        if not isinstance(events, list) or not events:
            raise ValueError('录制缺少鼠标事件。')
        previous_time = 0
        clean_events = []
        for row in events:
            if not isinstance(row, list) or len(row) < 4:
                raise ValueError('录制包含无效的鼠标事件。')
            t, op, x, y = row[:4]
            if (op not in ('move', 'miss', 'hit')
                    or not all(type(v) in (int, float) and abs(v) < 1e10 for v in (t, x, y))
                    or t < previous_time):
                raise ValueError('录制包含无效的鼠标事件。')
            previous_time = t
            clean_events.append([t, op, x, y])
        result.append({'events': clean_events})
    return result


def recorded_segments(takes):
    """Yield movements from the last click to a successful hit."""
    for take in takes:
        raw = []
        started_at_miss = False
        for t, op, x, y, *_ in take['events']:
            sample = (t, x, y)
            if op == 'miss':
                raw = [sample]
                started_at_miss = True
            elif op == 'hit':
                if raw and raw[0][0] < t and raw[0][1:] != (x, y):
                    if raw[-1][0] == t:
                        raw[-1] = sample
                    else:
                        raw.append(sample)
                    if started_at_miss:
                        _, start_x, start_y = raw[0]
                        first_motion = next(i for i, point in enumerate(raw) if point[1:] != (start_x, start_y))
                        # Older takes may omit stationary samples. Allow at most
                        # one sampling interval for the first step off the miss.
                        departure = max(raw[first_motion - 1][0], raw[first_motion][0] - HOLD_INTERVAL_MS / 1000)
                        raw = [(departure, start_x, start_y), *raw[first_motion:]]
                    if t - raw[0][0] < 120 and any(
                        point[1:] != raw[0][1:] and point[1:] != (x, y) for point in raw[1:-1]
                    ):
                        yield normalize(raw)
                raw = [sample]
                started_at_miss = False
            elif raw and t > raw[-1][0]:
                raw.append(sample)


class Board:
    def __init__(self):
        self.balls={}; self.serial=0

    def spawn(self,w,h,old=None):
        avoid=list(self.balls.values())+([old] if old else [])
        def distance(p): return min((math.dist(p,q) for q in avoid),default=10000)
        # Try random positions first; a grid fallback prevents overlap on narrow windows.
        margin=RADIUS+8; gap=2*RADIUS+24
        for _ in range(80):
            p=(random.randint(margin,w-margin),random.randint(margin,h-margin))
            if distance(p)>=gap: break
        else:
            p=max(((x,y) for x in range(margin,w-margin+1,8) for y in range(margin,h-margin+1,8)),key=distance)
        self.serial+=1; self.balls[self.serial]=p
        return self.serial

    def reset(self,w,h):
        self.balls.clear()
        for _ in range(3): self.spawn(w,h)

    def replace(self,key,w,h):
        return self.spawn(w,h,self.balls.pop(key))

    def hit(self,p):
        return next((k for k,q in self.balls.items() if math.dist(p,q)<=RADIUS),None)


class Studio:
    def __init__(self,root):
        import tkinter as tk
        from tkinter import ttk
        self.root=root; self.clock=time.perf_counter; self.board=Board(); self.size=(0,0)
        self.mode='idle'; self.job=None; self.profiles=[]; self.idx=-1
        self.take=None; self.misses=0; self.marks=[]
        self.dirty=set(); self.hits=0; self.cursor=None; self.leg=None
        root.title('三球 · 鼠标轨迹工作台'); root.geometry('920x630'); root.minsize(720,440)
        box=ttk.Frame(root,padding=14); box.pack(fill='both',expand=True)
        top=ttk.Frame(box); top.pack(fill='x'); ttk.Label(top,text='三球轨迹工作台',font=('Microsoft YaHei UI',18,'bold')).pack(side='left')
        self.open_btn=ttk.Button(top,text='打开轨迹…',command=self.open_file); self.open_btn.pack(side='right')
        self.save_btn=ttk.Button(top,text='保存录制…',command=self.save_file); self.save_btn.pack(side='right',padx=5)
        bar=ttk.Frame(box); bar.pack(fill='x',pady=(12,7))
        self.rec_btn=ttk.Button(bar,text='开始 / 继续录制',command=self.record); self.rec_btn.pack(side='left')
        self.demo_btn=ttk.Button(bar,text='仿照录制轨迹',command=self.demo); self.demo_btn.pack(side='left',padx=4)
        self.stop_btn=ttk.Button(bar,text='停止 (Esc)',command=self.stop); self.stop_btn.pack(side='left')
        self.choice=ttk.Combobox(bar,state='readonly',width=19); self.choice.pack(side='right'); self.choice.bind('<<ComboboxSelected>>',self.select)
        self.new_btn=ttk.Button(bar,text='新建组',command=self.new_profile); self.new_btn.pack(side='right',padx=5)
        self.tip=tk.StringVar(); ttk.Label(box,textvariable=self.tip,wraplength=670).pack(anchor='w',pady=(0,6))
        self.c=tk.Canvas(box,bg=BG,highlightthickness=0,cursor='crosshair'); self.c.pack(fill='both',expand=True)
        self.status=tk.StringVar(); ttk.Label(box,textvariable=self.status).pack(anchor='w',pady=(6,0))
        self.c.bind('<Configure>',self.resize); self.c.bind('<ButtonPress-1>',self.hit); self.c.bind('<Motion>',self.motion); self.c.bind('<Leave>',self.leave)
        root.bind('<Escape>',lambda _:self.stop()); root.protocol('WM_DELETE_WINDOW',self.close)
        self.new_profile()

    @property
    def takes(self): return self.profiles[self.idx][1]

    def add_profile(self,name,takes):
        self.profiles.append((name,takes)); self.idx=len(self.profiles)-1
        self.choice.configure(values=[f'{i+1:02d} · {p[0]}' for i,p in enumerate(self.profiles)]); self.choice.current(self.idx)

    def new_profile(self):
        self.add_profile('点球训练',[]); self.idle('先开始录制，再连续点击两个球。按 Esc 停止后即可仿照录制的轨迹。')

    def select(self,_):
        self.idx=self.choice.current(); self.idle('已切换轨迹组。')

    def buttons(self):
        idle=self.mode=='idle'
        for btn,on in [(self.rec_btn,idle),(self.new_btn,idle),(self.open_btn,idle),(self.demo_btn,idle),(self.save_btn,idle and self.takes),(self.stop_btn,not idle)]:
            btn.configure(state='normal' if on else 'disabled')
        self.choice.configure(state='readonly' if idle else 'disabled')

    def stats(self):
        mode={'idle':'已停止','record':'录制中','demo':'展示中'}[self.mode]
        self.status.set(f'{mode}  ·  命中 {self.hits}  ·  空点 {self.misses}')

    def cancel(self):
        if self.job is not None: self.root.after_cancel(self.job); self.job=None

    def idle(self,text):
        self.cancel(); self.mode='idle'; self.leg=None; self.cursor=None
        self.take=None; self.segments=[]
        self.tip.set(text); self.buttons(); self.stats()

    def stop(self):
        if self.mode!='idle': self.idle('已停止。可保存录制，或直接仿照轨迹。')

    def paint_ball(self,key):
        x,y=self.board.balls[key]; r=RADIUS; tag=f'b{key}'
        self.c.create_oval(x-r,y-r,x+r,y+r,fill=GOLD,outline=INK,width=2,tags=(tag,'target'))
        self.c.create_text(x,y,text=str((key-1)%99+1),fill=BG,font=('Microsoft YaHei UI',11,'bold'),tags=(tag,'label'))

    def reset_board(self):
        w,h=self.size; self.c.delete('all'); self.marks=[]
        if min(w,h)<120: return
        for x in range(24,w,40): self.c.create_line(x,0,x,h,fill='#192f3a')
        for y in range(24,h,40): self.c.create_line(0,y,w,y,fill='#192f3a')
        self.board.reset(w,h)
        for k in self.board.balls: self.paint_ball(k)

    def resize(self,e):
        if self.size==(e.width,e.height): return
        self.size=e.width,e.height; self.cancel(); self.take=None; self.leg=None; self.cursor=None; self.reset_board()
        if min(self.size)<120: return
        if self.mode=='demo': self.next_leg()
        elif self.mode=='record': self.tip.set('连续点任意球。第一击定位，从下一击起每次命中记一段。')

    def replace(self,k):
        self.c.delete(f'b{k}'); n=self.board.replace(k,*self.size); self.paint_ball(n); self.hits+=1; return n

    def record(self):
        if self.mode!='idle' or min(self.size)<120: return
        self.mode='record'; self.hits=self.misses=0; self.take=None; self.reset_board()
        self.tip.set('连续点任意球。第一击定位，从下一击起每次命中记一段。按 Esc 停止。'); self.buttons(); self.stats()

    def hold(self):
        self.job=None
        if self.mode=='record' and self.take and self.take['events']:
            now=self.clock(); p=self.take['events'][-1][2:4]; self.log(now,'move',p); self.clean_marks(now)
            self.job=self.root.after(HOLD_INTERVAL_MS,self.hold)

    def ensure_take(self,now):
        if self.take is None:
            self.take={'events':[]}
            self.takes.append(self.take); self.take_start=now; self.dirty.add(self.idx)

    def log(self,now,op,p):
        rows=self.take['events']; row=[now-self.take_start,op,*p]
        # Keep both ends of a pause. Clicks are never coalesced with movement.
        if op=='move' and len(rows)>=2 and rows[-2][1:]==rows[-1][1:]==row[1:]: rows[-1]=row
        else: rows.append(row)

    def mark(self,p,hit):
        x,y=p; now=self.clock(); self.clean_marks(now)
        if hit:
            ids=[self.c.create_oval(x-7,y-7,x+7,y+7,outline=MINT,width=2)]
        else:
            ids=[self.c.create_line(x-5,y+d,x+5,y-d,fill='#ff8389',width=2) for d in (-5,5)]
        self.marks.append((now+.35,ids))

    def clean_marks(self,now):
        while self.marks and self.marks[0][0]<=now:
            for item in self.marks.pop(0)[1]: self.c.delete(item)

    def motion(self,e):
        if self.mode=='record':
            now=self.clock(); self.ensure_take(now); self.log(now,'move',(e.x,e.y))
            if self.job is None: self.job=self.root.after(HOLD_INTERVAL_MS,self.hold)

    def leave(self,_):
        if self.mode=='record':
            self.take=None; self.cancel(); self.tip.set('鼠标已离开练习区；片段已保留。回来后点任意球继续。')

    def hit(self,e):
        if self.mode!='record': return
        p=e.x,e.y; k=self.board.hit(p)
        now=self.clock(); self.ensure_take(now); self.cancel()
        if k is None:
            self.log(now,'miss',p); self.misses+=1; self.mark(p,False); self.stats(); self.job=self.root.after(HOLD_INTERVAL_MS,self.hold); return
        self.replace(k); self.log(now,'hit',p); self.mark(p,True)
        self.tip.set('空点记红叉，不换球；命中按实际落点记录并补球。按 Esc 停止。'); self.stats(); self.job=self.root.after(HOLD_INTERVAL_MS,self.hold)

    def demo(self):
        if self.mode != 'idle' or min(self.size) < 120:
            return
        self.segments = list(recorded_segments(self.takes))
        if not self.segments:
            self.tip.set('请先录制带移动的完整片段：连续点击两个球，再按 Esc 停止。')
            return
        self.mode = 'demo'
        self.hits = self.misses = 0
        self.cursor = None
        self.reset_board()
        self.tip.set('白点按录制片段移动。按 Esc 或「停止」结束。')
        self.buttons()
        self.stats()
        self.next_leg()

    def next_leg(self):
        if self.mode != 'demo':
            return
        origin = self.cursor or tuple(v / 2 for v in self.size)
        w, h = self.size
        candidates = list(self.board.balls)
        random.shuffle(candidates)

        def fits(path):
            return all(4 <= x <= w - 4 and 4 <= y <= h - 4 for x, y in path)

        for key in candidates:
            route = recorded_path(self.segments, origin, self.board.balls[key], fits)
            if route is not None:
                times, path = route
                break
        else:
            self.idle('录制轨迹超出画布。可扩大窗口，或录制几段偏移较小的移动。')
            return
        self.leg = (key, times, path, self.clock())
        self.c.delete('trace', 'pen')
        self.trace = self.c.create_line(*origin, *origin, fill=MINT, width=2, tags='trace')
        self.c.tag_lower('trace', 'target')
        self.pen = self.c.create_oval(0, 0, 0, 0, fill=INK, outline=BG, tags='pen')
        self.tick()

    def tick(self):
        self.job = None
        if self.mode != 'demo' or self.leg is None:
            return
        key, times, path, began = self.leg
        elapsed = min(times[-1], self.clock() - began)
        i = bisect.bisect_right(times, elapsed)
        x, y = self.cursor = at_time(times, path, elapsed)
        self.c.coords(self.trace, *[v for point in path[:i] for v in point], x, y)
        self.c.coords(self.pen, x - 5, y - 5, x + 5, y + 5)
        if elapsed < times[-1]:
            self.job = self.root.after(12, self.tick)
        else:
            self.replace(key)
            self.c.tag_raise(self.pen)
            self.stats()
            self.leg = None
            self.job = self.root.after(16, self.next_leg)

    def save_file(self):
        from tkinter import filedialog,messagebox
        if not self.takes: return
        path=filedialog.asksaveasfilename(defaultextension='.json',initialfile=f'点球录制-{self.idx+1:02d}.json',filetypes=[('轨迹 JSON','*.json')]);
        if not path: return
        try: Path(path).write_text(json.dumps({'format': FORMAT, 'takes': self.takes},separators=(',',':')),encoding='utf-8')
        except OSError as err: messagebox.showerror('未能保存',str(err)); return
        self.dirty.discard(self.idx); self.tip.set('录制已保存至 '+path)

    def open_file(self):
        from tkinter import filedialog,messagebox
        path=filedialog.askopenfilename(filetypes=[('点球录制轨迹','*.json')]);
        if not path: return
        try:
            f=Path(path)
            if f.stat().st_size>64_000_000 and not messagebox.askyesno('打开大型录制','此文件超过 64 MB，读取可能需要一些时间。继续？'): return
            takes=load_recording(f)
        except (ValueError,OSError,RecursionError) as err: messagebox.showerror('未能打开轨迹',str(err)); return
        self.add_profile(f.stem,takes); self.idle('已打开录制。可仿照轨迹，或继续录制。')

    def close(self):
        from tkinter import messagebox
        if self.dirty and not messagebox.askyesno('退出前确认',f'有 {len(self.dirty)} 组录制尚未保存。仍然退出吗？',default='no'): return
        self.cancel(); self.root.destroy()


if __name__=='__main__':
    import tkinter as tk
    root=tk.Tk(); Studio(root); root.mainloop()
