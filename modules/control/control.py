"""Placeholder control module: never injects keyboard input."""


class RecordingController:
    def __init__(self):
        self.actions = []

    def stop(self):
        self.actions.append(('stop',))

    def move_toward(self, position, target):
        self.actions.append(('move_toward', position, target))
