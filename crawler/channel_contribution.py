"""Bound and stagger channel metadata updates without losing new channels."""
import hashlib
import json

MAX_CHANNELS = 500
MIN_CHANGED_INTERVAL = 24 * 3600
REFRESH_INTERVAL = 7 * 24 * 3600


def fingerprint(channel):
    raw = json.dumps(channel, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def select_due(channels, states, now, limit=MAX_CHANNELS):
    """New first, then oldest due; a changed row is coalesced for one day."""
    if type(limit) is not int or not 1 <= limit <= MAX_CHANNELS:
        raise ValueError('invalid channel batch limit')
    due = []
    for channel in channels:
        state = states.get(channel['username'])
        digest = fingerprint(channel)
        if state is None:
            due.append((0, channel['username'], channel, digest))
            continue
        sent = state['last_sent_at'].timestamp()
        age = max(0, now - sent)
        retry = state.get('retry_after')
        if retry is not None and retry.timestamp() > now and digest == state['fingerprint']:
            continue
        if age >= REFRESH_INTERVAL or (age >= MIN_CHANGED_INTERVAL and digest != state['fingerprint']):
            due.append((sent, channel['username'], channel, digest))
    due.sort(key=lambda item:(item[0], item[1]))
    return [(channel, digest) for _, _, channel, digest in due[:limit]]
