import asyncio
import io
import json
import unittest
import urllib.error
import debrid_real


class Response:
    status = 200
    def __init__(self, body): self.body = json.dumps(body).encode()
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit): return self.body[:limit]


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_requests_use_bearer_header_and_preserve_id(self):
        requests=[]
        def fake(req, timeout):
            requests.append(req)
            return Response({'id':'ABC123'})
        client=debrid_real.RealDebrid('secret',fake)
        self.assertEqual(await client.add_magnet('magnet:?xt=urn:btih:123'), 'ABC123')
        self.assertEqual(requests[0].get_header('Authorization'), 'Bearer secret')
        self.assertNotIn('secret',requests[0].full_url)
        self.assertIn(b'magnet=',requests[0].data)
        await client.select_files('ABC123',[2,7])
        self.assertEqual(requests[-1].data,b'files=2%2C7')

    async def test_rate_limit_is_reported_without_retry_or_sensitive_error(self):
        calls=[]
        def fake(req,timeout):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url,429,'secret',{'Retry-After':'90'},io.BytesIO(b'{"error_code":34}'))
        with self.assertRaises(debrid_real.ProviderError) as raised:
            await debrid_real.RealDebrid('secret',fake).user()
        self.assertEqual((raised.exception.status,raised.exception.code,raised.exception.retry_after),(429,34,'90'))
        self.assertNotIn('secret',str(raised.exception))
        self.assertEqual(len(calls),1)

    async def test_rejects_invalid_inputs_before_network(self):
        def fake(*args,**kwargs): self.fail('unexpected network')
        client=debrid_real.RealDebrid('secret',fake)
        with self.assertRaises(ValueError): await client.add_magnet('https://invalid')
        with self.assertRaises(ValueError): await client.info('../bad')
        with self.assertRaises(ValueError): await client.select_files('ABC',[True])
        with self.assertRaises(ValueError): await client.unrestrict('https://user:pass@example.org/file')


if __name__ == '__main__': unittest.main()
