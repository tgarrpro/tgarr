import asyncio
import unittest
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import bot_media


async def limited(name,call,**kwargs): return await call()


class Client:
    def __init__(self): self.account=1; self.bot=42; self.sent=[]; self.messages=[]
    async def get_me(self): return SimpleNamespace(id=self.account)
    async def get_users(self,name): return SimpleNamespace(id=self.bot,is_bot=True)
    async def send_message(self,bot,text):
        self.sent.append((bot,text)); return SimpleNamespace(id=100)
    async def get_chat_history(self,bot,limit):
        for message in self.messages: yield message


def reply(mid=101,chat=42,sender=42,request=100,video=True):
    return SimpleNamespace(id=mid,chat=SimpleNamespace(id=chat),from_user=SimpleNamespace(id=sender),
        reply_to_message_id=request,video=SimpleNamespace() if video else None,document=None)


class Media(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bot_media._identity_cache.clear()
        bot_media._account_identity_cache.clear()

    async def test_a_verified_identity_is_reused_for_a_quarter_of_an_hour(self):
        class CountingClient(Client):
            def __init__(self): super().__init__();self.me_calls=0;self.user_calls=0
            async def get_me(self): self.me_calls+=1;return await super().get_me()
            async def get_users(self,name): self.user_calls+=1;return await super().get_users(name)
        client=CountingClient();client.messages=[reply()]
        for _ in range(2):
            self.assertIsNotNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05,background=True))
        self.assertEqual((client.me_calls,client.user_calls),(1,1))
        client.bot=43;client.messages=[reply(chat=43,sender=43)]
        self.assertIsNotNone(await bot_media.resolve(client,limited,1,43,'otherbot','payload',timeout=.05,background=True))
        self.assertEqual((client.me_calls,client.user_calls),(1,2))
        # a grabbed link uses what is already known too: a whole series asked get_me into FloodWait
        self.assertIsNotNone(await bot_media.resolve(client,limited,1,43,'otherbot','payload',timeout=.05,background=False))
        self.assertEqual((client.me_calls,client.user_calls),(1,2))

    def test_sotv_television_title_exposes_episode_without_guessing_movie_sequels(self):
        title='三国演义 58 电视剧'
        self.assertEqual(bot_media._episode(title),58)
        self.assertEqual(bot_media.tv_metadata(title),{'type':'tv','season':1,'episode':58})
        self.assertEqual(bot_media.tv_metadata('三国演义 第2季 5 电视剧')['season'],2)
        self.assertIsNone(bot_media.tv_metadata('阿凡达 2 电影'))
        # a bare number is how most links name an episode; it is offered only to a search for a series of exactly that name
        self.assertEqual(bot_media.tv_metadata('三国演义 61'),{'type':'tv','season':1,'episode':61})
        self.assertIsNone(bot_media.tv_metadata('流浪地球 2019'))
        bare=SimpleNamespace(video=SimpleNamespace(file_name='61.mp4'),document=None,caption='三国演义 61')
        self.assertTrue(bot_media._title_matches('三国演义 61',bare))
        bare.caption='别的剧 61'
        self.assertFalse(bot_media._title_matches('三国演义 61',bare))
        bare.caption='三国演义 62'; bare.video.file_name='62.mp4'
        self.assertFalse(bot_media._title_matches('三国演义 61',bare))
        file=SimpleNamespace(video=SimpleNamespace(file_name='58.mp4'),document=None,caption='三国演义')
        self.assertTrue(bot_media._title_matches(title,file))
        file.caption='别的剧'
        self.assertFalse(bot_media._title_matches(title,file))

    async def test_late_reply_on_older_history_page_is_reused_without_send(self):
        client=Client(); offsets=[]; media=reply(mid=60,request=50)
        async def history(bot,limit,offset_id=0):
            offsets.append(offset_id)
            entries=[SimpleNamespace(id=i) for i in range(100,80,-1)] if not offset_id else [media]
            for item in entries: yield item
        client.get_chat_history=history
        result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05,
                                       background=True,prior_request_id=50)
        self.assertIs(result,media);self.assertEqual(offsets,[0,81]);self.assertEqual(client.sent,[])

    async def test_old_history_scan_is_bounded(self):
        client=Client(); offsets=[]
        async def history(bot,limit,offset_id=0):
            offsets.append(offset_id)
            top=100 if not offset_id else offset_id-1
            for i in range(top,top-20,-1): yield SimpleNamespace(id=i)
        client.get_chat_history=history
        result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05,
                                       background=True,prior_request_id=1)
        self.assertIsNone(result);self.assertEqual(len(offsets),3);self.assertEqual(client.sent,[])

    async def test_late_threaded_reply_uses_saved_request_without_resending(self):
        client=Client(); client.messages=[reply(request=50)]
        result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05,
                                       background=True,prior_request_id=50)
        self.assertIs(result,client.messages[0]); self.assertEqual(client.sent,[])
        client.messages=[]; trace=[]
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05,
                                                 background=True,prior_request_id=50,trace=trace.append))
        self.assertEqual(trace[-1],'awaiting_reply'); self.assertEqual(client.sent,[])

    async def test_background_accepts_slow_reply_without_downloading(self):
        client=Client(); clock={'now':0}; history_calls=[]
        async def history(bot,limit):
            history_calls.append(clock['now'])
            if clock['now']>=16:
                yield reply()
        client.get_chat_history=history
        async def advance(seconds): clock['now']+=seconds
        timer=SimpleNamespace(monotonic=lambda:clock['now'],time=lambda:0)
        with patch.object(bot_media,'time',timer),patch.object(bot_media.asyncio,'sleep',advance):
            result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=30,background=True)
        self.assertIsNotNone(result)
        self.assertEqual(len(client.sent),1)
        self.assertLessEqual(len(history_calls),11)

    async def test_reuses_unambiguous_reply_to_same_payload(self):
        client=Client()
        old=SimpleNamespace(id=50,from_user=SimpleNamespace(id=1),outgoing=True,text='/start payload',
                            date=datetime.now(timezone.utc)-timedelta(minutes=2))
        media=reply(mid=51,request=50)
        client.messages=[media,old]
        result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05)
        self.assertIs(result,media)
        self.assertEqual(client.sent,[])

    async def test_video_document_with_generic_mime(self):
        video=SimpleNamespace(file_name='episode.mkv',mime_type='application/octet-stream')
        other=SimpleNamespace(file_name='notes.pdf',mime_type='application/octet-stream')
        self.assertIs(bot_media._media(SimpleNamespace(video=None,document=video)),video)
        self.assertIsNone(bot_media._media(SimpleNamespace(video=None,document=other)))

    async def test_accepts_only_exact_correlated_private_reply(self):
        client=Client(); client.messages=[reply()]
        result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05)
        self.assertIs(result,client.messages[0]); self.assertEqual(client.sent,[(42,'/start payload')])

    async def test_ambiguous_and_unrelated_replies_are_skipped(self):
        client=Client(); client.messages=[reply(request=99),reply(sender=8),reply(video=False)]
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.01))
        client.messages=[reply(),reply(mid=102)]
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05))

    async def test_wrong_account_or_identity_never_sends(self):
        client=Client()
        self.assertIsNone(await bot_media.resolve(client,limited,2,42,'examplebot','payload',timeout=.05))
        client.bot=43
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.05))
        self.assertEqual(client.sent,[])

    async def test_history_timeout_retries_without_sending_twice(self):
        client=Client(); client.messages=[reply()]; calls=0; trace=[]
        async def flaky(name,call,**kwargs):
            nonlocal calls
            if name=='get_chat_history':
                calls+=1
                if calls==2: raise asyncio.TimeoutError()
            return await call()
        result=await bot_media.resolve(client,flaky,1,42,'examplebot','payload',timeout=.1,trace=trace.append)
        self.assertIs(result,client.messages[0])
        self.assertEqual(len(client.sent),1)
        self.assertIn('poll_timeout',trace)

    async def test_invalid_payload_rejected(self):
        with self.assertRaises(ValueError): await bot_media.resolve(Client(),limited,1,42,'examplebot','bad/arg')

    async def test_unthreaded_reply_requires_matching_episode_and_no_interference(self):
        client=Client()
        sent=SimpleNamespace(id=100,from_user=SimpleNamespace(id=1),outgoing=True,
                             date=datetime.now(timezone.utc)-timedelta(minutes=2))
        media=reply(request=None); media.video=SimpleNamespace(file_name='60.mp4'); media.caption='Series'
        client.messages=[media,sent]
        async def no_wait(delay): pass
        with patch('bot_media.SETTLE_SECONDS',0),patch('bot_media.asyncio.sleep',new=no_wait):
            result=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.1,expected_title='Series 第60集')
        self.assertIs(result,media)
        client.messages=[media]
        with patch('bot_media.SETTLE_SECONDS',0),patch('bot_media.asyncio.sleep',new=no_wait):
            self.assertIs(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.1,
                                                  expected_title='Series 第60集'),media)
        client.messages=[media,sent]
        media.caption='Different show'
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.1,expected_title='Series 第60集'))
        media.caption='Series'
        self.assertFalse(bot_media._title_matches('Series S02E60',SimpleNamespace(
            video=SimpleNamespace(file_name='Series S01E60.mp4'),document=None,caption='Series')))
        self.assertFalse(bot_media._title_matches('第60集',media))
        media.video.file_name='61.mp4'
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.1,expected_title='Series 第60集'))
        client.messages=[media,SimpleNamespace(id=102,from_user=SimpleNamespace(id=1),outgoing=True),sent]
        self.assertIsNone(await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.1,expected_title='Series 第60集'))


class Gate(unittest.IsolatedAsyncioTestCase):
    def answer(self,urls,text='⚠️观看影片，请先订阅频道'):
        buttons=[[SimpleNamespace(url=u)] for u in urls]
        return SimpleNamespace(id=101,chat=SimpleNamespace(id=42),from_user=SimpleNamespace(id=42),reply_to_message_id=None,
            video=None,document=None,text=text,reply_markup=SimpleNamespace(inline_keyboard=buttons))

    def test_channels_named_on_the_buttons(self):
        got=bot_media.gate_channels(self.answer(['https://t.me/somechannel','https://t.me/+AbCdEfGhIjKl','https://t.me/otherbot',
            'https://example.com/x','https://t.me/somechannel']))
        self.assertEqual(got,['somechannel','https://t.me/+AbCdEfGhIjKl'])
        self.assertEqual(bot_media.gate_channels(self.answer(['https://t.me/somechannel'],text='searching')),[])

    def test_kinds_of_answer(self):
        kind=lambda *m,**k:bot_media.answer_shape(list(m),**k)['kind']
        self.assertEqual(kind(self.answer(['https://t.me/somechannel'])),'subscribe_first')
        self.assertEqual(kind(self.answer([],text='今日次数已达上限，明天再来')),'daily_limit')
        self.assertEqual(kind(self.answer([],text='请输入验证码')),'verify_first')
        self.assertEqual(kind(self.answer([],text='资源在这里 https://pan.example.com/s/abc')),'outside_telegram')
        self.assertEqual(kind(self.answer(['https://pan.example.com/s/abc'],text='点击下载')),'outside_telegram')
        self.assertEqual(kind(self.answer(['https://t.me/x_channel'],text='点击观看')),'buttons_only')
        self.assertEqual(kind(self.answer([],text='正在处理')),'text_only')
        self.assertEqual(kind(),'no_answer'); self.assertEqual(kind(files=3),'several_files')
        shape=bot_media.answer_shape([self.answer(['https://t.me/somechannel'])])
        self.assertEqual((shape['messages'],shape['links'],shape['buttons']),(1,1,0))

    async def test_subscribes_and_asks_again_later(self):
        client=Client(); client.messages=[self.answer(['https://t.me/somechannel'])]; client.joined=[]
        async def join(name): client.joined.append(name)
        client.join_chat=join
        names=[]
        async def limited(name,call,**kw): names.append(name); return await call()
        trace=[]
        got=await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.2,trace=trace.append,auto_subscribe=True)
        self.assertIsNone(got); self.assertEqual(client.joined,['somechannel'])
        self.assertIn('join_chat',names); self.assertEqual(trace[-1],'subscribed channels=1')
        seen=[]
        client.messages=[self.answer(['https://t.me/somechannel'])]
        await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.2,observe=seen.append)
        self.assertEqual(seen[-1]['kind'],'subscribe_first')
        # switched off, or a background check: nothing is joined, and the answer is only named
        for extra in ({'auto_subscribe':False},{'auto_subscribe':True,'background':True}):
            client=Client(); client.messages=[self.answer(['https://t.me/somechannel'])]; client.joined=[]; client.join_chat=join
            trace=[]
            await bot_media.resolve(client,limited,1,42,'examplebot','payload',timeout=.2,trace=trace.append,**extra)
            self.assertEqual(client.joined,[]); self.assertEqual(trace[-1],'timeout')


if __name__=='__main__': unittest.main()
