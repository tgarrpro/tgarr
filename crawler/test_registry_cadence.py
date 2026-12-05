import unittest
import registry_cadence as p
class Tests(unittest.TestCase):
 def test_existing_install_spreads_across_full_interval(self):
  delays=[p.initial_delay('instance-'+str(i),43200,None,True,100000) for i in range(1000)]
  self.assertGreater(max(delays),36000);self.assertLess(min(delays),3600)
  self.assertLess(sum(x<3600 for x in delays),130)
 def test_restart_waits_for_due_time_and_fresh_install_is_prompt(self):
  d=p.initial_delay('one',43200,100000,True,100100)
  self.assertGreaterEqual(d,43100);self.assertLess(d,46700)
  self.assertLessEqual(p.initial_delay('one',43200,None,False,100000),600)
  self.assertLessEqual(p.initial_delay('one',43200,'NaN',False,100000),600)
 def test_invalid_values_rejected(self):
  for args in [('',43200,None,True,1000),('a',0,None,True,1000),('a',60,None,True,float('nan'))]:
   with self.assertRaises(ValueError):p.initial_delay(*args)
if __name__=='__main__':unittest.main()
