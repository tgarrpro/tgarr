import unittest
from pathlib import Path
import bot_link_title as t


class Tests(unittest.TestCase):
 def test_episodes_as_bots_name_them(self):
  cases={'三体 13':('三体',1,13),'三体 电视剧17':('三体',1,17),'三国演义 7 电视剧':('三国演义',1,7),
         '三国演义 46 动漫':('三国演义',1,46),'新人歌手曹政奭 第6集':('新人歌手曹政奭',1,6),
         '一路向暖第1季 8':('一路向暖',1,8),'海豹突击队 第二季 第1集':('海豹突击队',2,1),
         '功夫熊猫：命运之爪 第一季 1':('功夫熊猫：命运之爪',1,1),'某剧 第十二季 3':('某剧',12,3),
         'Some Show S02E05':('Some Show',2,5),'Example.Show.S01E02.1080p':('Example.Show',1,2)}
  for title,(series,season,episode) in cases.items():
   self.assertEqual(t.parse(title),{'series':series,'season':season,'episode':episode},title)

 def test_a_mark_of_the_spoken_version_is_not_part_of_the_name(self):
  cases={'大时代(粤语) 9':('大时代',1,9,'YUE'),'大时代（国语） 12':('大时代',1,12,'CMN'),'某剧【粤语版】 第3集':('某剧',1,3,'YUE'),
         '某剧(普通话) 第二季 4':('某剧',2,4,'CMN'),'某剧 第二季(粵語) 4':('某剧',2,4,'YUE'),'大时代 9':('大时代',1,9,None),
         '某剧(2019) 3':('某剧(2019)',1,3,None),'某剧(粤语入门) 3':('某剧(粤语入门)',1,3,None)}
  for title,(series,season,episode,spoken) in cases.items():
   self.assertEqual(t.parse(title),{'series':series,'season':season,'episode':episode},title)
   self.assertEqual(t.language(title),spoken,title)
  for title in ('(粤语) 9','东北往事之大时代 第1-4集','打更人怪谈(粤语)',None): self.assertIsNone(t.language(title),title)

 def test_what_is_not_one_episode(self):
  for title in ('东北往事之大时代 第1-4集','打更人怪谈','流浪地球 2019','《茜茜皇后 4 上》 其他剧 其它','7 12','三体 0',None,'x'*400):
   self.assertIsNone(t.parse(title),title)

 def test_films(self):
  self.assertEqual(t.film('打更人怪谈'),'打更人怪谈')
  self.assertEqual(t.film('流浪地球 2019'),'流浪地球')
  self.assertEqual(t.film('《祖宗十九代》 喜剧 奇幻'),'祖宗十九代')
  self.assertEqual(t.film('乐高大电影'),'乐高大电影')
  for title in ('三体 13','《潇洒先生》 国产剧','《某某》 电视剧','东北往事之大时代 第1-4集','某剧 第二季',None):
   self.assertIsNone(t.film(title),title)

 def test_names_are_compared_without_spaces_and_marks(self):
  self.assertEqual(t.key('功夫熊猫：命运之爪'),t.key('功夫熊猫 命运之爪'))
  self.assertEqual(t.without_year('The Wandering Earth (2019)'),'The Wandering Earth')

 def test_the_crawler_has_the_same_file(self):
  here=Path(__file__).resolve().parent
  other=here.parent/'crawler'/'bot_link_title.py'
  if other.exists(): self.assertEqual(other.read_bytes(),(here/'bot_link_title.py').read_bytes())


class Edition(unittest.TestCase):
    def test_two_spoken_versions_of_one_series_are_two_sets(self):
        self.assertEqual(t.edition('大时代(粤语) 9'),('大时代',1,'YUE'))
        self.assertEqual(t.edition('大时代 93'),('大时代',1,None))
        self.assertNotEqual(t.edition('大时代(粤语) 9'),t.edition('大时代 9'))
        self.assertEqual(t.edition('大时代(粤语) 9'),t.edition('大时代（粵語） 40'))
        self.assertIsNone(t.edition('大时代'))


if __name__=='__main__': unittest.main()
