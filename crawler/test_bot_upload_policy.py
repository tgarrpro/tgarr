import unittest
import bot_upload_policy as p
class Tests(unittest.TestCase):
 def test_unverified_resource_paths_are_denied(self):
  for path in p.UNVERIFIED_RESOURCE_PATHS:
   with self.subTest(path=path),self.assertRaises(PermissionError):p.assert_allowed(path)
 def test_verified_contribution_and_bot_names_are_allowed(self):
  p.assert_allowed('/api/v1/contribute_resources')
  p.assert_allowed('/api/v1/bots/candidates')
  p.assert_allowed('/api/v1/bots/resources/health-observations')
if __name__=='__main__':unittest.main()
