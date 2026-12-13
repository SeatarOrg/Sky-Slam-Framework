"""Automatic player estimation gated by horizontal camera rotation."""
from dataclasses import dataclass
from math import isclose, isfinite
from sys import float_info
from time import monotonic

from .geometry import (OrbitObservation, Ray, Vec3, add, dot, fit_orbit,
                       horizontal_angle, horizontal_basis, length, mul, sub, unit)


def camera_basis(ray, right):
    forward = ray.direction
    right = unit(right)
    down = unit((forward[1] * right[2] - forward[2] * right[1],
                 forward[2] * right[0] - forward[0] * right[2],
                 forward[0] * right[1] - forward[1] * right[0]))
    return right, down, forward


class PlayerTracker:
    rotation_threshold = 70.0

    def __init__(self, ground=None):
        self.ground = ground
        self.observations = []
        self.camera_offset: Vec3 | None = None
        self.mirror_offset: Vec3 | None = None
        self.mirror_position: Vec3 | None = None
        self.last_timestamp: float | None = None
        self.reference_ray: Ray | None = None
        self.reference_right: Vec3 | None = None
        self.distance: float | None = None
        self.position: Vec3 | None = None
        self.rotation_degrees: float | None = None
        self.distance_updated = False
        self.error: str | None = None
        self.orbit_revision = 0
        self.orbit_up: Vec3 | None = None
        self.orbit_radius: float | None = None
        self.calibration_id: str | None = None
        self.calibration_state = 'idle'
        self.movement_calibration_id: str | None = None
        self.movement_calibration_state = 'idle'

    def export_orbit(self):
        """Keep calibrated geometry independent of the live pose and request IDs."""
        if self.camera_offset is None:
            return None
        return {'camera_offset': tuple(map(float, self.camera_offset)),
                'mirror_offset': tuple(map(float, self.mirror_offset)),
                'distance': self.distance, 'orbit_radius': self.orbit_radius,
                'orbit_up': tuple(map(float, self.orbit_up))}

    def restore_orbit(self, data):
        if self.orbit_revision or self.calibration_state != 'idle' or self.movement_calibration_state != 'idle':
            raise ValueError('Cannot restore an orbit over an active session')
        if not isinstance(data, dict):
            raise ValueError('Invalid saved orbit')

        def number(value):
            if type(value) not in (int, float) or not abs(value) <= float_info.max:
                raise ValueError('Invalid orbit component')
            return float(value)

        def vector(key):
            values = data.get(key)
            if not isinstance(values, (list, tuple)) or len(values) != 3:
                raise ValueError(f'Invalid saved {key}')
            return tuple(map(number, values))

        offset, mirror, up = map(vector, ('camera_offset', 'mirror_offset', 'orbit_up'))
        distance = number(data.get('distance'))
        radius = number(data.get('orbit_radius'))
        if (distance <= 1e-8 or not 0 < radius <= distance * (1 + 1e-6)
                or not isclose(length(up), 1., rel_tol=1e-6)
                or not all(isclose(length(v), distance, rel_tol=1e-6) for v in (offset, mirror))):
            raise ValueError('Inconsistent saved orbit geometry')
        self.camera_offset, self.mirror_offset = offset, mirror
        self.distance, self.orbit_radius, self.orbit_up = distance, radius, unit(up)
        self.reference_ray = self.reference_right = None
        self.observations.clear()
        self.orbit_revision = 1
        return self.calibration_status()

    def begin_calibration(self, request_id):
        if not isinstance(request_id, str) or not request_id:
            raise ValueError('Calibration request ID must be a nonempty string')
        self.calibration_id = request_id
        self.calibration_state = 'waiting_for_pose'
        self.reference_ray = self.reference_right = None
        self.observations.clear()
        self.last_timestamp = None
        self.position = self.mirror_position = self.rotation_degrees = None
        self.distance_updated = False
        self.error = None

    def cancel_calibration(self, request_id):
        if (request_id == self.calibration_id
                and self.calibration_state in ('waiting_for_pose', 'rotating')):
            self.calibration_state = 'cancelled'
            self.reference_ray = self.reference_right = None
            self.observations.clear()
            self.rotation_degrees = None

    def calibration_status(self):
        return {'calibration_id': self.calibration_id,
                'calibration_state': self.calibration_state,
                'orbit_revision': self.orbit_revision}

    def switch_orbit_side(self, revision):
        """Commit the other candidate only for the orbit that was probed."""
        if type(revision) is not int or revision != self.orbit_revision:
            raise ValueError('Orbit revision changed before mirror switch')
        if self.mirror_offset is None or self.calibration_state in ('waiting_for_pose', 'rotating'):
            raise ValueError('No completed mirror orbit is available')
        self.camera_offset, self.mirror_offset = self.mirror_offset, self.camera_offset
        self.position, self.mirror_position = self.mirror_position, self.position
        self.orbit_revision += 1
        # Do not fit a new orbit across an actual change of shoulder.
        self.reference_ray = self.reference_right = None
        self.observations.clear()
        self.rotation_degrees = None
        self.distance_updated = False
        self.error = None
        return self.calibration_status()

    def begin_movement_calibration(self, request_id):
        if not isinstance(request_id, str) or not request_id:
            raise ValueError('Movement calibration request ID must be a nonempty string')
        self.movement_calibration_id = request_id
        self.movement_calibration_state = 'measuring'
        return self.movement_calibration_status()

    def complete_movement_calibration(self, request_id):
        if request_id != self.movement_calibration_id:
            raise ValueError('Movement calibration request ID does not match')
        if self.movement_calibration_state == 'measuring':
            self.movement_calibration_state = 'complete'
        elif self.movement_calibration_state != 'complete':
            raise ValueError('Movement calibration is not active')
        return self.movement_calibration_status()

    def cancel_movement_calibration(self, request_id):
        if (request_id == self.movement_calibration_id
                and self.movement_calibration_state == 'measuring'):
            self.movement_calibration_state = 'cancelled'
        return self.movement_calibration_status()

    def movement_calibration_status(self):
        return {'movement_calibration_id': self.movement_calibration_id,
                'movement_calibration_state': self.movement_calibration_state}

    def update(self, ray: Ray | None, right: Vec3 | None = None) -> Vec3 | None:
        self.position = self.mirror_position = None
        self.rotation_degrees = None
        self.distance_updated = False
        self.error = None
        if ray is None:
            if (self.distance is not None
                    and self.calibration_state not in ('waiting_for_pose', 'rotating')):
                self.reference_ray = self.reference_right = None
                self.observations.clear()
            return None
        if right is None:
            raise ValueError('Camera right direction is required for horizontal rotation')
        right = unit(right)
        # A moving player invalidates an automatic stationary orbit fit.
        if self.movement_calibration_state == 'measuring' and self.calibration_state != 'rotating':
            self.reference_ray = self.reference_right = None
            self.observations.clear()
        if self.reference_ray is None:
            self.reference_ray, self.reference_right = ray, right
            self.observations = [OrbitObservation(ray, right)]
            self.rotation_degrees = 0.0
            if self.calibration_state == 'waiting_for_pose':
                self.calibration_state = 'rotating'
        else:
            self.rotation_degrees = horizontal_angle(self.reference_right, right)
            observation = OrbitObservation(ray, right)
            observations = self.observations + [observation]
            if horizontal_angle(self.observations[-1].right, right) >= 3:
                self.observations.append(observation)
                if len(self.observations) > 96:
                    del self.observations[1]
            if self.rotation_degrees + 1e-9 >= self.rotation_threshold:
                try:
                    orbit = fit_orbit(observations)
                    if self.ground is None:
                        raise ValueError('Ground height is unknown; provide map ground points or a ground plane')
                    ground = self.ground(orbit) if callable(self.ground) else self.ground
                    position = ground.intersect(orbit.axis_point(observation), orbit.up)
                    displacement = sub(position, ray.origin)
                    distance = length(displacement)
                    if distance <= 1e-8:
                        raise ValueError('Camera-to-player distance is too small')
                    # Reflect in the vertical plane of the fitted orbit, even if
                    # the estimated camera right has a small roll component.
                    horizontal, _ = horizontal_basis(right, orbit.up)
                    reflected = sub(displacement, mul(horizontal, 2 * dot(displacement, horizontal)))
                    basis = camera_basis(ray, right)
                    offset = tuple(dot(displacement, axis) for axis in basis)
                    mirror_offset = tuple(dot(reflected, axis) for axis in basis)
                except ValueError as exc:
                    self.error = str(exc)
                    if self.observations[-1] is observation:
                        self.observations.pop()
                else:
                    self.distance = distance
                    self.camera_offset = offset
                    self.mirror_offset = mirror_offset
                    self.orbit_up = orbit.up
                    self.orbit_radius = orbit.radius
                    self.reference_ray, self.reference_right = ray, right
                    self.observations = [observation]
                    self.distance_updated = True
                    self.orbit_revision += 1
                    if self.calibration_state == 'rotating':
                        self.calibration_state = 'complete'
        if self.camera_offset is not None:
            basis = camera_basis(ray, right)

            def project(offset):
                point = ray.origin
                for component, axis in zip(offset, basis):
                    point = add(point, mul(axis, component))
                return point

            self.position = project(self.camera_offset)
            if self.mirror_offset is not None:
                self.mirror_position = project(self.mirror_offset)
        return self.position

    def update_estimate(self, estimate, timestamp=None):
        """Convert a current HLoc camera estimate into a player result."""
        if estimate is None:
            self.update(None)
            self.last_timestamp = None
            return None
        timestamp = monotonic() if timestamp is None else timestamp
        if not isfinite(timestamp):
            self.update(None)
            self.last_timestamp = None
            raise ValueError('Capture timestamp must be finite')
        if self.last_timestamp is not None:
            if timestamp <= self.last_timestamp:
                self.reference_ray = self.reference_right = None
                self.observations.clear()
                self.update(None)
            elif timestamp - self.last_timestamp >= 1:
                self.update(None)
        self.last_timestamp = timestamp
        camera = estimate.camera
        if (camera.width, camera.height) != (1280, 720):
            self.update(None)
            raise ValueError('HLoc reference camera must use 1280x720 pixels')
        world_from_cam = estimate.pose.inverse()
        rotation = world_from_cam.rotation.matrix()
        direction = tuple(float(rotation[row, 2]) for row in range(3))
        right = tuple(float(rotation[row, 0]) for row in range(3))
        ray = Ray(tuple(float(value) for value in world_from_cam.translation), direction)
        position = self.update(ray, right)
        source = ('orbit' if self.distance_updated else
                  'distance' if position is not None else
                  'orbit_failed' if self.error else 'waiting_for_rotation')
        return PlayerEstimate(ray, right, position, self.distance, self.rotation_degrees,
                              source, self.error, len(estimate.pixels), self.orbit_revision,
                              self.calibration_id, self.calibration_state,
                              self.movement_calibration_id, self.movement_calibration_state,
                              self.orbit_up, self.orbit_radius, self.mirror_position)


@dataclass(frozen=True)
class PlayerEstimate:
    camera_ray: Ray
    right: Vec3
    position: Vec3 | None
    distance: float | None
    rotation_degrees: float
    position_source: str
    orbit_error: str | None
    points: int
    orbit_revision: int = 0
    calibration_id: str | None = None
    calibration_state: str = 'idle'
    movement_calibration_id: str | None = None
    movement_calibration_state: str = 'idle'
    orbit_up: Vec3 | None = None
    orbit_radius: float | None = None
    mirror_position: Vec3 | None = None

    def to_dict(self):
        return {'points': self.points,
                'position': list(self.position) if self.position is not None else None,
                'mirror_position': list(self.mirror_position) if self.mirror_position is not None else None,
                'camera_position': list(self.camera_ray.origin),
                'direction': list(self.camera_ray.direction),
                'distance': self.distance,
                'rotation_degrees': self.rotation_degrees,
                'position_source': self.position_source,
                'orbit_error': self.orbit_error,
                'orbit_revision': self.orbit_revision,
                'orbit_up': self.orbit_up,
                'orbit_radius': self.orbit_radius,
                'calibration_id': self.calibration_id,
                'calibration_state': self.calibration_state,
                'movement_calibration_id': self.movement_calibration_id,
                'movement_calibration_state': self.movement_calibration_state}
