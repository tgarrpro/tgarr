import unittest
from types import SimpleNamespace
from bot_peers import resolve_source


class Client:
    def __init__(self):
        self.chat = SimpleNamespace(id=-100, type=SimpleNamespace(name='SUPERGROUP'))
        self.sender = SimpleNamespace(id=42, is_bot=True)
        self.resolved = []
    async def get_chat(self, name): return self.chat
    async def get_users(self, name): return self.sender
    async def resolve_peer(self, peer):
        self.resolved.append(peer)
        return 'peer:' + str(peer)


async def limited(method, call, **kwargs): return await call()


class Peers(unittest.IsolatedAsyncioTestCase):
    async def test_verified_id_and_bot_type(self):
        client = Client()
        self.assertEqual(await resolve_source(client,limited,-100,'publicgroup',42,'senderbot'),
                         ('peer:-100','peer:42'))
        self.assertEqual(client.resolved, [-100,42])

    async def test_changed_or_private_identity_does_not_resolve_peer(self):
        for field, value in [('chat_id',-101), ('chat_type','PRIVATE'),
                             ('sender_id',43), ('sender_bot',False)]:
            client = Client()
            if field == 'chat_id': client.chat.id = value
            if field == 'chat_type': client.chat.type.name = value
            if field == 'sender_id': client.sender.id = value
            if field == 'sender_bot': client.sender.is_bot = value
            with self.assertRaises(ValueError):
                await resolve_source(client,limited,-100,'publicgroup',42,'senderbot')
            self.assertEqual(client.resolved, [])


if __name__ == '__main__': unittest.main()
