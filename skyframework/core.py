"""Contracts and a deliberately non-actuating workflow coordinator."""
from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import Any, Protocol

from .geometry import Ray, Vec3, length, sub
from modules.hloc.player_localization import PlayerEstimate


@dataclass(frozen=True)
class Frame:
    sequence: int
    timestamp: float
    image: Any


@dataclass(frozen=True)
class Pose:
    frame_sequence: int
    timestamp: float
    ray: Ray
    right: Vec3
    points: int = 0
    player: PlayerEstimate | None = None


class Capture(Protocol):
    def read(self) -> Frame | None: ...


class Localizer(Protocol):
    def update(self, frame: Frame) -> Pose | None: ...


class Detector(Protocol):
    def detect(self, frame: Frame) -> list[dict]: ...


class Controller(Protocol):
    def stop(self) -> None: ...
    def move_toward(self, position: Vec3, target: Vec3) -> None: ...


class State(str, Enum):
    WAITING = 'waiting_for_pose'
    WAITING_FOR_ROTATION = 'waiting_for_rotation'
    READY = 'ready'
    NAVIGATING = 'navigating'
    ARRIVED = 'arrived'
    LOST = 'lost'


class Coordinator:
    def __init__(self, controller: Controller, *, arrival_radius: float = 0.3,
                 max_pose_age: float = 0.5):
        if not isfinite(arrival_radius) or arrival_radius <= 0 or not isfinite(max_pose_age) or max_pose_age <= 0:
            raise ValueError('Arrival radius and maximum pose age must be positive and finite')
        self.controller = controller
        self.arrival_radius = arrival_radius
        self.max_pose_age = max_pose_age
        self.state = State.WAITING
        self.target: Vec3 | None = None
        self.position: Vec3 | None = None
        self.pose: Pose | None = None

    def update_pose(self, frame: Frame, pose: Pose | None, now: float) -> None:
        if (pose is None or pose.frame_sequence != frame.sequence or pose.timestamp != frame.timestamp
                or not isfinite(now) or not isfinite(frame.timestamp)
                or now < frame.timestamp or now - frame.timestamp > self.max_pose_age):
            self.controller.stop()
            self.position = self.pose = None
            self.target = None
            self.state = State.LOST
            return
        self.pose = pose
        self.position = pose.player.position if pose.player is not None else None
        if self.position is None:
            self.state = State.WAITING_FOR_ROTATION
            return
        if self.target is None:
            self.state = State.READY
        elif length(sub(self.position, self.target)) <= self.arrival_radius:
            self.controller.stop()
            self.state = State.ARRIVED
        else:
            self.state = State.NAVIGATING
            self.controller.move_toward(self.position, self.target)

    def set_target(self, target: Vec3) -> None:
        if len(target) != 3 or not all(isfinite(x) for x in target):
            raise ValueError('Target must contain three finite coordinates')
        if self.position is None or self.pose is None:
            raise ValueError('A player distance and a current pose are required')
        self.target = tuple(target)

    def stop(self) -> None:
        self.controller.stop()
        self.target = None
        self.state = (State.READY if self.position is not None else
                      State.WAITING_FOR_ROTATION if self.pose else State.WAITING)
