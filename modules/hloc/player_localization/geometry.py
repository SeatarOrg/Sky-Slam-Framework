"""Geometry for a camera orbiting a player at a fixed distance."""
from dataclasses import dataclass
from math import acos, degrees, isfinite, sqrt

import numpy as np

Vec3 = tuple[float, float, float]


def add(a: Vec3, b: Vec3) -> Vec3:
    return tuple(x + y for x, y in zip(a, b))


def sub(a: Vec3, b: Vec3) -> Vec3:
    return tuple(x - y for x, y in zip(a, b))


def mul(a: Vec3, s: float) -> Vec3:
    return tuple(x * s for x in a)


def dot(a: Vec3, b: Vec3) -> float:
    return sum(x * y for x, y in zip(a, b))


def length(a: Vec3) -> float:
    return sqrt(dot(a, a))


def unit(vector: Vec3) -> Vec3:
    if len(vector) != 3 or not all(isfinite(value) for value in vector):
        raise ValueError('A direction requires three finite coordinates')
    magnitude = length(vector)
    if not isfinite(magnitude) or magnitude < 1e-12:
        raise ValueError('Direction cannot be zero or overflow')
    return mul(vector, 1 / magnitude)


@dataclass(frozen=True)
class Ray:
    origin: Vec3
    direction: Vec3

    def __post_init__(self):
        if len(self.origin) != 3 or len(self.direction) != 3:
            raise ValueError('A ray requires three-dimensional vectors')
        if not all(isfinite(x) for x in (*self.origin, *self.direction)):
            raise ValueError('Ray coordinates must be finite')
        object.__setattr__(self, 'direction', unit(self.direction))

    def point(self, distance: float) -> Vec3:
        return add(self.origin, mul(self.direction, distance))



def horizontal_angle(first_right: Vec3, second_right: Vec3) -> float:
    """Unsigned heading change for a camera without roll, independent of pitch."""
    cosine = max(-1.0, min(1.0, dot(unit(first_right), unit(second_right))))
    return degrees(acos(cosine))


@dataclass(frozen=True)
class OrbitObservation:
    camera: Ray
    right: Vec3


@dataclass(frozen=True)
class GroundPlane:
    normal: Vec3
    offset: float

    def __post_init__(self):
        magnitude = length(self.normal)
        normal = unit(self.normal)
        if not isfinite(self.offset):
            raise ValueError('Ground plane offset must be finite')
        object.__setattr__(self, 'normal', normal)
        object.__setattr__(self, 'offset', self.offset / magnitude)

    def intersect(self, point: Vec3, up: Vec3) -> Vec3:
        denominator = dot(self.normal, up)
        if abs(denominator) < 0.5:
            raise ValueError('Ground plane is too steep for grounded calibration')
        return add(point, mul(up, (self.offset - dot(self.normal, point)) / denominator))


@dataclass(frozen=True)
class OrbitFit:
    center: Vec3
    up: Vec3
    side: float
    forward: float
    radius: float
    relative_error: float

    def axis_point(self, observation: OrbitObservation) -> Vec3:
        right, forward = horizontal_basis(observation.right, self.up)
        return add(observation.camera.origin, add(mul(right, self.side), mul(forward, self.forward)))


def horizontal_basis(right: Vec3, up: Vec3) -> tuple[Vec3, Vec3]:
    horizontal = unit(sub(right, mul(up, dot(right, up))))
    forward = unit(tuple(np.cross(horizontal, up)))
    return horizontal, forward


def fit_orbit(observations, *, max_relative_error=0.1) -> OrbitFit:
    """Recover a horizontal rotation axis from camera translations and headings."""
    if len(observations) < 2:
        raise ValueError('At least two camera poses are required')
    if not isfinite(max_relative_error) or max_relative_error < 0:
        raise ValueError('Maximum relative orbit error must be finite and nonnegative')
    rights = np.array([unit(item.right) for item in observations])
    _, singular, basis = np.linalg.svd(rights, full_matrices=True)
    if singular[1] < 0.1:
        raise ValueError('Insufficient horizontal heading change')
    up = basis[-1]
    camera_up = -np.mean([np.cross(item.camera.direction, item.right) for item in observations], axis=0)
    if np.dot(up, camera_up) < 0:
        up = -up
    if np.max(np.abs(rights @ up)) > 0.05:
        raise ValueError('Camera headings do not share a horizontal rotation axis')
    centers = np.array([item.camera.origin for item in observations])
    frames = np.array([np.column_stack(horizontal_basis(item.right, up)) for item in observations])
    horizontal_centers = centers - (centers @ up)[:, None] * up
    centered_frames = frames - frames.mean(axis=0)
    displacement = horizontal_centers.mean(axis=0) - horizontal_centers
    offset, _, rank, _ = np.linalg.lstsq(centered_frames.reshape(-1, 2), displacement.reshape(-1), rcond=None)
    radius = float(np.linalg.norm(offset))
    if rank < 2 or not isfinite(radius) or radius < 1e-8:
        raise ValueError('Camera did not move around a measurable rotation center')
    axis_points = centers + frames @ offset
    center = axis_points.mean(axis=0)
    relative_error = float(np.max(np.linalg.norm(axis_points - center, axis=1)) / radius)
    if relative_error > max_relative_error:
        raise ValueError(f'Camera trajectory does not share a stationary orbit center ({relative_error:.1%} > {max_relative_error:.1%})')
    return OrbitFit(tuple(center), tuple(up), float(offset[0]), float(offset[1]), radius, relative_error)


class MapGround:
    """Estimate the local floor below an orbit axis using reconstructed map points."""
    def __init__(self, points):
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        self.points = points[np.all(np.isfinite(points), axis=1)]

    def __call__(self, orbit: OrbitFit) -> GroundPlane:
        if len(self.points) < 12:
            raise ValueError('Map has too few points to determine ground height')
        center, up = np.asarray(orbit.center), np.asarray(orbit.up)
        displacement = self.points - center
        heights = displacement @ up
        horizontal = displacement - heights[:, None] * up
        squared = np.sum(horizontal ** 2, axis=1)
        selection = ((squared <= (0.65 * orbit.radius) ** 2)
                     & (heights < 0.05 * orbit.radius) & (heights > -4 * orbit.radius))
        candidates = np.flatnonzero(selection)
        if len(candidates) < 12:
            raise ValueError('No local ground points below the camera orbit; ground height is unknown')
        candidates = candidates[np.argsort(squared[candidates])[:512]]
        points = self.points[candidates]
        tolerance = 0.025 * orbit.radius
        generator = np.random.default_rng(0)
        best = None
        for _ in range(160):
            triple = points[generator.choice(len(points), 3, replace=False)]
            normal = np.cross(triple[1] - triple[0], triple[2] - triple[0])
            magnitude = np.linalg.norm(normal)
            if magnitude < 1e-10:
                continue
            normal /= magnitude
            if abs(normal @ up) < 0.85:
                continue
            mask = np.abs((points - triple[0]) @ normal) <= tolerance
            if best is None or mask.sum() > best.sum():
                best = mask
        if best is None or best.sum() < max(12, 0.3 * len(points)):
            raise ValueError('Local map points do not define a reliable ground plane')
        ground = points[best]
        centroid = ground.mean(axis=0)
        _, singular, basis = np.linalg.svd(ground - centroid, full_matrices=False)
        if singular[1] / sqrt(len(ground)) < 0.03 * orbit.radius:
            raise ValueError('Local ground points cover too little surface area')
        normal = basis[-1]
        if normal @ up < 0:
            normal = -normal
        if normal @ up < 0.85:
            raise ValueError('Local ground plane is too steep')
        plane = GroundPlane(tuple(normal), float(normal @ centroid))
        foot = plane.intersect(orbit.center, orbit.up)
        height = dot(sub(orbit.center, foot), orbit.up)
        if not 0 <= height <= 4 * orbit.radius:
            raise ValueError('Local ground plane is not below the camera orbit')
        return plane
