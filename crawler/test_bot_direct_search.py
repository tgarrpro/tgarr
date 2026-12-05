import asyncio
import sys
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
import bot_direct_search as direct


def page(n,last=False):
    text='三国演义 第%d集'%n
    entity=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url='https://t.me/sotv?start=ep%d'%n)
    buttons=[NS(text='◀ 上一页',callback_data=b'prev')] if last else [NS(text='下一页 ▶',callback_data=b'next')]
    return NS(id=101,chat=NS(id=7),from_user=NS(id=7),text=text,entities=[entity],
              reply_markup=NS(inline_keyboard=[buttons]),outgoing=False)


class Conn:
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetch(self,sql,*args):
        return [{'alias':'sotv'}] if 'bot_index_bot_aliases' in sql else []
    async def fetchval(self,sql,*args): return None
    async def fetchrow(self,sql,*args):
        return {'cursor_message_id':None,'cursor_digest':None,'pages':0,'callback_inflight':False}
class Pool:
    def acquire(self): return Conn()


class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_cooldown_after_claim_defers_without_contact(self):
        async def forbidden(*args, **kwargs): self.fail('unexpected Telegram request')
        with patch.object(direct, '_eligible', AsyncMock(return_value={'username':'sotv'})), \
             patch.object(Conn, 'fetchval', AsyncMock(return_value=1)), \
             patch.object(direct.jobs, 'defer_unsent', AsyncMock(return_value=True)) as deferred:
            result = await direct.execute(Pool(), object(), forbidden, 1,
                {'id':3, 'bot_id':7, 'query':'test', 'request_message_id':None}, history=forbidden)
        self.assertEqual(result, 'deferred')
        deferred.assert_awaited_once()

    async def test_search_sends_once_persists_each_page_and_finishes(self):
        state={'sent':0,'page':0,'callbacks':0}; saved=[]; methods=[]
        pages=[page(1),page(2,last=True)]
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
            async def send_message(self,bot,query): state['sent']+=1; return NS(id=100)
            async def resolve_peer(self,bot): return 'verified-peer'
            async def invoke(self,request,retries=10,sleep_threshold=0):
                assert retries==1 and sleep_threshold==0
                state['callbacks']+=1; state['page']=1
        async def limited(method,fn,**kwargs): methods.append(method); return await fn()
        async def history(client,bot): return [pages[state['page']]] if state['sent'] else []
        async def save(conn,account,job_id,p): saved.append(p['links'][0]['start']); return True
        raw=NS(functions=NS(messages=NS(GetBotCallbackAnswer=lambda **kwargs:kwargs)))
        patches=[patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})),
                 patch.object(direct.jobs,'begin_send',AsyncMock(return_value=True)),
                 patch.object(direct.jobs,'sent',AsyncMock(return_value=True)),
                 patch.object(direct.jobs,'save_page',save),
                 patch.object(direct.jobs,'before_callback',AsyncMock(return_value=True)),
                 patch.object(direct.jobs,'finish',AsyncMock(return_value='complete')),
                 patch.dict(sys.modules,{'pyrogram':NS(raw=raw)})]
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in patches: stack.enter_context(p)
            result=await direct.execute(Pool(),Client(),limited,1,
                {'id':3,'bot_id':7,'query':'三国演义','request_message_id':None},history=history)
        self.assertEqual(result,'complete')
        self.assertEqual(saved,['ep1','ep2'])
        self.assertEqual((state['sent'],state['callbacks']),(1,1))
        self.assertIn('bot_search',methods); self.assertIn('bot_callback',methods)

    async def test_recent_user_activity_defers_without_sending(self):
        called=[]
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
            async def send_message(self,*args): called.append('sent')
        async def limited(method,fn,**kwargs): return await fn()
        async def history(client,bot): return [NS(id=99,outgoing=True,from_user=NS(id=1),date=datetime.now(timezone.utc))]
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(direct.jobs,'defer_unsent',AsyncMock(return_value=True)) as deferred:
            result=await direct.execute(Pool(),Client(),limited,1,
                {'id':3,'bot_id':7,'query':'三国演义','request_message_id':None},history=history)
        self.assertEqual(result,'deferred'); self.assertEqual(called,[]); deferred.assert_awaited_once()

    async def test_budget_failure_before_transport_is_deferred_not_ambiguous(self):
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
            async def send_message(self,*args): self.fail('must not send')
        async def limited(method,fn,**kwargs):
            if method=='bot_search': raise RuntimeError('budget')
            return await fn()
        async def history(client,bot): return []
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(direct.jobs,'begin_send',AsyncMock(return_value=True)), \
             patch.object(direct.jobs,'defer_before_send',AsyncMock(return_value=True)) as deferred, \
             patch.object(direct.jobs,'finish',AsyncMock()) as finish:
            result=await direct.execute(Pool(),Client(),limited,1,
                {'id':3,'bot_id':7,'query':'三国演义','request_message_id':None},history=history)
        self.assertEqual(result,'deferred'); deferred.assert_awaited_once(); finish.assert_not_awaited()

    async def test_callback_gate_failure_clears_only_unsent_marker(self):
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
            async def send_message(self,bot,query): return NS(id=100)
            async def resolve_peer(self,bot): return 'peer'
            async def invoke(self,*args,**kwargs): raise AssertionError('must not invoke callback')
        async def limited(method,fn,**kwargs):
            if method=='bot_callback': raise RuntimeError('budget')
            return await fn()
        async def history(client,bot): return [page(1)]
        async def no_sleep(*args): pass
        raw=NS(functions=NS(messages=NS(GetBotCallbackAnswer=lambda **kwargs:kwargs)))
        from contextlib import ExitStack
        patches=[patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})),
            patch.object(direct.jobs,'begin_send',AsyncMock(return_value=True)),
            patch.object(direct.jobs,'sent',AsyncMock(return_value=True)),
            patch.object(direct.jobs,'save_page',AsyncMock(return_value=True)),
            patch.object(direct.jobs,'before_callback',AsyncMock(return_value=True)),
            patch.object(direct.jobs,'cancel_before_callback',AsyncMock(return_value=True)),
            patch.object(direct.jobs,'finish',AsyncMock(return_value='partial')),
            patch.object(direct.asyncio,'sleep',no_sleep),patch.dict(sys.modules,{'pyrogram':NS(raw=raw)})]
        with ExitStack() as stack:
            for p in patches: stack.enter_context(p)
            result=await direct.execute(Pool(),Client(),limited,1,
                {'id':3,'bot_id':7,'query':'三国演义','request_message_id':None},history=history)
            direct.jobs.cancel_before_callback.assert_awaited_once()
        self.assertEqual(result,'partial')

class ReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_next_page_may_be_a_new_message(self):
        item=page(2); item.id=102
        item.reply_markup.inline_keyboard[0]=[NS(text='2/3',callback_data=b'noop'),NS(text='next',callback_data=b'next')]
        job={'id':3,'bot_id':7,'query':page(1).text[:4],'request_message_id':100,'cursor_message_id':101,
             'cursor_page':1,'cursor_page_total':3,'cursor_digest':'a'*64}
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
        async def limited(method,fn,**kwargs): return await fn()
        async def history(*args): return [item]
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(direct.jobs,'save_reconciled_page',AsyncMock(return_value=True)) as save, \
             patch.object(direct.jobs,'finish',AsyncMock(return_value='partial')):
            result=await direct.reconcile(Pool(),Client(),limited,1,job,history=history)
        self.assertEqual(result,'partial');self.assertEqual(save.await_args.args[-1]['message_id'],102)

    async def test_only_confirmed_next_page_is_saved_without_sending(self):
        item=page(2); item.reply_markup.inline_keyboard[0]=[NS(text='2/3',callback_data=b'noop'),NS(text='next',callback_data=b'next')]
        job={'id':3,'bot_id':7,'query':page(1).text[:4],'request_message_id':100,'cursor_message_id':101,
             'cursor_page':1,'cursor_page_total':3,'cursor_digest':'a'*64}
        calls=[]
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
        async def limited(method,fn,**kwargs): calls.append(method); return await fn()
        async def history(*args): return [item]
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(direct.jobs,'save_reconciled_page',AsyncMock(return_value=True)) as save, \
             patch.object(direct.jobs,'finish',AsyncMock(return_value='partial')):
            result=await direct.reconcile(Pool(),Client(),limited,1,job,history=history)
        self.assertEqual(result,'partial');self.assertEqual(save.await_args.args[-1]['page_number'],2)
        self.assertNotIn('bot_search',calls);self.assertNotIn('bot_callback',calls)

    async def test_active_backoff_never_reads_or_contacts_bot(self):
        job={'id':3,'bot_id':7,'query':page(1).text[:4],'request_message_id':100,'cursor_message_id':101,
             'cursor_page':1,'cursor_page_total':3,'cursor_digest':'a'*64}
        async def forbidden(*args,**kwargs): self.fail('unexpected Telegram request')
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(Conn,'fetchval',AsyncMock(return_value=1)), \
             patch.object(direct.jobs,'save_reconciled_page',AsyncMock()) as save, \
             patch.object(direct.jobs,'finish',AsyncMock(return_value='ambiguous')):
            result=await direct.reconcile(Pool(),object(),forbidden,1,job,history=forbidden)
        self.assertEqual(result,'ambiguous');save.assert_not_awaited()

    async def test_changed_total_or_user_activity_remains_ambiguous(self):
        item=page(3);item.reply_markup.inline_keyboard[0]=[NS(text='3/4',callback_data=b'noop')]
        job={'id':3,'bot_id':7,'query':page(1).text[:4],'request_message_id':100,'cursor_message_id':101,
             'cursor_page':1,'cursor_page_total':3,'cursor_digest':'a'*64}
        class Client:
            async def get_me(self): return NS(id=1)
            async def get_users(self,name): return NS(id=7,is_bot=True)
        async def limited(method,fn,**kwargs): return await fn()
        async def history(*args): return [item]
        with patch.object(direct,'_eligible',AsyncMock(return_value={'username':'sotv'})), \
             patch.object(direct.jobs,'save_reconciled_page',AsyncMock()) as save, \
             patch.object(direct.jobs,'finish',AsyncMock(return_value='ambiguous')):
            result=await direct.reconcile(Pool(),Client(),limited,1,job,history=history)
        self.assertEqual(result,'ambiguous');save.assert_not_awaited()


if __name__=='__main__': unittest.main()
