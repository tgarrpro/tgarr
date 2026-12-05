import unittest
import bot_batch_protocol as p
class Tests(unittest.TestCase):
 def test_order_independent_and_sensitive_to_source_or_title(self):
  rows=[(7,'abc',-100,8,9,'One'),(7,'xyz',-100,8,9,'Two')]
  first=p.canonical(rows)[2]
  self.assertEqual(first,p.canonical(list(reversed(rows)))[2])
  self.assertNotEqual(first,p.canonical([rows[0],(7,'xyz',-100,8,9,'Different')])[2])
  self.assertNotEqual(first,p.canonical([(7,'abc',-100,8,10,'One'),(7,'xyz',-100,8,10,'Two')])[2])
 def test_rejects_private_or_ambiguous_entries(self):
  for entries in ([(7,'a',1,8,9,'One')],[(7,'a',-100,8,9,'One'),(7,'a',-100,8,9,'Two')],
                  [(7,'a',-100,8,9,'One'),(7,'b',-101,8,9,'Two')]):
   with self.assertRaises(ValueError):p.canonical(entries)
 def test_unicode_matches_reference_digest(self):
  self.assertEqual(p.canonical([(7,'abc',-100,8,9,'\u4e09\u56fd\u6f14\u4e49')])[2],
    '27249f18aaace3800238bdc649d2eeeb57a185753674e8486d3dee661f317bed')
if __name__=='__main__':unittest.main()
