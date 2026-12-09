"""tgarr's own line to Sonarr and Radarr: their address and API key, and what is asked of them.

Sonarr and Radarr reach tgarr as an indexer and as a download client. Two things they
cannot do that way, and tgarr does over their API when the user gave an address and a key
(Settings -> Sonarr and Radarr; the SONARR_URL / SONARR_API_KEY environment of old still
counts):

    episode_totals(series)      how many episodes each series has: a set of bot links that
                                runs past that number is cut differently and is not offered
    fail(url, key, hash)        a Debrid download the provider gave up is shown by Sonarr as a
                                warning only (it never fails a qBittorrent download by
                                itself): it is taken out of the queue as failed, and Sonarr
                                looks for another release if it is set to

Nothing here is called unless a key is saved. The key is never shown again once saved.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

APPS = ('sonarr', 'radarr')
DEFAULT_URL = {'sonarr': 'http://host.docker.internal:8989', 'radarr': 'http://host.docker.internal:7878'}
_KEY = re.compile(r'^[A-Za-z0-9]{16,128}$')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS series_episode_totals (
 tvdb_id BIGINT PRIMARY KEY,title_key TEXT NOT NULL,episodes INTEGER NOT NULL CHECK (episodes>0),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS series_episode_totals_title ON series_episode_totals(title_key);
'''


async def ensure_schema(conn):
    await conn.execute(SCHEMA)


def clean_url(value):
    """An http(s) address without a trailing slash, or '' when it is not one."""
    if not isinstance(value, str): return ''
    value = value.strip().rstrip('/')
    if len(value) > 200 or any(c.isspace() or ord(c) < 32 for c in value): return ''
    try: parts = urllib.parse.urlsplit(value)
    except ValueError: return ''
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.query or parts.fragment or parts.username:
        return ''
    return value


def clean_key(value):
    value = value.strip() if isinstance(value, str) else ''
    return value if _KEY.match(value) else ''


def settings(rows, environ=None):
    """{app: {'url', 'key'}} from the saved config values, the environment standing in for
    what was never saved. An app without a key is not connected (its 'key' is '')."""
    environ = os.environ if environ is None else environ
    out = {}
    for app in APPS:
        key = clean_key(rows.get(f'arr_{app}_key') or '') or clean_key(environ.get(f'{app.upper()}_API_KEY', ''))
        url = (clean_url(rows.get(f'arr_{app}_url') or '') or clean_url(environ.get(f'{app.upper()}_URL', ''))
               or DEFAULT_URL[app])
        out[app] = {'url': url, 'key': key}
    return out


async def load(conn, environ=None):
    rows = await conn.fetch("SELECT key,value FROM config WHERE key LIKE 'arr\\_%' ESCAPE '\\'")
    return settings({r['key']: r['value'] for r in rows}, environ)


def call(url, key, method, path, query=None, timeout=20):
    """One request to the app's API; the parsed answer (None for an empty one). Raises OSError
    when it cannot be reached or refuses, ValueError when the answer is not JSON."""
    target = f"{url}/api/v3/{path.lstrip('/')}" + ('?' + urllib.parse.urlencode(query) if query else '')
    request = urllib.request.Request(target, method=method, headers={'X-Api-Key': key, 'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        raw = answer.read(64 * 1024 * 1024)
    return json.loads(raw) if raw.strip() else None


def status(url, key, timeout=10):
    """(the app's own name, its version) - what a saved address and key are tested with."""
    answer = call(url, key, 'GET', 'system/status', timeout=timeout)
    if not isinstance(answer, dict) or not isinstance(answer.get('version'), str): raise ValueError('not a Sonarr or Radarr')
    return str(answer.get('appName') or '')[:40], answer['version'][:40]


def why(error):
    """A failed request in a few words a person can act on."""
    if isinstance(error, urllib.error.HTTPError):
        return 'the API key was refused' if error.code in (401, 403) else f'it answered {error.code}'
    if isinstance(error, ValueError): return 'the answer was not from Sonarr or Radarr'
    return 'it could not be reached at this address'


def title_key(text):
    """A title as words only, without a leading "the": how Sonarr itself asks for a series."""
    if not isinstance(text, str): return ''
    out = ' '.join(re.sub(r'[^\w]+', ' ', text.lower().replace("'", '').replace('’', '')).split())
    return out[4:] if out.startswith('the ') and len(out) > 4 else out


def episode_totals(series):
    """[(tvdb id, title key, episodes)] for the series of Sonarr's /series answer whose
    seasons say how many episodes they have. Specials (season 0) are not counted."""
    out = []
    for item in series if isinstance(series, list) else ():
        if not isinstance(item, dict): continue
        tvdb, title = item.get('tvdbId'), item.get('title')
        if type(tvdb) is not int or tvdb <= 0 or not title_key(title): continue
        total = 0
        for season in item.get('seasons') or ():
            if not isinstance(season, dict) or type(season.get('seasonNumber')) is not int or season['seasonNumber'] <= 0: continue
            count = (season.get('statistics') or {}).get('totalEpisodeCount')
            if type(count) is int and count > 0: total += count
        if 0 < total < 100000: out.append((tvdb, title_key(title), total))
    return out


def queue_ids(page, download_id):
    """The queue entries of one page of /queue that belong to this download."""
    want = download_id.lower() if isinstance(download_id, str) else None
    rows = page.get('records') if isinstance(page, dict) else page
    return [row['id'] for row in rows or () if isinstance(row, dict) and type(row.get('id')) is int
            and isinstance(row.get('downloadId'), str) and row['downloadId'].lower() == want] if want else []


def fail(url, key, download_id, timeout=20):
    """Take this download out of the app's queue as failed: blocklisted and removed from the
    download client. Returns how many queue entries that was (0: the app does not hold it)."""
    found = []
    for number in range(1, 11):
        page = call(url, key, 'GET', 'queue', {'page': number, 'pageSize': 500, 'includeUnknownSeriesItems': 'true',
                                               'includeUnknownMovieItems': 'true'}, timeout)
        found += queue_ids(page, download_id)
        rows = page.get('records') if isinstance(page, dict) else None
        if not rows or number * 500 >= (page.get('totalRecords') or 0): break
    for ident in found:
        # Sonarr 3 calls the list a blacklist, later versions a blocklist: both are named
        try: call(url, key, 'DELETE', f'queue/{ident}', {'removeFromClient': 'true', 'blocklist': 'true', 'blacklist': 'true'}, timeout)
        except urllib.error.HTTPError as error:
            if error.code != 404: raise                # one download, several episodes: the first removal took them all
    return len(found)


def outnumbered(total, set_highest):
    """Is a set of links cut differently from the series? It is when it runs past the series'
    last episode: "大时代 93" cannot be an episode of a series of 40."""
    return type(total) is int and type(set_highest) is int and total > 0 and set_highest > total
