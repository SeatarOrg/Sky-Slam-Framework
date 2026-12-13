"""Deterministic offline demonstration; never sends real keyboard input."""
from math import cos, radians, sin

from .core import Coordinator, Frame, Pose
from .geometry import Ray, sub
from modules.hloc.player_localization import GroundPlane, PlayerEstimate, PlayerTracker


class RecordingController:
    def __init__(self):
        self.actions = []

    def stop(self):
        self.actions.append(('stop',))

    def move_toward(self, position, target):
        self.actions.append(('move_toward', position, target))


def main():
    controller = RecordingController()
    workflow = Coordinator(controller, arrival_radius=0.2)
    tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
    player = (0.0, 0.0, 5.0)
    for sequence, angle in enumerate((0, 69, 70), 1):
        heading = radians(angle)
        direction = (sin(heading), 0.0, cos(heading))
        right = (cos(heading), 0.0, -sin(heading))
        camera = tuple(value - 5 * component for value, component in zip(player, direction))
        frame = Frame(sequence, float(sequence), None)
        ray = Ray(camera, sub(player, camera))
        position = tracker.update(ray, right)
        estimate = PlayerEstimate(ray, right, position, tracker.distance, tracker.rotation_degrees,
                                  'orbit' if tracker.distance_updated else 'waiting_for_rotation', None, 0)
        workflow.update_pose(frame, Pose(sequence, frame.timestamp, ray, right, player=estimate), frame.timestamp)
        print(f'rotation={angle}, state={workflow.state.value}, position={workflow.position}')
    print(f'orbit distance={tracker.distance:.3f}')
    workflow.set_target((2.0, 0.0, 5.0))
    frame = Frame(4, 4.0, None)
    ray = Ray(camera, direction)
    estimate = PlayerEstimate(ray, right, tracker.update(ray, right), tracker.distance,
                              tracker.rotation_degrees, 'distance', None, 0)
    workflow.update_pose(frame, Pose(4, 4.0, ray, right, player=estimate), 4.0)
    print(f'state={workflow.state.value}, position={workflow.position}, action={controller.actions[-1][0]}')
    frame = Frame(5, 5.0, None)
    workflow.update_pose(frame, None, 5.0)
    print(f'state={workflow.state.value}, action={controller.actions[-1][0]}')


if __name__ == '__main__':
    main()
