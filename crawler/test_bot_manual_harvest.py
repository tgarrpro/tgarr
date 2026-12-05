import unittest
from types import SimpleNamespace as NS
from datetime import datetime,timezone,timedelta
import bot_manual_harvest as harvest

def message(text,bot=7,link='https://t.me/sotv?start=abc'):
    e=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url=link)
    return NS(id=55,chat=NS(id=bot),from_user=NS(id=bot),text=text,entities=[e])

class HarvestTests(unittest.IsolatedAsyncioTestCase):
    def test_historical_file_reply_requires_exact_account_and_bot(self):
        now=datetime.now(timezone.utc)
        sent=NS(id=10,chat=NS(id=7),from_user=NS(id=1),outgoing=True,text='/start abc',date=now-timedelta(hours=1))
        media=NS(id=11,chat=NS(id=7),from_user=NS(id=7),reply_to_message_id=10,
                 video=NS(file_name='episode.mp4'),document=None)
        self.assertEqual(harvest.historical_file_replies([media,sent],1,7,now),[('abc',10,sent.date)])
        media.reply_to_message_id=9
        self.assertEqual(harvest.historical_file_replies([media,sent],1,7,now),[])
        media.reply_to_message_id=10;media.from_user.id=8
        self.assertEqual(harvest.historical_file_replies([media,sent],1,7,now),[])
        media.from_user.id=7;sent.date=now-timedelta(days=2)
        self.assertEqual(harvest.historical_file_replies([media,sent],1,7,now),[])

    def test_only_title_matches_from_the_allowed_bot(self):
        aliases={'sotv':7}
        self.assertEqual(len(harvest.matching_entries(message('三国演义 60 电视剧'),7,'三国演义',aliases)),1)
        self.assertEqual(harvest.matching_entries(message('其他片'),7,'三国演义',aliases),[])
        self.assertEqual(harvest.matching_entries(message('三国演义',bot=8),7,'三国演义',aliases),[])
        self.assertEqual(harvest.matching_entries(message('三国演义',link='https://t.me/privatebot?start=x'),7,'三国演义',aliases),[])

    async def test_without_explicit_eligibility_nothing_is_read(self):
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def fetchrow(self,sql,*args):
                self_sql=sql.lower()
                assert 'p.enabled' in self_sql and "p.adapter='sotv-v1'" in self_sql and "r.state='ready'" in self_sql
                return None
        class Pool:
            def acquire(self): return Conn()
        async def forbidden(*args,**kwargs): self.fail('unapproved private dialog must not be read')
        self.assertEqual(await harvest.harvest_once(Pool(),None,forbidden,1,7,'三国演义',history=forbidden),0)

    async def test_candidates_stay_account_local_and_are_not_federated(self):
        writes=[]
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self): return self
            async def fetchrow(self,*args): return {'username':'sotv'}
            async def fetch(self,*args): return [{'alias':'sotv'}]
            async def fetchval(self,*args): return True
            async def executemany(self,sql,values): writes.append((sql,values))
        class Pool:
            def acquire(self): return Conn()
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
        async def limited(_method,fn,**kwargs): return await fn()
        async def history(client,bot): return [message('三国演义 60 电视剧'),message('不相关')]
        result=await harvest.harvest_once(Pool(),Client(),limited,1,7,'三国演义',history=history)
        self.assertEqual(result,1)
        self.assertEqual(len(writes),2)
        self.assertIn('bot_direct_candidates',writes[0][0])
        self.assertEqual(writes[0][1][0][:3],(1,7,'abc'))
        self.assertIn('bot_direct_navigation',writes[1][0])

    async def test_passive_reads_only_after_latest_user_query(self):
        writes=[]; methods=[]
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self): return self
            async def fetchrow(self,*args): return {'username':'sotv'}
            async def fetch(self,*args): return [{'alias':'sotv'}]
            async def fetchval(self,*args): return True
            async def executemany(self,sql,values): writes.append((sql,values))
        class Pool:
            def acquire(self): return Conn()
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
        async def limited(method,fn,**kwargs):
            methods.append((method,kwargs.get('user'))); return await fn()
        before=message('三国演义 第1集',link='https://t.me/sotv?start=before'); before.id=10
        request=NS(id=20,chat=NS(id=7),from_user=NS(id=1),text='三国演义',outgoing=True)
        after=message('三国演义 第2集',link='https://t.me/sotv?start=after'); after.id=21
        async def history(client,bot): return [after,request,before]
        self.assertEqual(await harvest.harvest_once(Pool(),Client(),limited,1,7,None,history=history),1)
        self.assertEqual([x[2] for x in writes[0][1]],['after'])
        self.assertTrue(all(not user for _,user in methods))
        request.text='/start token'; writes.clear()
        self.assertEqual(await harvest.harvest_once(Pool(),Client(),limited,1,7,None,history=history),0)
        self.assertEqual(writes,[])

    async def test_observer_only_accepts_user_bot_searches(self):
        calls=[]
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def fetchval(self,sql,*args): calls.append((sql,args)); return 5
        class Pool:
            def acquire(self): return Conn()
        msg=NS(id=99,outgoing=True,from_user=NS(id=1),chat=NS(id=7,type=NS(name='BOT')),text=' 三国演义 ')
        self.assertTrue(await harvest.observe_outgoing(Pool(),1,msg))
        self.assertEqual(calls[0][1],(1,7,'三国演义',99))
        self.assertIn("j.state='sending'",calls[0][0])
        msg.chat.type.name='PRIVATE'; self.assertFalse(await harvest.observe_outgoing(Pool(),1,msg))
        msg.chat.type.name='BOT'; msg.text='/start secret'; self.assertFalse(await harvest.observe_outgoing(Pool(),1,msg))
        msg.text='三国演义'; msg.from_user.id=2; self.assertFalse(await harvest.observe_outgoing(Pool(),1,msg))
        self.assertEqual(len(calls),1)

if __name__=='__main__': unittest.main()
