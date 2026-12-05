import io
import json
import unittest
import urllib.error
from unittest.mock import patch
import bot_search_client as search


PAGE={'status':'ok','next':1,'items':[{'id':1,'bot_id':42,'start':'abc','title':'Episode','audience':'sfw',
     'locations':[{'chat_id':-100,'chat_username':'publicgroup','sender_id':7,'sender_username':'senderbot','message_id':9}]}]}


class Response:
    headers={'etag':'W/"example"'}
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return json.dumps(PAGE).encode()[:n]


class Search(unittest.TestCase):
    def setUp(self): search._cache.clear()

    def test_revalidates_and_reuses_only_304(self):
        seen=[]
        def send(request,timeout):
            seen.append(request)
            if len(seen)==1: return Response()
            raise urllib.error.HTTPError(request.full_url,304,'not modified',{},io.BytesIO())
        with patch('urllib.request.urlopen',side_effect=send):
            self.assertEqual(search.search('https://example.invalid','Episode'),PAGE)
            self.assertEqual(search.search('https://example.invalid','Episode'),PAGE)
        self.assertEqual(seen[1].get_header('If-none-match'),'W/"example"')

    def test_offline_never_returns_stale_results(self):
        with patch('urllib.request.urlopen',return_value=Response()):
            search.search('https://example.invalid','Episode')
        with patch('urllib.request.urlopen',side_effect=OSError('offline')):
            with self.assertRaises(OSError): search.search('https://example.invalid','Episode')

    def test_invalid_location_is_rejected(self):
        bad=json.loads(json.dumps(PAGE)); bad['items'][0]['locations'][0]['chat_id']=100
        with self.assertRaises(ValueError): search.validate(bad,0,50)


if __name__=='__main__': unittest.main()
