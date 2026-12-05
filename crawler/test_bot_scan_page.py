import unittest
from types import SimpleNamespace
from bot_scan_page import scan_page


def message(mid, name, start='abc'):
    return SimpleNamespace(id=mid, chat=SimpleNamespace(id=-100123), from_user=SimpleNamespace(id=2),
        text='A title', entities=[SimpleNamespace(
        type='text_link', offset=0, length=7, url=f'https://t.me/{name}?start={start}')])


def advertisement(mid):
    return SimpleNamespace(id=mid, chat=SimpleNamespace(id=-100123), from_user=SimpleNamespace(id=2),
        text='Subscribe for updates', entities=[])


class Page(unittest.IsolatedAsyncioTestCase):
    async def test_verified_entries_and_unverified_candidates(self):
        async def fetch(*args, **kwargs): return [message(8, 'knownbot'), message(7, 'newbot')], 2
        calls = []
        async def save(*args, **kwargs):
            calls.append((args, kwargs))
            return 'checkpoint'
        result = await scan_page(None, None, None, 1, -100123, 2, object(), object(), 9,
                                 {'knownbot':42}, fetch=fetch, save=save)
        self.assertEqual(result, ('checkpoint', 2))
        args, kwargs = calls[0]
        self.assertEqual(args[5], [8, 7])
        self.assertEqual(args[6], [{'bot_id':42,'start':'abc','title':'A title','message_id':8,'posted_at':None}])
        self.assertEqual(kwargs['candidates'], ['newbot'])
        self.assertEqual(kwargs['pending_entries'], [{'alias':'newbot','start':'abc','title':'A title','message_id':7,'posted_at':None}])
        self.assertFalse(kwargs['exhausted'])

    async def test_invalid_source_never_fetches(self):
        async def fetch(*args, **kwargs): raise AssertionError('must not fetch')
        with self.assertRaises(ValueError):
            await scan_page(None, None, None, 1, 100, 2, object(), object(), 9,
                            {'knownbot':42}, fetch=fetch)

    async def test_messages_without_resource_links_are_skipped(self):
        async def fetch(*args, **kwargs): return [message(8,'knownbot'),advertisement(7)],2
        calls=[]
        async def save(*args,**kwargs): calls.append((args,kwargs)); return 'checkpoint'
        await scan_page(None,None,None,1,-100123,2,object(),object(),9,{'knownbot':42},fetch=fetch,save=save)
        self.assertEqual(calls[0][0][5],[8,7]) # cursor still advances over every scanned message
        self.assertEqual(len(calls[0][0][6]),1)

    async def test_unverified_resource_link_still_discovers_destination(self):
        async def fetch(*args,**kwargs): return [message(8,'newbot')],1
        calls=[]
        async def save(*args,**kwargs): calls.append(kwargs); return 'checkpoint'
        await scan_page(None,None,None,1,-100123,2,object(),object(),9,{'knownbot':42},fetch=fetch,save=save)
        self.assertEqual(calls[0]['candidates'],['newbot'])
        self.assertEqual(len(calls[0]['pending_entries']),1)

    async def test_invalid_page_never_saves(self):
        async def fetch(*args, **kwargs): return [message(None, 'knownbot')], 1
        async def save(*args, **kwargs): raise AssertionError('must not save')
        with self.assertRaises(ValueError):
            await scan_page(None, None, None, 1, -100, 2, object(), object(), 9,
                            {'knownbot':42}, fetch=fetch, save=save)

    async def test_other_sender_is_rejected(self):
        other = message(8, 'knownbot')
        other.from_user.id = 3
        async def fetch(*args, **kwargs): return [other], 1
        async def save(*args, **kwargs): raise AssertionError('must not save')
        with self.assertRaises(ValueError):
            await scan_page(None, None, None, 1, -100123, 2, object(), object(), 9,
                            {'knownbot':42}, fetch=fetch, save=save)


if __name__ == '__main__': unittest.main()
