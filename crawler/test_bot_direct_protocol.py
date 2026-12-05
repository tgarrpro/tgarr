import asyncio
import unittest
from types import SimpleNamespace as NS
import bot_direct_protocol as protocol


def page(n,total,next_data=None,bot=7):
    text='剧集 第%d集'%n
    entity=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url='https://t.me/publicbot?start=ep%d'%n)
    buttons=[NS(text='%d/%d'%(n,total),callback_data=b'noop')]
    if next_data is not None: buttons.append(NS(text='下一页',type=NS(data=next_data)))
    return NS(id=42,chat=NS(id=bot),from_user=NS(id=bot),text=text,entities=[entity],
              reply_markup=NS(inline_keyboard=[buttons]))


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_eight_pages_preserve_all_eighty_four_episode_links(self):
        messages=[]
        for page_no in range(1,9):
            first=(page_no-1)*11+1; last=min(page_no*11,84)
            texts=[f'三国演义 第{n}集' for n in range(first,last+1)]
            text='\n'.join(texts);entities=[];offset=0
            for n,label in zip(range(first,last+1),texts):
                entities.append(NS(type=NS(name='TEXT_LINK'),offset=offset,length=len(label),
                                   url=f'https://t.me/publicbot?start=episode{n}'))
                offset+=len(label)+1
            buttons=([NS(text=f'{page_no}/8',callback_data=b'count'),NS(text='next',callback_data=b'next')]
                     if page_no<8 else [NS(text='previous',callback_data=b'prev')])
            messages.append(NS(id=42,chat=NS(id=7),from_user=NS(id=7),text=text,entities=entities,
                               reply_markup=NS(inline_keyboard=[buttons])))
        state={'page':0};saved=[]
        async def save(p): saved.extend(x['start'] for x in p['links'])
        async def press(*args): state['page']+=1
        async def read(*args): return messages[state['page']]
        result=await protocol.walk_pages(messages[0],7,{'publicbot':7},save,press,read,
                                         end_detector=protocol.sotv_end_after_first_page)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(saved),84);self.assertEqual(len(set(saved)),84)

    async def test_eight_pages_allow_edit_then_numbered_new_message_and_previous_only_end(self):
        messages=[page(n,8,b'next' if n<8 else None) for n in range(1,9)]
        for message in messages[4:]: message.id=43
        messages[-1].reply_markup.inline_keyboard[0]=[NS(text='previous',callback_data=b'prev')]
        current=0; saved=[]; presses=[]
        async def save(p): saved.append((p['message_id'],p['links'][0]['start']))
        async def press(mid,data):
            nonlocal current
            presses.append(mid); current+=1
        async def read(mid): return messages[current]
        result=await protocol.walk_pages(messages[0],7,{'publicbot':7},save,press,read,
                                         end_detector=protocol.sotv_end_after_first_page)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(saved),8);self.assertEqual(len(set(x[1] for x in saved)),8)
        self.assertEqual(len(presses),7)

    async def test_changed_other_message_is_not_a_page_transition(self):
        first=page(1,2,b'next'); unrelated=page(2,2); unrelated.id=43; saved=[]
        unrelated.reply_markup.inline_keyboard[0]=[]
        async def save(p): saved.append(p)
        async def press(*args): pass
        async def read(*args): return unrelated
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read)
        self.assertEqual((result['status'],result['reason']),('partial','different-message'))
        self.assertEqual(len(saved),1)

    async def test_numbered_new_message_can_be_a_consecutive_page(self):
        first=page(1,2,b'next'); second=page(2,2); second.id=43; saved=[]
        async def save(p): saved.append(p['message_id'])
        async def press(*args): pass
        async def read(*args): return second
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(saved,[42,43])

    async def test_full_pagination_persists_before_pressing_and_confirms_end(self):
        messages=[page(1,3,b'next1'),page(2,3,b'next2'),page(3,3)]
        events=[]; current=0
        async def save(p): events.append(('save',p['links'][0]['start']))
        async def press(mid,data):
            nonlocal current
            events.append(('press',data)); current+=1
        async def read(mid): return messages[current]
        result=await protocol.walk_pages(messages[0],7,{'publicbot':7},save,press,read)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(events,[('save','ep1'),('press',b'next1'),('save','ep2'),('press',b'next2'),('save','ep3')])

    async def test_timeout_does_not_repeat_callback_and_no_transition_is_partial(self):
        first=page(1,2,b'next'); presses=[]; saves=[]
        async def save(p): saves.append(p)
        async def press(mid,data): presses.append(data); raise asyncio.TimeoutError()
        async def read(mid): return first
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read)
        self.assertEqual((result['status'],result['reason']),('partial','no-transition'))
        self.assertEqual(presses,[b'next'])
        self.assertEqual(len(saves),1)

    async def test_timeout_with_confirmed_changed_page_can_continue(self):
        first=page(1,2,b'next'); second=page(2,2); presses=[]
        async def save(p): pass
        async def press(mid,data): presses.append(data); raise asyncio.TimeoutError()
        async def read(mid): return second
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(presses,[b'next'])

    async def test_unknown_end_and_page_cap_do_not_claim_complete(self):
        first=page(1,2,b'next')
        presses=[]
        async def save(p): pass
        async def press(mid,data): presses.append(data)
        async def read(mid): return page(2,2)
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read,max_pages=1)
        self.assertEqual((result['status'],result['reason']),('partial','page-cap'))
        self.assertEqual(presses,[])
        unknown=page(1,2); unknown.reply_markup.inline_keyboard[0]=[]
        result=await protocol.walk_pages(unknown,7,{'publicbot':7},save,press,read)
        self.assertEqual((result['status'],result['reason']),('partial','unknown-end'))

    async def test_sotv_previous_only_is_final_only_after_contiguous_first_page(self):
        first=page(1,2,b'next'); last=page(2,2)
        last.reply_markup.inline_keyboard[0]=[NS(text='◀ 上一页',callback_data=b'previous')]
        async def save(p): pass
        async def press(mid,data): pass
        async def read(mid): return last
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read,
                                         end_detector=protocol.sotv_end_after_first_page)
        self.assertEqual(result['status'],'complete')
        result=await protocol.walk_pages(last,7,{'publicbot':7},save,press,read,
                                         end_detector=protocol.sotv_end_after_first_page)
        self.assertEqual(result['status'],'partial')

    async def test_unknown_callback_never_confirms_last_page(self):
        last=page(2,2)
        last.reply_markup.inline_keyboard[0].append(NS(text='更多',callback_data=b'unknown'))
        info=protocol.page_info(last,7,{'publicbot':7})
        self.assertTrue(info['unknown_callbacks'])
        self.assertFalse(info['complete'])
        self.assertFalse(protocol.sotv_end_after_first_page(info,2))

    async def test_resume_keeps_last_page_durable_without_skipping_or_duplicate_save(self):
        first=page(1,2,b'next'); last=page(2,2); saved=[]; pressed=[]
        async def save(p): saved.append(p['digest'])
        async def press(mid,data): pressed.append(data)
        async def read(mid): return last
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read,max_pages=1)
        self.assertEqual(result['reason'],'page-cap')
        self.assertEqual(pressed,[])
        checkpoint=saved[0]
        result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read,max_pages=1,
            seen={checkpoint},resume_digest=checkpoint,resume_message_id=42,pages_before=1)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(saved),2)
        self.assertEqual(pressed,[b'next'])
        result=await protocol.walk_pages(last,7,{'publicbot':7},save,press,read,max_pages=1,
            seen={checkpoint},resume_digest=checkpoint,resume_message_id=42,pages_before=1)
        self.assertEqual(result['reason'],'resume-changed')

    async def test_numbered_search_rejects_skipped_or_inconsistent_pages(self):
        first=page(1,4,b'next'); saved=[]
        async def save(p): saved.append(p['digest'])
        async def press(*args): pass
        for changed in (page(3,4),page(2,5)):
            async def read(_): return changed
            result=await protocol.walk_pages(first,7,{'publicbot':7},save,press,read)
            self.assertEqual((result['status'],result['reason']),('partial','noncontiguous'))
        self.assertEqual(len(saved),2)

    def test_conflicting_page_indicators_are_not_a_checkpoint(self):
        item=page(2,2)
        item.reply_markup.inline_keyboard[0].append(NS(text='1/3',callback_data=b'noop2'))
        info=protocol.page_info(item,7,{'publicbot':7})
        self.assertIsNone(info['page_number']);self.assertIsNone(info['page_total']);self.assertFalse(info['complete'])

    async def test_unapproved_or_changed_bot_never_gets_saved(self):
        called=[]
        async def save(p): called.append(True)
        async def fail(*args): self.fail('unexpected callback')
        with self.assertRaises(ValueError):
            await protocol.walk_pages(page(1,1,bot=8),7,{'publicbot':7},save,fail,fail)
        with self.assertRaises(ValueError):
            await protocol.walk_pages(page(1,1),7,{'otherbot':7},save,fail,fail)
        self.assertEqual(called,[])

if __name__=='__main__': unittest.main()
