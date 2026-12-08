import unittest
from types import SimpleNamespace as N
import bot_probe


class Probe(unittest.TestCase):
    def test_a_menu_is_described(self):
        menu=N(id=5,text='欢迎使用 发片机\n发送片名搜索',caption=None,video=None,document=None,
               reply_markup=N(inline_keyboard=[[N(text='搜索',url=None,callback_data=b'x')],[N(text='频道',url='https://t.me/somechannel',callback_data=None)]]))
        got=bot_probe.describe([menu])
        self.assertEqual(got['messages'],1); self.assertIn('发片机',got['text'])
        self.assertEqual(got['buttons'],[{'text':'搜索','action':True},{'text':'频道','url':'https://t.me/somechannel'}])
        self.assertEqual(got['kind'],'buttons_only')

    def test_no_answer_and_reply_keyboard(self):
        self.assertEqual(bot_probe.describe([])['kind'],'no_answer')
        keys=N(id=6,text='请选择',caption=None,video=None,document=None,reply_markup=N(inline_keyboard=None,keyboard=[['电影','剧集']]))
        self.assertEqual([b['text'] for b in bot_probe.describe([keys])['buttons']],['电影','剧集'])


if __name__=='__main__': unittest.main()
