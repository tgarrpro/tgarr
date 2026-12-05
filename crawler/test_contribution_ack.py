import unittest
import gzip
from contribution_ack import partition, read_response, MAX_BODY


class Ack(unittest.TestCase):
    def test_partial_bitmap(self):
        rows = [{'id': 10}, {'id': 11}, {'id': 12}]
        self.assertEqual(partition({'status':'ok','accepted':2,'rejected':1,
                                    'accepted_bitmap_v1':'BQ=='}, rows), ([10, 12], [11]))

    def test_old_server_partial_is_ambiguous(self):
        self.assertEqual(partition({'status':'ok','accepted':1,'rejected':1},
                                   [{'id':1},{'id':2}]), ([], []))

    def test_malformed_response_never_acknowledges(self):
        rows = [{'id': 1}]
        for response in [
            {'status':'ok','accepted':1,'rejected':0,'accepted_bitmap_v1':'Ag=='},
            {'status':'ok','accepted':1,'rejected':0,'accepted_bitmap_v1':'AA=='},
            {'status':'ok','accepted':1,'rejected':0,'accepted_bitmap_v1':'***'},
            {'status':'ok','accepted':0,'rejected':0,'accepted_bitmap_v1':'AA=='},
        ]:
            with self.assertRaises(ValueError): partition(response, rows)

    def test_response_size_and_gzip_are_bounded(self):
        class Response:
            headers = {'content-encoding':'gzip'}
            def __init__(self, body): self.body = body
            def read(self, n): return self.body[:n]
        self.assertEqual(read_response(Response(gzip.compress(b'{}'))), b'{}')
        with self.assertRaises(ValueError):
            read_response(Response(gzip.compress(b'x' * (MAX_BODY + 1))))
        with self.assertRaises(ValueError):
            read_response(Response(gzip.compress(b'{}') + b'extra'))


if __name__ == '__main__': unittest.main()
