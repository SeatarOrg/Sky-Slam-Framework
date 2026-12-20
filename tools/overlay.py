"""Framework-owned click-through windows for live sessions."""
from tools.game_layer import Layer
from tools.window_primitives import (
    AcrylicPanel,
    BLUE,
    C,
    INK,
    MUTED,
    PANEL_BORDER,
    StatusPanel,
    api,
    gui,
)


class NavigationStatus(StatusPanel):
    """Show the current task independently of the selected visualization."""

    def __init__(self, target):
        super().__init__(target, '追光导航状态')


class ConsoleDisplay(AcrylicPanel):
    """Small click-through runtime console in the lower-left corner."""

    READY = api.RGB(0, 91, 64)
    WARNING = api.RGB(132, 65, 12)

    def __init__(self, target):
        self.lines = []
        super().__init__('追光控制台', 368, 178, target, Layer.CONSOLE, (18, -18))
        self.render()
        self.sync()

    def draw(self):
        self.fill((0, 16, 4, 162), BLUE)
        self.text('追光 · 控制台', (18, 7, 210, 35), 15, weight=600)
        self.text('运行输出', (270, 7, 350, 35), 13, MUTED,
                  flags=C.DT_RIGHT | C.DT_SINGLELINE | C.DT_VCENTER)
        self.fill((18, 40, 350, 41), PANEL_BORDER)
        for index, (line, color) in enumerate(self.lines[-6:]):
            y = 46 + index * 20
            self.text(line, (18, y, 350, y + 20), 14, color)

    def append(self, text, color=INK):
        text = str(text).replace('\r', ' ').replace('\n', ' ').strip()
        if not text:
            return
        self.lines.append((text, color))
        self.lines = self.lines[-24:]
        self.render()
        gui.PumpWaitingMessages()
