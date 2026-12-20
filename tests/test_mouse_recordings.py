import unittest

from modules.control.aim_curve import project, recorded_segments


class RecordedSegmentsTests(unittest.TestCase):
    def test_last_miss_restarts_path_and_trims_only_initial_wait(self):
        events = [
            [0, 'hit', 100, 100],
            [.1, 'move', 125, 100],
            [.2, 'miss', 150, 100],
            [.3, 'move', 170, 100],
            [.4, 'miss', 200, 100],
            [1.25, 'move', 200, 100],
            [1.2578125, 'move', 225, 110],
            [1.375, 'move', 225, 110],
            [1.5, 'hit', 300, 100],
        ]

        segment, = recorded_segments([{'events': events}])

        self.assertEqual([t for t, _, _ in segment], [0, .0078125, .125, .25])
        self.assertEqual(
            project(segment, (200, 100), (300, 100)),
            [(200, 100), (225, 110), (225, 110), (300, 100)],
        )
        self.assertEqual(events[4], [.4, 'miss', 200, 100])

    def test_old_recording_with_no_stationary_samples_starts_immediately(self):
        events = [
            [0, 'miss', 100, 100],
            [2, 'move', 135, 120],
            [2.25, 'hit', 200, 100],
        ]

        segment, = recorded_segments([{'events': events}])

        self.assertEqual(segment[0], (0, 0, 0))
        self.assertAlmostEqual(segment[-1][0] - segment[1][0], .25)
        self.assertAlmostEqual(segment[1][0], .012)
