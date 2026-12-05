"""Fail-closed pagination primitives for explicitly authorized resource bots.

No network or storage is performed here. The caller serializes a bot session,
validates its identity and account, and persists each page before advancing.
"""
import asyncio
import hashlib
import re
import bot_links

MAX_PAGES=20
_NEXT=re.compile(r'^(?:[>›»▶➡️\s]*)(?:下一页|下一頁|下页|下頁|next(?:\s+page)?|[>›»▶➡️]+)(?:[>›»▶➡️\s]*)$',re.I)
_PREV=re.compile(r'^(?:[<‹«◀⬅️\s]*)(?:上一页|上一頁|上页|上頁|prev(?:ious)?(?:\s+page)?|[<‹«◀⬅️]+)(?:[<‹«◀⬅️\s]*)$',re.I)
_FRACTION=re.compile(r'(?<!\d)(\d{1,4})\s*/\s*(\d{1,4})(?!\d)')


def _buttons(message):
    markup=getattr(message,'reply_markup',None)
    return [button for row in (getattr(markup,'inline_keyboard',None) or []) for button in row]


def _callback_data(button):
    value=getattr(button,'callback_data',None)
    if value is None: value=getattr(getattr(button,'type',None),'data',None)
    if isinstance(value,str): value=value.encode('utf-8')
    return value if isinstance(value,bytes) and 0<len(value)<=256 else None


def page_info(message,bot_id,allowed):
    if type(bot_id) is not int or not 0<bot_id<2**63: raise ValueError('invalid bot')
    mid=getattr(message,'id',None)
    if (type(mid) is not int or not 0<mid<2**31
            or getattr(getattr(message,'chat',None),'id',None)!=bot_id
            or getattr(getattr(message,'from_user',None),'id',None)!=bot_id):
        raise ValueError('message does not belong to verified bot')
    links=bot_links.extract_message(message,allowed)
    links=[x for x in links if x['bot_id']==bot_id]
    if not links: raise ValueError('no verified bot links')
    buttons=_buttons(message)
    next_items=[]; previous=False; button_text=[]; unknown_callbacks=False
    for button in buttons:
        text=str(getattr(button,'text','') or '').strip()
        button_text.append(text)
        data=_callback_data(button)
        if _NEXT.fullmatch(text):
            if data is None: raise ValueError('next button without callback')
            next_items.append(data)
        if _PREV.fullmatch(text) and data is not None: previous=True
        if data is not None and not (_NEXT.fullmatch(text) or _PREV.fullmatch(text) or _FRACTION.fullmatch(text)):
            unknown_callbacks=True
    if len(set(next_items))>1: raise ValueError('ambiguous next button')
    fractions=[(int(a),int(b)) for a,b in _FRACTION.findall(' '.join(button_text)) if 0<int(a)<=int(b)<=1000]
    fraction=fractions[0] if fractions and all(x==fractions[0] for x in fractions) else None
    explicit_end=bool(not next_items and not unknown_callbacks and fraction and fraction[0]==fraction[1])
    digest=hashlib.sha256('\n'.join(sorted({x['start']+'\0'+x['title'] for x in links})).encode()).hexdigest()
    return {'message_id':mid,'links':links,'next':next_items[0] if next_items else None,
            'has_previous':previous,'unknown_callbacks':unknown_callbacks,'complete':explicit_end,'digest':digest,
            'page_number':fraction[0] if fraction else None,'page_total':fraction[1] if fraction else None}


async def walk_pages(first,bot_id,allowed,save_page,press_next,read_page,seen=None,max_pages=MAX_PAGES,
                     end_detector=None,resume_digest=None,resume_message_id=None,pages_before=0):
    """Persist pages before clicking. A timeout never repeats a callback.

    ``read_page`` may return a changed message after a callback timeout. Only a
    provable page transition can continue; uncertain state returns partial.
    """
    if type(max_pages) is not int or not 1<=max_pages<=MAX_PAGES: raise ValueError('invalid page cap')
    if type(pages_before) is not int or not 0<=pages_before<=10000: raise ValueError('invalid prior page count')
    fingerprints=set(seen or ()); message=first; accepted=0
    if resume_digest is not None and (resume_digest not in fingerprints or pages_before<1 or type(resume_message_id) is not int):
        raise ValueError('invalid resume checkpoint')
    for index in range(max_pages+1):
        page=page_info(message,bot_id,allowed)
        resuming=index==0 and resume_digest is not None
        if resuming and (page['digest']!=resume_digest or page['message_id']!=resume_message_id):
            return {'status':'partial','pages':accepted,'reason':'resume-changed'}
        if not resuming:
            if page['digest'] in fingerprints: return {'status':'partial','pages':accepted,'reason':'repeated'}
            await save_page(page)
            fingerprints.add(page['digest']); accepted+=1
        if page['complete'] or (end_detector and end_detector(page,pages_before+accepted)):
            return {'status':'complete','pages':accepted,'reason':None}
        if page['next'] is None: return {'status':'partial','pages':accepted,'reason':'unknown-end'}
        if accepted>=max_pages: return {'status':'partial','pages':accepted,'reason':'page-cap'}
        try:
            await press_next(page['message_id'],page['next'])
        except asyncio.CancelledError: raise
        except Exception:
            # The server may have applied the click even when its response was
            # lost. Inspect once, never send the same click a second time.
            pass
        try: updated=await read_page(page['message_id'])
        except asyncio.CancelledError: raise
        except Exception: return {'status':'partial','pages':accepted,'reason':'read-failed'}
        try: after=page_info(updated,bot_id,allowed)
        except (TypeError,ValueError): return {'status':'partial','pages':accepted,'reason':'unconfirmed'}
        if after['message_id']!=page['message_id']:
            # A bot may emit a new message instead of editing the old one.
            # Only explicit consecutive page numbers make that transition
            # distinguishable from an unrelated response in the same chat.
            if not (after['message_id']>page['message_id'] and page['page_number'] is not None
                    and after['page_number']==page['page_number']+1 and after['page_total']==page['page_total']):
                return {'status':'partial','pages':accepted,'reason':'different-message'}
        if after['digest']==page['digest']:
            return {'status':'partial','pages':accepted,'reason':'no-transition'}
        if page['page_number'] is not None:
            numbered=(after['page_number']==page['page_number']+1 and after['page_total']==page['page_total'])
            # Some supported bots replace the last fraction with only a
            # previous button. Accept that layout only from the penultimate page.
            final_without_fraction=(after['page_number'] is None and page['page_number']+1==page['page_total']
                and end_detector and end_detector(after,pages_before+accepted+1))
            if not numbered and not final_without_fraction:
                return {'status':'partial','pages':accepted,'reason':'noncontiguous'}
        message=updated
    return {'status':'partial','pages':accepted,'reason':'page-cap'}


def sotv_end_after_first_page(page,pages):
    """Only use after a verified sotv search started at its first page."""
    return pages>1 and page['next'] is None and page['has_previous'] and not page['unknown_callbacks']
