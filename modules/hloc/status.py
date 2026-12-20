"""Localization feedback for the standalone HLoc application."""
from tools.window_primitives import StatusPanel


class LocalizationStatus(StatusPanel):
    def __init__(self, target):
        super().__init__(target, '追光定位状态')
