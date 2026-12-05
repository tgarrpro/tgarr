import hashlib,json,unittest
import registry_snapshot_sync as sync

def reply(rows,prefix=''):
 ordered=sorted(rows,key=lambda x:(x['username'].lower(),x['username']))
 raw=json.dumps(ordered,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
 return {'complete':True,'split':False,'prefix':prefix,'channels':ordered,'digest':hashlib.sha256(raw).hexdigest()}

class SnapshotValidation(unittest.TestCase):
 def test_complete_bucket_removes_only_absent_same_audience(self):
  rows=[{'username':'Alpha','audience':'sfw'}]
  valid=sync.validate_bucket(reply(rows),'','sfw')
  local=[{'username':'alpha','audience':'sfw'},{'username':'Gone','audience':'sfw'},{'username':'Other','audience':'nsfw'}]
  self.assertEqual(sync.absent_names(local,valid,'','sfw'),['Gone'])
 def test_partial_or_tampered_never_authoritative(self):
  result=reply([{'username':'alpha','audience':'sfw'}]);result['channels'][0]['username']='beta'
  with self.assertRaises(ValueError):sync.validate_bucket(result,'','sfw')
  with self.assertRaises(ValueError):sync.validate_bucket({'complete':False,'split':True,'prefix':''},'','sfw')
 def test_empty_verified_bucket_removes_matching_prefix(self):
  rows=sync.validate_bucket(reply([],'a'),'a','sfw')
  local=[{'username':name,'audience':'sfw'} for name in ('alpha','beta','gamma')]
  self.assertEqual(sync.absent_names(local,rows,'a','sfw'),[r['username'] for r in local if sync.bucket_key(r['username']).startswith('a')])
 def test_duplicate_names_or_wrong_audience_rejected(self):
  with self.assertRaises(ValueError):sync.validate_bucket(reply([{'username':'Alpha','audience':'sfw'},{'username':'alpha','audience':'sfw'}]),'','sfw')
  with self.assertRaises(ValueError):sync.validate_bucket(reply([{'username':'alpha','audience':'nsfw'}]),'','sfw')
if __name__=='__main__':unittest.main()
