"""What the title of a bot link says the file is.

Bots name their links for people: "三体 13", "三体 电视剧17", "海豹突击队 第二季 第1集",
"三国演义 7 电视剧", "大时代(粤语) 9". Read here once, so that a link can be offered to Sonarr and Radarr under
a name they understand before anything has been asked of the bot. Nothing here talks to
Telegram. The same file is kept in api/ and crawler/.
"""
import re

_TAG=r'(?:电视剧|动漫|国产剧|综艺)'
_EPISODE=re.compile(
    rf'^(?P<head>.+?)(?:\s+{_TAG}?\s*(?P<bare>\d{{1,3}})(?:\s+{_TAG})?'
    rf'|\s*第\s*(?P<nth>\d{{1,4}})\s*[集话話期](?:\s+{_TAG})?'
    rf'|[ ._-]+S(?P<season>\d{{1,2}})[ ._-]*E(?P<sxe>\d{{1,4}}))\s*$',re.I)
# a release name: Some.Show.S01E02.1080p
_SCENE=re.compile(r'^(?P<head>.+?)[ ._-]+S(?P<season>\d{1,2})[ ._-]*E(?P<sxe>\d{1,4})(?:[ ._-].*)?$',re.I)
_SEASON=re.compile(r'^(?P<head>.+?)\s*第\s*(?P<n>[0-9一二三四五六七八九十两]{1,3})\s*季\s*$')
_YEAR=re.compile(r'[\s.(（]*(?:19|20)\d{2}[)）]?\s*$')
_BRACKET=re.compile(r'^《(?P<name>[^《》]{1,120})》(?P<tags>(?:\s+\S+)*)\s*$')
# a tag that says the work comes in parts: 电视剧, 国产剧, 日剧 ... but 喜剧 and 剧情 are kinds of film
_SERIAL=re.compile(r'(?<![喜悲歌])剧(?!情)|综艺|动漫|季|集')
# which spoken version a link is, as bots mark it after the name: 大时代(粤语), 某剧【国语版】
_SPOKEN=re.compile(r'\s*[(（\[【]\s*(?P<mark>粤语|粵語|国语|國語|普通话|普通話)(?:版|配音)?\s*[)）\]】]\s*$')
_SPOKEN_CODE={'粤语':'YUE','粵語':'YUE','国语':'CMN','國語':'CMN','普通话':'CMN','普通話':'CMN'}
_DIGIT={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}


def _number(text):
    if text.isdigit(): return int(text)
    if '十' in text:
        tens,_,ones=text.partition('十')
        if len(tens)>1 or len(ones)>1 or (tens and tens not in _DIGIT) or (ones and ones not in _DIGIT): return None
        return (_DIGIT[tens] if tens else 1)*10+(_DIGIT[ones] if ones else 0)
    return _DIGIT.get(text)


def key(text):
    """A name with everything but its letters and digits taken out, for comparing two names."""
    return ''.join(c.casefold() for c in text if c.isalnum()) if isinstance(text,str) else ''


def without_year(text):
    return _YEAR.sub('',text).strip() if isinstance(text,str) else ''


def _spoken(head):
    """(the name without a mark of its spoken version, 'YUE' or 'CMN' or None)."""
    match=_SPOKEN.search(head)
    return (head[:match.start()].strip(),_SPOKEN_CODE[match.group('mark')]) if match else (head,None)


def _episode(title):
    if not isinstance(title,str) or len(title)>300: return None
    match=_SCENE.match(title.strip()) or _EPISODE.match(title.strip())
    if not match: return None
    found=match.groupdict()
    head,spoken=_spoken(found['head'].strip()); season=1
    episode=int(found.get('bare') or found.get('nth') or found['sxe'])
    if found.get('season'): season=int(found['season'])
    else:
        named=_SEASON.match(head)
        if named:
            season=_number(named.group('n')); head=named.group('head').strip()
            if not spoken: head,spoken=_spoken(head)
    if not season or season<=0 or episode<=0 or len(key(head))<2 or key(head).isdigit(): return None
    return {'series':head,'season':season,'episode':episode},spoken


def parse(title):
    """{'series','season','episode'} of a link named as one episode, else None.

    A range ("第1-4集") is several episodes in one file and is not one episode. A four-digit
    number alone is a year, not an episode. A mark of the spoken version ("大时代(粤语) 9") is
    not part of the series' name: language() tells which version it is."""
    read=_episode(title)
    return read[0] if read else None


def language(title):
    """'YUE' (Cantonese) or 'CMN' (Mandarin) when an episode's link says which it is, else None."""
    read=_episode(title)
    return read[1] if read else None


def edition(title):
    """(name, season, spoken version) of the set an episode's link belongs to, else None. A bot
    may hold one series twice - "大时代(粤语) 9" and "大时代 9" are episodes of two sets."""
    read=_episode(title)
    return (key(read[0]['series']),read[0]['season'],read[1]) if read else None


def film(title):
    """The name of a link that is named as one whole work and not as an episode, else None."""
    if not isinstance(title,str) or len(title)>300 or parse(title): return None
    text=title.strip(); match=_BRACKET.match(text)
    if match:
        if _SERIAL.search(match.group('tags')): return None
        text=match.group('name').strip()
    elif re.search(r'第\s*[0-9一二三四五六七八九十两-]+\s*[集话話期季]',text) or '《' in text: return None
    text=without_year(re.sub(r'\s+电影\s*$','',text))
    return text if len(key(text))>=2 else None
