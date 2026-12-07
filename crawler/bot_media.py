"""Account-local, user-triggered bot media resolution with guarded correlation.

Never publishes private bot replies. An ambiguous or inaccessible reply is
silently skipped; a caller must verify the local subscription before use.
"""
import asyncio
import re
import bot_link_title
import secrets
import time
import weakref
from datetime import datetime, timezone

_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')
_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_EPISODE=re.compile(r'(?:第\s*(\d{1,4})\s*[集话話期]|s\d{1,2}[ ._-]*e(\d{1,4})|(?:^|[^a-z])e(?:p)?[ ._-]*(\d{1,4})(?:\b|$))',re.I)
_NUMBER_FILE=re.compile(r'^\s*0*(\d{1,4})\s*(?:\.[a-z0-9]{2,6})?\s*$',re.I)
_SEASON=re.compile(r'(?:第\s*(\d{1,3})\s*季|s(\d{1,3})[ ._-]*e\d{1,4})',re.I)
_BARE_TV=re.compile(r'^(?P<title>.+?)\s+(?P<episode>\d{1,3})\s+电视剧\s*$',re.I)
QUIET_SECONDS=30
# A bot that answers "subscribe to this channel first" names the channel on its buttons. tgarr
# joins what the buttons name, a few at most, and asks again later. TGARR_BOT_AUTO_SUBSCRIBE=0
# turns this off; the daily limit on joining is the crawler's own.
GATE=re.compile('订阅|訂閱|关注|關注|加入|subscribe|join',re.I)
GATE_JOINS=3
_CHANNEL=re.compile(r'https?://(?:t|telegram)\.me/(\+[A-Za-z0-9_-]{10,40}|joinchat/[A-Za-z0-9_-]{10,40}|[A-Za-z][A-Za-z0-9_]{3,31})/?(?:\?.*)?$')


_KINDS=(('subscribe_first',GATE),
        ('verify_first',re.compile('验证|驗證|captcha|verify|人机|人機|验证码',re.I)),
        ('daily_limit',re.compile('次数|次數|上限|已达|已達|明天|limit|tomorrow|too many|频繁|頻繁',re.I)),
        ('advert_first',re.compile('广告|廣告|赞助|贊助|sponsor|advert',re.I)),
        ('not_found',re.compile('不存在|失效|已删除|已刪除|找不到|not found|expired|invalid',re.I)))


def answer_shape(messages,files=0):
    """What kind of answer a bot gave in place of one file, read for its form only.

    tgarr indexes Telegram files and nothing else: an answer that points outside Telegram (a
    cloud drive, a web page) is counted as such and its links are never kept as resources."""
    if files>1: return {'kind':'several_files','messages':files,'buttons':0,'links':0,'sample':''}
    if not messages: return {'kind':'no_answer','messages':0,'buttons':0,'links':0,'sample':''}
    text=' '.join(' '.join(str(getattr(m,'text',None) or getattr(m,'caption',None) or '').split()) for m in messages)
    buttons=links=outside=0
    for m in messages:
        for row in getattr(getattr(m,'reply_markup',None),'inline_keyboard',None) or []:
            for button in row or []:
                url=str(getattr(button,'url',None) or '')
                if url:
                    links+=1
                    if not re.match(r'https?://(?:t|telegram)\.me/',url): outside+=1
                else: buttons+=1
    if re.search(r'https?://(?!(?:t|telegram)\.me/)',text): outside+=1
    kind=next((name for name,rule in _KINDS if rule.search(text)),None)
    if kind is None: kind='outside_telegram' if outside else 'buttons_only' if buttons or links else 'text_only'
    return {'kind':kind,'messages':len(messages),'buttons':buttons,'links':links,'sample':text[:120]}


def gate_channels(message):
    """The channels a "subscribe first" answer points to: usernames, or whole invite links."""
    text=str(getattr(message,'text',None) or getattr(message,'caption',None) or '')
    if not GATE.search(text): return []
    found=[]
    for row in getattr(getattr(message,'reply_markup',None),'inline_keyboard',None) or []:
        for button in row or []:
            match=_CHANNEL.match(str(getattr(button,'url',None) or ''))
            if not match: continue
            name=match.group(1)
            if name.startswith(('+','joinchat/')): target='https://t.me/'+name
            elif name.lower().endswith('bot'): continue            # another bot, not a channel
            else: target=name
            if target not in found: found.append(target)
    return found[:GATE_JOINS]

SETTLE_SECONDS=2
BACKGROUND_IDENTITY_TTL=15*60
_identity_cache={}
_account_identity_cache={}
_locks=weakref.WeakValueDictionary()


def _lock(account,bot):
    key=(account,bot)
    lock=_locks.get(key)
    if lock is None:
        lock=asyncio.Lock(); _locks[key]=lock
    return lock


def _reply_id(message):
    value=getattr(message,'reply_to_message_id',None)
    if value is None: value=getattr(getattr(message,'reply_to_message',None),'id',None)
    return value


def _media(message):
    video=getattr(message,'video',None)
    if video is not None: return video
    document=getattr(message,'document',None)
    mime=getattr(document,'mime_type',None) if document is not None else None
    name=getattr(document,'file_name',None) if document is not None else None
    if isinstance(mime,str) and mime.lower().startswith('video/'): return document
    if isinstance(name,str) and re.search(r'\.(?:mkv|mp4|m4v|webm|avi|mov|mpeg|mpg)$',name,re.I): return document
    return None


def _episode(value):
    if not isinstance(value,str): return None
    match=_EPISODE.search(value)
    if match: return int(next(x for x in match.groups() if x is not None))
    bare=_BARE_TV.fullmatch(value.strip())
    if bare and len(bare.group('title').strip())>=2 and int(bare.group('episode'))>0:
        return int(bare.group('episode'))
    return None


def _season(value):
    if not isinstance(value,str): return None
    match=_SEASON.search(value)
    return int(next(x for x in match.groups() if x is not None)) if match else None


def tv_metadata(value):
    """A link named as one episode: "series 7 电视剧", "series 13", "series 第二季 第1集" ..."""
    named=bot_link_title.parse(value)
    return {'type':'tv','season':named['season'],'episode':named['episode']} if named else None


def _title_matches(title,message):
    if not isinstance(title,str) or not title.strip(): return False
    media=_media(message)
    filename=getattr(media,'file_name',None) or ''
    caption=getattr(message,'caption',None) or ''
    expected=_episode(title)
    named=bot_link_title.parse(title) if expected is None else None       # "series 13"
    if named: expected=named['episode']
    actual=_episode(filename)
    if actual is None: actual=_episode(caption)
    if actual is None:
        number=_NUMBER_FILE.fullmatch(filename)
        if number: actual=int(number.group(1))
    normalized=lambda value: ''.join(c.casefold() for c in value if c.isalnum())
    text=normalized(filename+' '+caption)
    if expected is not None:
        if actual is None or expected!=actual: return False
        season=_season(title)
        if season is not None and _season(filename+' '+caption)!=season: return False
        bare=_BARE_TV.fullmatch(title.strip())
        series=normalized(named['series'] if named else _SEASON.sub('',bare.group('title') if bare else _EPISODE.sub('',title)))
        return len(series)>=2 and series in text
    wanted=normalized(title)
    return len(wanted)>=4 and wanted in text


async def _history_page(client,bot,offset_id=0):
    """One Telegram page; the high-level iterator can request extra pages."""
    if not hasattr(client,'invoke'):
        kwargs={'limit':20}
        if offset_id: kwargs['offset_id']=offset_id
        return [message async for message in client.get_chat_history(bot,**kwargs)]
    from pyrogram import raw, utils
    peer=await client.resolve_peer(bot)
    query=raw.functions.messages.GetHistory(peer=peer,offset_id=offset_id,offset_date=0,add_offset=0,
        limit=20,max_id=0,min_id=0,hash=0)
    answer=await client.invoke(query,sleep_threshold=0)
    return await utils.parse_messages(client,answer,replies=0)


async def _recent_history(client,bot):
    return await _history_page(client,bot)


async def _start_link(client,bot,start):
    """Use Telegram's deep-link method and correlate the resulting outgoing ID."""
    if not hasattr(client,'invoke'):
        sent=await client.send_message(bot,'/start '+start)
        return getattr(sent,'id',None)
    from pyrogram import raw
    peer=await client.resolve_peer(bot)
    if not isinstance(peer,raw.types.InputPeerUser): raise ValueError('invalid bot peer')
    nonce=secrets.randbits(63)
    user=raw.types.InputUser(user_id=peer.user_id,access_hash=peer.access_hash)
    result=await client.invoke(raw.functions.messages.StartBot(bot=user,peer=peer,random_id=nonce,start_param=start),
                               sleep_threshold=0)
    ids=[u.id for u in getattr(result,'updates',[]) or [] if getattr(u,'random_id',None)==nonce
         and type(getattr(u,'id',None)) is int and u.id>0]
    if len(set(ids))!=1: raise ValueError('unmatched start update')
    return ids[0]


async def resolve(client,limited_call,account,bot,username,start,timeout=12,expected_title=None,trace=None,background=False,
                  prior_request_id=None,on_sent=None,auto_subscribe=False,observe=None):
    """Resolve one bot reply; unthreaded correlation remains an inference."""
    if (type(account) is not int or not 0<account<2**63 or type(bot) is not int or not 0<bot<2**63
            or not isinstance(username,str) or not _NAME.fullmatch(username)
            or not isinstance(start,str) or not _START.fullmatch(start)
            or not isinstance(timeout,(int,float)) or not 0<timeout<=30):
        raise ValueError('invalid bot request')
    def mark(value):
        if trace:
            try: trace(value)
            except Exception: pass
    async with _lock(account,bot):
        try:
            key=(id(client),account,bot,username)
            account_key=(id(client),account)
            # Who the session is and who the bot is do not change from one link to the next: asked
            # for every link of a series, Telegram answered get_me with FloodWait. Both are now
            # remembered for a quarter of an hour for grabbed links too, as for background checks.
            account_cached=_account_identity_cache.get(account_key,0)>time.monotonic()
            if not account_cached:
                mark('account')
                me=await asyncio.wait_for(limited_call('get_me',client.get_me,wait=False,user=not background),timeout=5)
                if getattr(me,'id',None)!=account: mark('account_mismatch'); return None
                if len(_account_identity_cache)>=128: _account_identity_cache.clear()
                _account_identity_cache[account_key]=time.monotonic()+BACKGROUND_IDENTITY_TTL
            cached=_identity_cache.get(key,0)>time.monotonic()
            if not cached:
                mark('identity')
                user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(username),
                                                          username=username,wait=False,user=not background),timeout=5)
                if getattr(user,'id',None)!=bot or getattr(user,'is_bot',None) is not True:
                    mark('identity_mismatch')
                    return None
                if len(_identity_cache)>=512: _identity_cache.clear()
                _identity_cache[key]=time.monotonic()+BACKGROUND_IDENTITY_TTL
            async def history():
                return await _recent_history(client,bot)
            recent=await asyncio.wait_for(limited_call('get_chat_history',history,wait=False,user=not background),timeout=5)
            mark('history')
            prior_ids={getattr(item,'id',None) for item in recent
                       if (getattr(item,'outgoing',False) or getattr(getattr(item,'from_user',None),'id',None)==account)
                       and type(getattr(item,'id',None)) is int and item.id>0
                       and getattr(item,'text',None)=='/start '+start}
            if type(prior_request_id) is int and 0<prior_request_id<2**31:
                prior_ids.add(prior_request_id)
            prior_matches=[item for item in recent if _reply_id(item) in prior_ids
                           and getattr(getattr(item,'chat',None),'id',None)==bot
                           and getattr(getattr(item,'from_user',None),'id',None)==bot and _media(item) is not None]
            if len(prior_matches)==1:
                mark('existing_direct_match')
                return prior_matches[0]
            if prior_request_id is not None:
                # The reply may have moved out of the newest page. Read at
                # most two older pages under the same Telegram rate gate; no
                # messages are sent and a repeated/ambiguous page fails shut.
                visited=set()
                for _ in range(2):
                    ids=[getattr(m,'id',None) for m in recent]
                    ids=[x for x in ids if type(x) is int and x>0]
                    if len(recent)<20 or not ids or min(ids)<=prior_request_id: break
                    offset=min(ids)
                    if offset in visited: break
                    visited.add(offset)
                    recent=await asyncio.wait_for(limited_call('get_chat_history',
                        lambda offset=offset:_history_page(client,bot,offset),wait=False,user=not background),timeout=10)
                    matches=[item for item in recent if _reply_id(item)==prior_request_id
                        and getattr(getattr(item,'chat',None),'id',None)==bot
                        and getattr(getattr(item,'from_user',None),'id',None)==bot and _media(item) is not None]
                    if len(matches)==1:
                        mark('existing_direct_match')
                        return matches[0]
                    if len(matches)>1: break
                mark('awaiting_reply')
                return None
            for item in recent:
                if getattr(item,'outgoing',False) or getattr(getattr(item,'from_user',None),'id',None)==account:
                    date=getattr(item,'date',None)
                    if not isinstance(date,datetime): mark('missing_outgoing_date'); return None
                    if date.tzinfo is None: date=date.replace(tzinfo=timezone.utc)
                    if time.time()-date.timestamp()<QUIET_SECONDS: mark('recent_outgoing'); return None
                    break
            mark('send')
            # One request a minute goes to bots, and the day's count is taken before the wait for
            # that turn. With five seconds here a grabbed link gave up before its turn came, and
            # each try still counted: 74 of the day's requests went in twenty minutes for nothing.
            # A grabbed link now waits for its turn; a background check keeps the short wait.
            request_id=await asyncio.wait_for(limited_call('bot_start',lambda:_start_link(client,bot,start),
                                                         wait=False,user=not background),timeout=5 if background else 75)
            mark('sent')
            if type(request_id) is not int or request_id<=0: mark('invalid_sent_id'); return None
            if on_sent is not None:
                await on_sent(request_id)
            deadline=time.monotonic()+timeout
            candidate_id=None; candidate_since=None; said=[]
            while time.monotonic()<deadline:
                try:
                    messages=await asyncio.wait_for(limited_call('get_chat_history',history,wait=False,user=not background),
                                                    timeout=min(10,max(.1,deadline-time.monotonic())))
                except asyncio.TimeoutError:
                    mark('poll_timeout')
                    continue
                if any(getattr(m,'id',0)>request_id and (getattr(m,'outgoing',False)
                        or getattr(getattr(m,'from_user',None),'id',None)==account) for m in messages): mark('intervening_outgoing'); return None
                matches=[m for m in messages if getattr(m,'id',0)>request_id
                    and getattr(getattr(m,'chat',None),'id',None)==bot
                    and getattr(getattr(m,'from_user',None),'id',None)==bot
                    and _media(m) is not None]
                # what the bot sent instead of a file, to be named if no file comes
                said=[m for m in messages if getattr(m,'id',0)>request_id
                    and getattr(getattr(m,'from_user',None),'id',None)==bot and _media(m) is None]
                if len(matches)>1:
                    if observe is not None: observe(answer_shape([],files=len(matches)))
                    mark('multiple_videos'); return None
                if len(matches)==1:
                    message=matches[0]; reply=_reply_id(message)
                    if reply==request_id: mark('direct_match'); return message
                    if reply is not None or not _title_matches(expected_title,message): mark('title_mismatch'); return None
                    # Some bots delete the sent command immediately. Its
                    # returned message ID still bounds any later response.
                    if candidate_id!=message.id:
                        candidate_id=message.id; candidate_since=time.monotonic()
                    elif time.monotonic()-candidate_since>=SETTLE_SECONDS:
                        mark('inferred_match')
                        return message
                # Background verification can wait longer for a slow bot
                # without increasing the rate of history requests.
                interval=2 if background else 1
                await asyncio.sleep(min(interval,max(0,deadline-time.monotonic())))
            if observe is not None: observe(answer_shape(said))
            if said:
                first=min(said,key=lambda m:getattr(m,'id',0))
                text=' '.join(str(getattr(first,'text',None) or getattr(first,'caption',None) or '').split())[:60]
                mark('bot_answered_without_file messages=%d buttons=%s text=%s'%(len(said),
                     'yes' if getattr(first,'reply_markup',None) is not None else 'no',text))
                wanted=[] if background or not auto_subscribe else [c for m in said for c in gate_channels(m)][:GATE_JOINS]
                joined=0
                for channel in wanted:
                    try:
                        await asyncio.wait_for(limited_call('join_chat',lambda channel=channel:client.join_chat(channel),
                                                            wait=False,user=True),timeout=20)
                        joined+=1
                    except Exception as error:
                        if 'ALREADY' in str(error).upper(): joined+=1; continue
                        mark('join_failed_'+type(error).__name__); break
                if wanted and joined==len(wanted):
                    mark('subscribed channels=%d'%joined)
                    return None
            else: mark('bot_sent_nothing')
            mark('timeout')
        except Exception as error:
            # the limiter uses one error for "today's count is used up" and for "this call is
            # paused for some seconds after a FloodWait": only the first lasts until the day turns
            mark('exception_'+type(error).__name__+('_paused' if 'paused for' in str(error) else ''))
            return None
    return None
