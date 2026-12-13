"""Find a capturable window or guide the user through selecting one."""

SKY_CLASS = 'TgcMainWindow'
SKY_TITLES = ('光·遇', '光遇', 'Sky: Children of the Light')


def is_sky(item):
    return item[2] == SKY_CLASS or item[1] in SKY_TITLES


def find_window(candidates, title, saved, navigate):
    if title:
        matches = [item for item in candidates if item[1] == title]
        return matches[0] if len(matches) == 1 else None
    if navigate:
        matches = [item for item in candidates if item[2] == SKY_CLASS]
        if len(matches) == 1:
            return matches[0]
    preferred = saved.get('navigation_window', {}) if navigate else saved
    if not isinstance(preferred, dict):
        preferred = {}
    matches = [item for item in candidates if item[1] == preferred.get('title')
               and (not preferred.get('class') or item[2] == preferred['class'])]
    if len(matches) == 1:
        return matches[0]
    if navigate:
        matches = [item for item in candidates if item[1] in SKY_TITLES]
        if len(matches) == 1:
            return matches[0]
    return None


def window_problem(item, size):
    import win32gui

    hwnd, title, cls = item
    try:
        if (not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)
                or win32gui.GetWindowText(hwnd) != title or win32gui.GetClassName(hwnd) != cls):
            return '窗口已关闭或发生变化，请重新扫描。'
        if win32gui.IsIconic(hwnd):
            return '窗口已最小化。请从任务栏恢复窗口，再点“重新扫描”。'
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        width, height = right - left, bottom - top
        if (width, height) != size:
            return f'客户区为 {width}×{height}，需要 {size[0]}×{size[1]}。调整游戏分辨率后重新扫描。'
        if win32gui.FindWindow(cls, title) != hwnd:
            return '采集模块无法区分同标题、同类名的窗口。请关闭重复窗口后重新扫描。'
    except win32gui.error:
        return '窗口已无法读取，请重新扫描。'
    return None


def choose_window(window_provider, check, reason, navigate):
    import tkinter as tk
    from tkinter import ttk

    heading = '选择游戏窗口' if navigate else '选择采集窗口'
    target = '光·遇游戏窗口' if navigate else '要采集的窗口'
    root = tk.Tk()
    root.title(heading)
    root.geometry('720x430')
    root.minsize(620, 385)
    root.attributes('-topmost', True)

    frame = ttk.Frame(root, padding=16)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text=heading, font=('Microsoft YaHei UI', 14, 'bold')).pack(anchor='w')
    ttk.Label(frame, text=reason, wraplength=500).pack(anchor='w', pady=(6, 4))
    ttk.Label(frame, text=f'请在列表中点击{target}，再点“使用此窗口”。\n'
              '如果列表中找不到，请打开或恢复窗口，再点“重新扫描”。').pack(anchor='w', pady=(0, 10))

    table = ttk.Frame(frame)
    table.pack(fill='both', expand=True)
    listing = ttk.Treeview(table, columns=('title', 'class', 'status'), show='headings', selectmode='browse')
    for column, label, width in (('title', '窗口标题', 300), ('class', '窗口类名', 185), ('status', '检查结果', 110)):
        listing.heading(column, text=label)
        listing.column(column, width=width, minwidth=90)
    scrollbar = ttk.Scrollbar(table, orient='vertical', command=listing.yview)
    listing.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side='right', fill='y')
    listing.pack(side='left', fill='both', expand=True)

    status = tk.StringVar()
    ttk.Label(frame, textvariable=status, wraplength=500).pack(anchor='w', pady=(10, 8))
    actions = ttk.Frame(frame)
    actions.pack(fill='x')
    items = {}
    result = None

    def refresh(event=None):
        current = [item for item in window_provider() if item[1] != heading]
        current.sort(key=lambda item: (not is_sky(item), item[1].casefold()))
        listing.delete(*listing.get_children())
        items.clear()
        for item in current:
            key = str(item[0])
            problem = check(item)
            items[key] = (item, problem)
            listing.insert('', 'end', iid=key, values=(item[1], item[2], '待调整' if problem else '可采集'))
        use.state(['disabled'])
        if not current:
            status.set(f'没有找到可见窗口。请打开或恢复{target}，然后点击“重新扫描”。')
        elif navigate and not any(is_sky(item) for item in current):
            status.set('未识别到光·遇。请查看列表中有无不同标题的游戏窗口，或在打开游戏后重新扫描。')
        else:
            status.set(f'找到 {len(items)} 个窗口，请选择一项。')

    def selection_changed(event=None):
        selected = listing.selection()
        if selected:
            _, problem = items[selected[0]]
            status.set(problem or '此窗口可以采集。')
            use.state(['!disabled'])

    def accept(event=None):
        nonlocal result
        selected = listing.selection()
        if not selected:
            return
        item, _ = items[selected[0]]
        problem = check(item)
        if problem:
            listing.set(selected[0], 'status', '待调整')
            items[selected[0]] = (item, problem)
            status.set(problem)
            return
        result = item
        root.destroy()

    ttk.Button(actions, text='重新扫描', command=refresh).pack(side='left')
    ttk.Button(actions, text='取消', command=root.destroy).pack(side='right')
    use = ttk.Button(actions, text='使用此窗口', command=accept)
    use.pack(side='right', padx=(0, 8))
    listing.bind('<<TreeviewSelect>>', selection_changed)
    listing.bind('<Double-1>', accept)
    root.bind('<Return>', accept)
    root.bind('<F5>', refresh)
    root.bind('<Escape>', lambda event: root.destroy())
    refresh()
    root.after_idle(root.lift)
    root.mainloop()
    return result


def open_window(window_provider, capture_factory, check, *, title=None, saved=None, navigate=False,
                force_select=False):
    import win32gui

    item = None if force_select else find_window(window_provider(), title, saved or {}, navigate)
    if force_select:
        reason = '请手动选择要使用的窗口。'
    elif title:
        reason = f'找不到唯一的“{title}”窗口，请重新选择。'
    else:
        reason = '自动查找未能确定窗口，请手动选择。'
    while True:
        if item is None:
            print(f'{reason} 已打开置顶选窗界面。', flush=True)
            item = choose_window(window_provider, check, reason, navigate)
            if item is None:
                return None
        problem = check(item)
        if not problem:
            try:
                capture = capture_factory(item[0])
            except (RuntimeError, ValueError, OSError, win32gui.error) as error:
                problem = f'无法开始采集。请恢复窗口后重试，或选择其他窗口。\n{error}'
            else:
                print(f'采集窗口：{item[1]}（{item[2]}，句柄 {item[0]}）', flush=True)
                return item, capture
        reason = f'“{item[1]}”无法使用。{problem}'
        item = None
