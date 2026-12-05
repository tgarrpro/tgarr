import unittest
from unittest.mock import patch
import bot_media
from types import SimpleNamespace
from pyrogram import raw


class OnePage(unittest.IsolatedAsyncioTestCase):
    async def test_start_uses_official_deep_link_and_correlates_random_id(self):
        class Client:
            async def resolve_peer(self,bot): return raw.types.InputPeerUser(user_id=bot,access_hash=123)
            async def invoke(self,query,**kwargs):
                self.query=query; self.options=kwargs
                return SimpleNamespace(updates=[SimpleNamespace(random_id=query.random_id,id=100)])
        client=Client()
        self.assertEqual(await bot_media._start_link(client,42,'payload'),100)
        self.assertIsInstance(client.query,raw.functions.messages.StartBot)
        self.assertEqual(client.query.start_param,'payload')
        self.assertEqual(client.options['sleep_threshold'],0)

    async def test_start_without_matching_random_id_is_not_guessed(self):
        class Client:
            async def resolve_peer(self,bot): return raw.types.InputPeerUser(user_id=bot,access_hash=123)
            async def invoke(self,query,**kwargs): return SimpleNamespace(updates=[SimpleNamespace(random_id=0,id=100)])
        with self.assertRaises(ValueError): await bot_media._start_link(Client(),42,'payload')

    async def test_raw_history_is_one_bounded_request_without_internal_wait(self):
        class Client:
            def __init__(self): self.calls=[]
            async def resolve_peer(self,bot): return object()
            async def invoke(self,query,**kwargs):
                self.calls.append((query,kwargs)); return object()
        async def parse(client,answer,replies): return ['message']
        client=Client()
        with patch('pyrogram.utils.parse_messages',new=parse):
            self.assertEqual(await bot_media._recent_history(client,42),['message'])
        self.assertEqual(len(client.calls),1)
        self.assertEqual(client.calls[0][0].limit,20)
        self.assertEqual(client.calls[0][1]['sleep_threshold'],0)

    async def test_raw_older_history_uses_exclusive_offset_and_one_request(self):
        class Client:
            def __init__(self): self.calls=[]
            async def resolve_peer(self,bot): return object()
            async def invoke(self,query,**kwargs):
                self.calls.append((query,kwargs)); return object()
        async def parse(client,answer,replies): return ['older']
        client=Client()
        with patch('pyrogram.utils.parse_messages',new=parse):
            self.assertEqual(await bot_media._history_page(client,42,123),['older'])
        self.assertEqual(len(client.calls),1)
        self.assertEqual(client.calls[0][0].offset_id,123)
        self.assertEqual(client.calls[0][0].limit,20)
        self.assertEqual(client.calls[0][1]['sleep_threshold'],0)


if __name__=='__main__': unittest.main()
