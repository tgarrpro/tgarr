import unittest
from upload_budget import DEFAULT_BYTES, daily_limit, fit_resources, fit_presence, fit_channel_batches, reserve, seconds_until_utc_reset, lane_ceiling, seconds_until_budget_window
import gzip
import json


class Budgets(unittest.IsolatedAsyncioTestCase):
    def test_limits(self):
        self.assertEqual(daily_limit(None), DEFAULT_BYTES)
        self.assertEqual(daily_limit('bad'), DEFAULT_BYTES)
        self.assertEqual(daily_limit('-1'), 0)
        self.assertEqual(daily_limit(str(2**50)), 2**40)

    def test_reset_is_next_utc_day(self):
        self.assertEqual(seconds_until_utc_reset(0),86400)
        self.assertEqual(seconds_until_utc_reset(86399),1)
        self.assertEqual(seconds_until_utc_reset(86400),86400)
        with self.assertRaises(ValueError): seconds_until_utc_reset(-1)

    def test_lane_reservation_and_borrow_windows(self):
        self.assertEqual(lane_ceiling(1000,0),750)
        self.assertEqual(lane_ceiling(1000,43199),750)
        self.assertEqual(lane_ceiling(1000,43200),1000)
        self.assertEqual(lane_ceiling(1000,86400),750)
        self.assertEqual(seconds_until_budget_window(43199),1)
        self.assertEqual(seconds_until_budget_window(43200),43200)

    async def test_invalid_reservations_do_not_touch_database(self):
        for amount, limit in ((0,1), (-1,1), (True,10), (1,-1)):
            with self.assertRaises(ValueError):
                await reserve(None, amount, limit)

    def test_bounded_prefix_preserves_unsent_rows(self):
        rows = [{'name': str(i) * 30} for i in range(100)]
        payload = {'instance_uuid': 'test', 'resources': rows}
        count, raw, zipped = fit_resources(payload, 250)
        self.assertGreater(count, 0)
        self.assertLess(count, len(rows))
        self.assertLessEqual(len(zipped), 250)
        self.assertEqual(json.loads(gzip.decompress(zipped))['resources'], rows[:count])
        self.assertEqual(json.loads(raw)['resources'], rows[:count])
        self.assertEqual(fit_resources(payload, 1)[0], 0)

    def test_presence_check_itself_has_a_small_budget(self):
        payload = {'instance_uuid':'test','entries':[[str(i)*25,'publicchan',i] for i in range(100)]}
        count = fit_presence(payload, 200)
        self.assertGreater(count, 0)
        self.assertLess(count, len(payload['entries']))
        actual = gzip.compress(json.dumps({**payload,'entries':payload['entries'][:count]}).encode(), compresslevel=5)
        self.assertLessEqual(len(actual), 200)

    def test_channel_and_seed_batch_fit_without_dropping_suffixes(self):
        payload = {'instance_uuid':'test', 'channels':[{'username':str(i)*30} for i in range(50)],
                   'seed_mentions':[{'username':str(i)*20} for i in range(50)]}
        a, b, raw, body = fit_channel_batches(payload, 200)
        self.assertGreater(a+b, 0)
        self.assertLess(a+b, 100)
        self.assertLessEqual(len(body), 200)
        encoded = json.loads(raw)
        self.assertEqual(encoded['channels'], payload['channels'][:a])
        self.assertEqual(encoded['seed_mentions'], payload['seed_mentions'][:b])
        self.assertEqual(fit_channel_batches(payload, 1)[:2], (0, 0))


if __name__ == '__main__': unittest.main()
