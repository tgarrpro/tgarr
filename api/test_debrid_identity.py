import base64,hashlib,unittest
import debrid_identity as identity

class IdentityTests(unittest.TestCase):
    def test_magnet_hex_base32_and_conflicting_hashes(self):
        raw=bytes(range(20)); hx=raw.hex(); b32=base64.b32encode(raw).decode()
        self.assertEqual(identity.magnet_hash('magnet:?xt=urn:btih:'+hx.upper()),hx)
        self.assertEqual(identity.magnet_hash('magnet:?dn=show&xt=urn%3Abtih%3A'+b32),hx)
        self.assertEqual(identity.magnet_hash('magnet:?xt=urn:btih:'+hx+'&xt=urn:btih:'+b32),hx)
        for bad in ('magnet:?dn=missing','magnet:?xt=urn:btih:bad',
                    'magnet:?xt=urn:btih:'+hx+'&xt=urn:btih:'+'f'*40,
                    'https://example.org/file','magnet:?xt=urn:btih:'+hx+'#fragment'):
            with self.subTest(bad=bad),self.assertRaises(ValueError): identity.magnet_hash(bad)

    def test_torrent_hashes_original_info_bytes(self):
        info=b'd4:name4:test12:piece lengthi16384e6:pieces20:'+b'x'*20+b'e'
        torrent=b'd8:announce14:https://a.test4:info'+info+b'e'
        self.assertEqual(identity.torrent_hash(torrent),hashlib.sha1(info).hexdigest())

    def test_rejects_invalid_or_ambiguous_bencoding(self):
        cases=[b'',b'd4:infodee',b'd4:infode4:infodee',b'd4:infoi01ee',
               b'd4:info4:abcde',b'd4:infod4:name1:x12:piece lengthi1e6:pieces1:xe e',
               b'd4:infod4:name1:x12:piece lengthi1e6:pieces0:eejunk',
               b'x'*(identity.MAX_TORRENT_BYTES+1)]
        for data in cases:
            with self.subTest(data=data[:30]),self.assertRaises(ValueError): identity.torrent_hash(data)

if __name__=='__main__': unittest.main()
