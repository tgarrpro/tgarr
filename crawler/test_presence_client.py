import unittest
from presence_client import check, decode, partition


class TestPresence(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_request(self):
        async def post(path, payload):
            self.assertEqual(path, '/api/v1/resources/presence-v1')
            self.assertEqual(payload['entries'][1][1], 'otherchan')
            return {'status': 'ok', 'version': 1, 'count': 3, 'present': 'BQ=='}
        flags = await check(post, 'abc', [['f', 'publicchan', 12], ['f', 'otherchan', 12], ['f', 'publicchan', 12]])
        self.assertEqual(flags, [True, False, True])

    async def test_failure_propagates(self):
        async def post(path, payload): raise OSError('offline')
        with self.assertRaises(OSError):
            await check(post, 'abc', [['f', 'publicchan', 12]])

    def test_bad_response_is_not_confirmation(self):
        for result in ({'status': 'ok', 'version': 1, 'count': 1, 'present': '/w=='},
                       {'status': 'ok', 'version': True, 'count': 1, 'present': 'AQ=='},
                       {'status': 'ok', 'version': 1, 'count': 2, 'present': 'AQ=='},
                       {'status': 'ok', 'version': 1, 'count': 1, 'present': '!!'}):
            with self.assertRaises(ValueError): decode(result, 1)

    def test_fallback_sends_every_location(self):
        rows = [{'id': 1}, {'id': 2}, {'id': 3}]
        self.assertEqual(partition(rows, None), (rows, []))
        self.assertEqual(partition(rows, [True, False, True]), ([rows[1]], [1, 3]))
        for bad in ([True], [True, 1, False]):
            with self.assertRaises(ValueError): partition(rows, bad)
