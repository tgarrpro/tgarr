import gzip,io,json,unittest
import central_response as c
class Response:
 def __init__(self,data,encoding=''):self.buf=io.BytesIO(data);self.headers={'content-encoding':encoding}
 def read(self,n):return self.buf.read(n)
class Tests(unittest.TestCase):
 def test_json_and_gzip(self):
  raw=json.dumps({'status':'ok'}).encode()
  self.assertEqual(c.read_json(Response(raw)),{'status':'ok'})
  self.assertEqual(c.read_json(Response(gzip.compress(raw),'gzip')),{'status':'ok'})
 def test_oversized_malformed_or_concatenated_response_fails_closed(self):
  cases=[Response(b' '* (c.MAX_WIRE+1)),Response(gzip.compress(b' '*(c.MAX_BODY+1)),'gzip'),
         Response(gzip.compress(b'{}')+gzip.compress(b'{}'),'gzip'),Response(b'broken','gzip'),Response(b'{}','br'),Response(b'{','')]
  for r in cases:
   with self.subTest(encoding=r.headers['content-encoding']),self.assertRaises((ValueError,UnicodeError)):c.read_json(r)
if __name__=='__main__':unittest.main()
