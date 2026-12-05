import unittest
from bot_links import candidate_names, candidate_names_from_message, extract, extract_message, parse_url, message_digest
from types import SimpleNamespace


class Links(unittest.TestCase):
    def test_utf16_title(self):
        self.assertEqual(extract('🎬第1集', [{'type': 'text_link', 'offset': 2, 'length': 3,
            'url': 'https://t.me/cctv365bot?start=abc_1'}], {'cctv365bot': 42})[0]['title'], '第1集')

    def test_reject_other_sources(self):
        for url in ('https://t.me.evil/cctv365bot?start=a', 'https://t.me/other_bot?start=a',
                    'https://t.me/cctv365bot?start=a&start=b', 'https://t.me/cctv365bot?start=a%2Fb',
                    'https://u@t.me/cctv365bot?start=a', 'http://t.me/cctv365bot?start=a'):
            self.assertIsNone(parse_url(url, {'cctv365bot'}), url)

    def test_no_broken_surrogate(self):
        self.assertEqual(extract('😀', [{'type': 'text_link', 'offset': 0, 'length': 1,
            'url': 'https://t.me/cctv365bot?start=a'}], {'cctv365bot': 42}), [])

    def test_aliases_have_same_identity(self):
        entities = [{'type': 'text_link', 'offset': 0, 'length': 1,
                     'url': 'https://t.me/' + bot + '?start=abc'} for bot in ('sotv', 'cctv365bot')]
        links = extract('片', entities, {'sotv': 42, 'cctv365bot': 42})
        self.assertEqual({(x['bot_id'], x['start']) for x in links}, {(42, 'abc')})

    def test_kurigram_caption_entity(self):
        ent = SimpleNamespace(type=SimpleNamespace(name='TEXT_LINK'), offset=2, length=3,
                              url='https://t.me/cctv365bot?start=abc')
        msg = SimpleNamespace(text=None, caption='🎬第1集', caption_entities=[ent])
        self.assertEqual(extract_message(msg, {'cctv365bot': 42})[0]['title'], '第1集')
        self.assertEqual(candidate_names_from_message(msg), ['cctv365bot'])

    def test_ignore_messages_without_text(self):
        self.assertEqual(extract_message(SimpleNamespace(text=None, caption=None), {}), [])

    def test_discovery_is_unverified_deduplicated_names_only(self):
        entities = [{'type':'text_link','offset':0,'length':1,'url':'https://t.me/sotv?start=abc'},
                    {'type':'text_link','offset':0,'length':1,'url':'https://t.me/sotv?start=other'},
                    {'type':'text_link','offset':0,'length':1,'url':'https://evil.invalid/ads?start=x'}]
        self.assertEqual(candidate_names('片', entities), ['sotv'])
        self.assertEqual(extract('片', entities, {}), [])

    def test_visible_url_entity_discovers_name_only(self):
        url='https://t.me/examplebot?start=abc'
        msg=SimpleNamespace(text=url,entities=[SimpleNamespace(type=SimpleNamespace(name='URL'),
                            offset=0,length=len(url),url=None)])
        self.assertEqual(candidate_names_from_message(msg), ['examplebot'])
        self.assertEqual(extract_message(msg, {'examplebot':42}), [])
        plain='t.me/examplebot?start=abc'
        self.assertEqual(candidate_names(plain,[{'type':'url','offset':0,'length':len(plain)}]),['examplebot'])

    def test_message_digest_is_stable_and_changes_with_links(self):
        first=SimpleNamespace(type='text_link',offset=0,length=1,url='https://t.me/examplebot?start=a')
        second=SimpleNamespace(type='text_link',offset=1,length=1,url='https://t.me/examplebot?start=b')
        msg=SimpleNamespace(text='AB',entities=[first,second])
        digest=message_digest(msg)
        self.assertEqual(digest,message_digest(SimpleNamespace(text='AB',entities=[second,first])))
        second.url='https://t.me/examplebot?start=c'
        self.assertNotEqual(digest,message_digest(msg))


if __name__ == '__main__':
    unittest.main()
