import unittest
from bot_scan import Snapshot, advance, next_window, next_window_after_gap


class Checkpoints(unittest.TestCase):
    def test_snapshot_and_exhaustion(self):
        state = advance(Snapshot(100, 101), [100, 98, 90])
        self.assertEqual((state.before_id, state.seen, state.status), (90, 3, 'running'))
        state = advance(state, [89, 1], exhausted=True)
        self.assertEqual((state.seen, state.status), (5, 'complete'))

    def test_empty_page_is_not_assumed_complete(self):
        partial = advance(Snapshot(10, 11), [])
        self.assertEqual(partial.status, 'partial')
        resumed = advance(partial, [10, 9])
        self.assertEqual((resumed.status, resumed.before_id, resumed.seen), ('running', 9, 2))

    def test_reject_overlapping_and_unordered_pages(self):
        for ids in ([10, 10], [9, 10], [11], [0], [True], ['10']):
            with self.assertRaises(ValueError):
                advance(Snapshot(10, 11), ids)

    def test_window_boundary_second_is_not_skipped(self):
        self.assertEqual(next_window(10000, 1234, 90), {'max_date': 1235, 'before_id': 90})
        self.assertIsNone(next_window(9999, 1234, 90))
        self.assertIsNone(next_window(10000, 1234, 90, previous_max_date=1235))

    def test_early_empty_page_uses_a_strictly_older_window(self):
        self.assertEqual(next_window_after_gap(9998,1234,90),{'max_date':1235,'before_id':90})
        self.assertIsNone(next_window_after_gap(0,1234,90))
        self.assertIsNone(next_window_after_gap(9998,1234,90,previous_max_date=1235))
        self.assertIsNone(next_window_after_gap(9998,0,90))


if __name__ == '__main__':
    unittest.main()
