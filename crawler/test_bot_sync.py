import unittest
import gzip
import json
from unittest.mock import patch
from bot_sync import fetch_page, validate_page


class BotSync(unittest.TestCase):
    def test_live_and_tombstone(self):
        page = {'status':'ok', 'items':[{'id':42,'version':3,'state':'live','username':'sotv','title':'Example'},
                 {'id':43,'version':5,'state':'dead'}], 'next':5}
        entries, cursor = validate_page(2, page)
        self.assertEqual(cursor, 5)
        self.assertEqual(entries[1], (43, 5, 'dead', '', '', [], [], -1, 'sfw'))

    def test_public_sources_validate_and_deduplicate(self):
        source = {'chat_id':-100123, 'chat_username':'public_group',
                  'sender_id':123, 'sender_username':'public_sender'}
        item = {'id':42,'version':3,'state':'live','username':'sotv',
                'title':'Example','sources':[source]}
        page = {'status':'ok','items':[item],'next':3}
        self.assertEqual(validate_page(2, page)[0][0][-4], [(-100123,'public_group',123,'public_sender',0)])
        item['sources'] = [source, source]
        with self.assertRaises(ValueError): validate_page(2, page)
        item['sources'] = [dict(source, chat_id=1)]
        with self.assertRaises(ValueError): validate_page(2, page)

    def test_aliases_are_verified_and_bounded(self):
        item = {'id':42,'version':3,'state':'live','username':'sotv','title':'Example',
                'aliases':['sotv','cctv365bot']}
        page = {'status':'ok','items':[item],'next':3}
        self.assertEqual(validate_page(2,page)[0][0][-3], ['sotv','cctv365bot'])
        item['aliases'] = ['cctv365bot']
        with self.assertRaises(ValueError): validate_page(2,page)
        item['aliases'] = ['sotv','sotv']
        with self.assertRaises(ValueError): validate_page(2,page)

    def test_reject_invalid_or_stale_pages(self):
        invalid = [
            {'status':'ok','items':[{'id':42,'version':2,'state':'dead'}],'next':2},
            {'status':'ok','items':[{'id':42,'version':3,'state':'live','username':'bad/name','title':'x'}],'next':3},
            {'status':'ok','items':[{'id':42,'version':3,'state':'dead'}],'next':4},
            {'status':'ok','items':[{'id':42,'version':3,'state':'dead'},{'id':42,'version':4,'state':'dead'}],'next':4},
        ]
        for page in invalid:
            with self.assertRaises(ValueError): validate_page(2, page)

    def test_bounded_gzip_fetch(self):
        page = {'status':'ok','items':[],'next':0}
        class Response:
            headers = {'content-encoding':'gzip'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, n): return gzip.compress(json.dumps(page).encode())
        with patch('urllib.request.urlopen', return_value=Response()):
            self.assertEqual(fetch_page('https://example.invalid', 0), page)

    def test_reject_gzip_with_trailing_stream(self):
        class Response:
            headers = {'content-encoding':'gzip'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, n): return gzip.compress(b'{}') + b'extra'
        with patch('urllib.request.urlopen', return_value=Response()):
            with self.assertRaises(ValueError): fetch_page('https://example.invalid', 0)


if __name__ == '__main__': unittest.main()
