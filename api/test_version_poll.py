import unittest
from version_poll import INTERVAL, RETRY, due_in, retry_in


class VersionPolling(unittest.TestCase):
    def test_restart_does_not_trigger_early_check(self):
        self.assertEqual(due_in('100000', 100000 + 3600), INTERVAL - 3600)
        self.assertEqual(due_in('100000', 100000 + INTERVAL), 0)

    def test_invalid_and_clock_skew(self):
        for value in (None, '', 'NaN', '-1', 'bad'):
            self.assertEqual(due_in(value, 100000), 0)
        self.assertEqual(due_in('200000', 100000), 0)
        self.assertEqual(due_in('100100', 100000), INTERVAL)

    def test_failed_attempt_is_not_retried_on_each_restart(self):
        self.assertEqual(retry_in('100000', 100100), RETRY - 100)
        self.assertEqual(retry_in('100000', 100000 + RETRY), 0)


if __name__ == '__main__':
    unittest.main()
