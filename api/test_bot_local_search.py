import re,unittest
import bot_media_api as api

class Conn:
    def __init__(self,rows): self.rows=rows
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetch(self,sql,account,words,offset):
        assert account==1 and words==['三国演义']
        return self.rows[offset:offset+151]
class Pool:
    def __init__(self,rows): self.rows=rows
    def acquire(self): return Conn(self.rows)

def entry(n):
    return {'bot_id':7,'start_payload':'p%d'%n,'title':'三国演义 第%d集'%n,
            'username':'sotv','bot_title':'sotv','audience':'sfw'}

class Search(unittest.IsolatedAsyncioTestCase):
    async def test_local_pages_do_not_call_center_and_resolve_again(self):
        pool=Pool([entry(i) for i in range(74)]); rx=re.compile('never')
        first,cursor=await api.search(pool,'https://invalid',1,'三国演义',0,'sfw',rx,rx)
        self.assertEqual(len(first),50); self.assertEqual(cursor,50)
        second,last=await api.search(pool,'https://invalid',1,'三国演义',cursor,'sfw',rx,rx)
        self.assertEqual(len(second),24); self.assertEqual(last,cursor)
        again,_=await api.search(pool,'https://invalid',1,'三国演义',0,'sfw',rx,rx)
        self.assertEqual(again[0],first[0])
    async def test_safety_filter_and_invalid_payload(self):
        rows=[entry(1),entry(2),entry(3)]
        rows[0]['title']='三国演义 blocked'
        rows[1]['audience']='nsfw'
        rows[2]['start_payload']='../unsafe'
        items,_,found=await api._search_local(Pool(rows),1,'三国演义',0,'sfw',re.compile('adult'),re.compile('blocked'))
        self.assertTrue(found); self.assertEqual(items,[])

if __name__=='__main__': unittest.main()
