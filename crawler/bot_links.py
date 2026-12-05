"""Extract bot start links from Telegram text-url entities without trusting their host."""
from urllib.parse import parse_qsl, urlsplit
import re
import hashlib
import json

# Collectible Telegram usernames can be shorter than ordinary usernames.
# The allow-list must still map each name to a separately verified bot ID.
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
_START = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def safe_title(title):
    if not isinstance(title,str) or not title.strip() or len(title)>300 or '\x00' in title:
        return False
    try:
        title.encode('utf-8')
    except UnicodeError:
        return False
    return True


def text_utf16(text, offset, length):
    """Telegram entity offsets count UTF-16 code units, not Python characters."""
    try:
        raw = text.encode('utf-16-le')
        if offset < 0 or length <= 0 or (offset + length) * 2 > len(raw):
            return ''
        return raw[offset * 2:(offset + length) * 2].decode('utf-16-le')
    except (UnicodeError, TypeError):
        return ''


def candidate_url(url):
    """Parse a possible bot link; the username is untrusted until resolved."""
    try:
        if isinstance(url,str) and re.match(r'^(?:t\.me|telegram\.me)/',url,re.IGNORECASE):
            url='https://'+url
        p = urlsplit(url)
        if p.scheme.lower() != 'https' or p.hostname not in ('t.me', 'telegram.me'):
            return None
        if p.username is not None or p.password is not None or p.port not in (None, 443) or p.fragment:
            return None
        name = p.path.strip('/')
        if not _NAME.fullmatch(name):
            return None
        pairs = parse_qsl(p.query, keep_blank_values=True, strict_parsing=True)
        if len(pairs) != 1 or pairs[0][0] != 'start' or not _START.fullmatch(pairs[0][1]):
            return None
        return name.lower(), pairs[0][1]
    except (TypeError, ValueError):
        return None


def parse_url(url, allowed):
    parsed = candidate_url(url)
    return parsed if parsed and parsed[0] in allowed else None


def extract(text, entities, allowed):
    """Extract entries; allowed maps every validated alias to a stable bot ID."""
    allowed = {x.lower().lstrip('@'): int(bot_id) for x, bot_id in allowed.items()}
    found = []
    for e in entities or ():
        if e.get('type') not in ('text_link', 'text_url'):
            continue
        title = text_utf16(text, e.get('offset'), e.get('length'))
        parsed = parse_url(e.get('url'), allowed)
        if safe_title(title) and parsed:
            found.append({'title': title, 'bot_id': allowed[parsed[0]],
                          'bot': parsed[0], 'start': parsed[1]})
    return found


def _message_data(message):
    text = getattr(message, 'text', None)
    entities = getattr(message, 'entities', None)
    if text is None:
        text = getattr(message, 'caption', None)
        entities = getattr(message, 'caption_entities', None)
    if text is None:
        return '', []
    values = []
    for item in entities or ():
        kind = getattr(item, 'type', None)
        kind = getattr(kind, 'name', kind)
        if not isinstance(kind, str):
            continue
        values.append({'type': kind.lower(), 'offset': getattr(item, 'offset', None),
                       'length': getattr(item, 'length', None), 'url': getattr(item, 'url', None)})
    return str(text), values


def extract_message(message, allowed):
    """Adapt a Kurigram Message without reading anything outside its text entities."""
    text, values = _message_data(message)
    return extract(text, values, allowed)


def candidate_names(text, entities):
    """Unverified destination names only; never treat these as confirmed bots."""
    found = set()
    for e in entities or ():
        if e.get('type') not in ('text_link', 'text_url', 'url'):
            continue
        visible = text_utf16(text, e.get('offset'), e.get('length'))
        if not visible:
            continue
        parsed = candidate_url(visible if e.get('type') == 'url' else e.get('url'))
        if parsed:
            found.add(parsed[0])
    return sorted(found)


def candidate_names_from_message(message):
    text, values = _message_data(message)
    return candidate_names(text, values)


def candidate_entries_from_message(message, allowed):
    """Keep unverified public deep links locally for later ID verification."""
    text, values = _message_data(message)
    found = []
    for entity in values:
        if entity.get('type') not in ('text_link', 'text_url'):
            continue
        title = text_utf16(text, entity.get('offset'), entity.get('length')).strip()
        parsed = candidate_url(entity.get('url'))
        if safe_title(title) and parsed and parsed[0] not in allowed:
            found.append({'alias':parsed[0], 'start':parsed[1], 'title':title})
    return found


def message_digest(message):
    """Fingerprint public link/title contents without sending them to centre."""
    entries=candidate_entries_from_message(message,{})
    if len(entries)>10000: return None
    values=sorted({(e['alias'],e['start'],e['title']) for e in entries})
    try:
        encoded=json.dumps(values,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    except UnicodeError:
        return None
    return hashlib.sha256(encoded).hexdigest()
