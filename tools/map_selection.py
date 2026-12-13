"""Select a point cloud and its prepared HLoc reference for live startup."""
from pathlib import Path


def available_maps(root):
    root = Path(root)
    if not root.is_dir():
        raise RuntimeError(f'Map directory does not exist: {root}')
    return sorted((item for item in root.iterdir() if item.is_dir()),
                  key=lambda item: item.name.casefold())


def resolve_map(cloud, map_reference, ready_reference, cache_root=None):
    cloud = Path(cloud).resolve()
    if not cloud.is_file():
        raise RuntimeError(f'Point cloud does not exist: {cloud}')
    try:
        _, cache = map_reference(cloud, cache_root=cache_root)
        reference = ready_reference(cache)
    except OSError as exc:
        raise RuntimeError(f'Map files are incomplete for {cloud.parent.name}: {exc}') from exc
    if reference is None:
        raise RuntimeError(f'No prepared HLoc reference for {cloud}; prepare this point cloud in the HLoc module first')
    return cloud, reference.resolve()


def select_map(root, map_reference, ready_reference, prepare_missing=None):
    import tkinter as tk
    from tkinter import messagebox, ttk

    maps = available_maps(root)
    if not maps:
        raise RuntimeError(f'No map folders available in {root}')
    window = tk.Tk()
    window.title('选择 HLoc 地图')
    window.geometry('440x360')
    window.minsize(320, 240)
    frame = ttk.Frame(window, padding=12)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='选择地图').pack(anchor='w', pady=(0, 8))
    listing = tk.Listbox(frame, exportselection=False)
    listing.pack(fill='both', expand=True)
    for item in maps:
        listing.insert('end', item.name)
    listing.selection_set(0)
    result = []

    def accept(event=None):
        selected = listing.curselection()
        if not selected:
            return
        try:
            cloud = maps[selected[0]] / 'fused.ply'
            try:
                result.append(resolve_map(cloud, map_reference, ready_reference,
                                          cache_root=cloud.parent / '.hloc-cache'))
            except RuntimeError as exc:
                if 'No prepared HLoc reference' not in str(exc) or prepare_missing is None:
                    raise
                image_root = choose_images_directory(maps[selected[0]] / 'images')
                if image_root is None:
                    return
                prepare_missing(cloud, image_root)
                result.append(resolve_map(cloud, map_reference, ready_reference,
                                          cache_root=cloud.parent / '.hloc-cache'))
        except RuntimeError as exc:
            messagebox.showerror('地图不可用', str(exc), parent=window)
            return
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill='x', pady=(10, 0))
    ttk.Button(buttons, text='取消', command=window.destroy).pack(side='right')
    ttk.Button(buttons, text='确定', command=accept).pack(side='right', padx=(0, 8))
    listing.bind('<Double-Button-1>', accept)
    window.bind('<Return>', accept)
    window.mainloop()
    return result[0] if result else None


def choose_images_directory(default):
    from tkinter import filedialog

    default = Path(default)
    selected = filedialog.askdirectory(
        title='选择地图原始图片目录（默认 map\\地图名\\images）',
        initialdir=str(default if default.is_dir() else default.parent),
        mustexist=True,
    )
    return Path(selected) if selected else None
