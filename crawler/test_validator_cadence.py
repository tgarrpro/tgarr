import unittest
import validator_cadence as cadence
class Tests(unittest.TestCase):
 def test_stable_spread_and_bounds(self):
  values=[cadence.initial_delay('instance-'+str(i),21600) for i in range(100)]
  self.assertTrue(all(180<=v<21780 for v in values));self.assertEqual(values[0],cadence.initial_delay('instance-0',21600))
  self.assertGreater(len(set(v//3600 for v in values)),4)
 def test_invalid_inputs_rejected(self):
  for ident,interval in [('',21600),('x',3599),(None,3600)]:
   with self.assertRaises(ValueError):cadence.initial_delay(ident,interval)
if __name__=='__main__':unittest.main()
