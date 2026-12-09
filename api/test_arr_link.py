"""tgarr's line to Sonarr and Radarr, against a small stand-in for their API."""
import json
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

import arr_link


class _Arr(BaseHTTPRequestHandler):
    queue = []
    deleted = []

    def log_message(self, *a): pass

    def _send(self, code, body=None):
        raw = json.dumps(body).encode() if body is not None else b''
        self.send_response(code); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def do_GET(self):
        if self.headers.get('X-Api-Key') != 'k' * 32: return self._send(401, {'error': 'Unauthorized'})
        if self.path.startswith('/api/v3/system/status'): return self._send(200, {'appName': 'Sonarr', 'version': '3.0.10.1567'})
        if self.path.startswith('/api/v3/queue'):
            return self._send(200, {'page': 1, 'pageSize': 500, 'totalRecords': len(self.queue), 'records': self.queue})
        self._send(404, {})

    def do_DELETE(self):
        ident = int(self.path.split('?')[0].rsplit('/', 1)[1])
        if ident in type(self).deleted: return self._send(404, {})
        type(self).deleted.append(ident); type(self).last_query = self.path.split('?', 1)[1]
        self._send(200)


class Link(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(('127.0.0.1', 0), _Arr)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls): cls.server.shutdown()

    def test_an_address_and_key_are_taken_only_in_their_own_shape(self):
        self.assertEqual(arr_link.clean_url(' http://sonarr:8989/ '), 'http://sonarr:8989')
        self.assertEqual(arr_link.clean_url('https://host/sonarr'), 'https://host/sonarr')
        for bad in ('sonarr:8989', 'ftp://x', 'http://', 'http://a b', 'http://u:p@h', 'http://h/?x=1', None, 'http://' + 'a' * 300):
            self.assertEqual(arr_link.clean_url(bad), '')
        self.assertEqual(arr_link.clean_key(' ' + 'a1' * 16 + ' '), 'a1' * 16)
        for bad in ('short', 'has space ' * 3, 'x' * 200, None, 'abc…1234abc…1234abc'):
            self.assertEqual(arr_link.clean_key(bad), '')

    def test_saved_values_come_first_and_the_environment_stands_in(self):
        env = {'SONARR_API_KEY': 'e' * 32, 'SONARR_URL': 'http://old:8989', 'RADARR_URL': 'http://r:7878'}
        got = arr_link.settings({'arr_sonarr_key': 's' * 32}, env)
        self.assertEqual(got['sonarr'], {'url': 'http://old:8989', 'key': 's' * 32})
        self.assertEqual(got['radarr'], {'url': 'http://r:7878', 'key': ''})
        got = arr_link.settings({}, {})
        self.assertEqual(got['sonarr'], {'url': arr_link.DEFAULT_URL['sonarr'], 'key': ''})

    def test_a_saved_address_and_key_are_tested_against_the_app(self):
        self.assertEqual(arr_link.status(self.url, 'k' * 32), ('Sonarr', '3.0.10.1567'))
        with self.assertRaises(urllib.error.HTTPError) as refused: arr_link.status(self.url, 'w' * 32)
        self.assertEqual(arr_link.why(refused.exception), 'the API key was refused')
        with self.assertRaises(OSError) as away: arr_link.status('http://127.0.0.1:9', 'k' * 32, timeout=3)
        self.assertEqual(arr_link.why(away.exception), 'it could not be reached at this address')

    def test_how_many_episodes_a_series_has_without_its_specials(self):
        series = [{'tvdbId': 171671, 'title': 'The Greed Of Man', 'seasons': [
                      {'seasonNumber': 0, 'statistics': {'totalEpisodeCount': 3}},
                      {'seasonNumber': 1, 'statistics': {'totalEpisodeCount': 40}}]},
                  {'tvdbId': 5, 'title': 'Two Seasons', 'seasons': [{'seasonNumber': 1, 'statistics': {'totalEpisodeCount': 10}},
                                                                    {'seasonNumber': 2, 'statistics': {'totalEpisodeCount': 12}}]},
                  {'tvdbId': 6, 'title': 'No Numbers', 'seasons': [{'seasonNumber': 1}]},
                  {'tvdbId': 0, 'title': 'No Id', 'seasons': []}, 'junk']
        self.assertEqual(arr_link.episode_totals(series), [(171671, 'greed of man', 40), (5, 'two seasons', 22)])
        self.assertEqual(arr_link.episode_totals(None), [])

    def test_a_set_that_runs_past_the_last_episode_is_cut_differently(self):
        self.assertTrue(arr_link.outnumbered(40, 100))
        self.assertFalse(arr_link.outnumbered(40, 40))
        self.assertFalse(arr_link.outnumbered(None, 100))
        self.assertFalse(arr_link.outnumbered(40, None))

    def test_a_failed_download_is_taken_out_of_the_queue_as_failed(self):
        _Arr.queue = [{'id': 7, 'downloadId': 'ABCDEF'}, {'id': 8, 'downloadId': 'abcdef'}, {'id': 9, 'downloadId': 'SABnzbd_nzo_x'}]
        _Arr.deleted = []
        self.assertEqual(arr_link.fail(self.url, 'k' * 32, 'abcdef'), 2)
        self.assertEqual(_Arr.deleted, [7, 8])
        self.assertIn('blocklist=true', _Arr.last_query); self.assertIn('blacklist=true', _Arr.last_query)
        self.assertIn('removeFromClient=true', _Arr.last_query)
        _Arr.queue = [{'id': 7, 'downloadId': 'ABCDEF'}]                 # already gone: no error
        self.assertEqual(arr_link.fail(self.url, 'k' * 32, 'abcdef'), 1)
        self.assertEqual(arr_link.fail(self.url, 'k' * 32, 'nothere'), 0)


if __name__ == '__main__':
    unittest.main()
