"""A registry from before the durable protocol still gets whole-window reports (0.5.20 stopped
the shared Usenet index for every install, because tgarr.me answered 404 to the capability
question)."""
import gzip,io,json,unittest
from unittest.mock import patch
import usenet_client,usenet_outbox


class Reply:
    def __init__(self,body):
        self.data=io.BytesIO(body);self.headers={}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def read(self,n):return self.data.read(n)


class Tests(unittest.TestCase):
    def test_old_registry_windows_need_no_grant(self):
        wins=[{'id':1,'grp':'a'},{'id':2,'grp':'b','report_grant':'x.y'},'junk']
        self.assertEqual([w['id'] for w in usenet_outbox.eligible(wins,False)],[1,2])
        self.assertEqual([w['id'] for w in usenet_outbox.eligible(wins,True)],[2])
        self.assertEqual(usenet_outbox.eligible(None,False),[])

    def test_report_counts_every_request_body(self):
        requests=[]
        def open_(req,timeout):
            requests.append(req);return Reply(b'{"status":"ok","accepted":1,"refused":{"dup":1}}')
        cards=[{'name':'card %d'%i} for i in range(2001)]      # two calls: 2000 and 1
        sent=[]
        with patch('urllib.request.urlopen',side_effect=open_):
            out=usenet_client.report('https://example.invalid','u','0.5.21','news.example.com',7,{'headers':5},[],cards,False,sent)
        self.assertEqual(len(requests),2)
        self.assertEqual(sent,[len(r.data) for r in requests])
        self.assertEqual(out,{'accepted':2,'refused':{'dup':2}})
        first=json.loads(gzip.decompress(requests[0].data));last=json.loads(gzip.decompress(requests[1].data))
        self.assertEqual((first['window_id'],first['more'],len(first['cards'])),(7,True,2000))
        self.assertEqual((last['more'],len(last['cards']),last['stats']),(False,1,{}))
        self.assertNotIn('lease_grant',first)

    def test_report_counts_what_left_before_a_failure(self):
        calls=[]
        def open_(req,timeout):
            calls.append(req)
            if len(calls)==2:raise OSError('gone')
            return Reply(b'{"status":"ok","accepted":0}')
        sent=[]
        with patch('urllib.request.urlopen',side_effect=open_):
            with self.assertRaises(OSError):
                usenet_client.report('https://example.invalid','u','0.5.21','news.example.com',7,{},[],
                                     [{'name':str(i)} for i in range(2001)],False,sent)
        self.assertEqual(len(sent),2)                          # the second body may have left too

    def test_report_without_a_meter_is_unchanged(self):
        with patch('urllib.request.urlopen',return_value=Reply(b'{"status":"ok","accepted":3}')):
            out=usenet_client.report('https://example.invalid','u','0.5.21','news.example.com',7,{},[],[],True)
        self.assertEqual(out['accepted'],3)


if __name__=='__main__':
    unittest.main()
