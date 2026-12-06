"""Small Real-Debrid adapter; credentials and generated URLs stay client-local."""
import asyncio
import json
import re
import urllib.error
import urllib.parse
import urllib.request

BASE = 'https://api.real-debrid.com/rest/1.0/'
_ID = re.compile(r'^[A-Za-z0-9]{1,64}$')


class ProviderError(Exception):
    def __init__(self, status, code=None, retry_after=None):
        super().__init__('Real-Debrid request failed')
        self.status, self.code, self.retry_after = status, code, retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError('invalid provider resource ID')
    return value


class RealDebrid:
    def __init__(self, token, opener=None):
        if not isinstance(token, str) or not token or len(token) > 1024 or '\n' in token or '\r' in token:
            raise ValueError('invalid provider credential')
        self._token = token
        self._open = opener or urllib.request.build_opener(_NoRedirect()).open

    def _request(self, method, path, form=None, data=None, content_type=None):
        if form is not None:
            data = urllib.parse.urlencode(form).encode('utf-8')
            content_type = 'application/x-www-form-urlencoded'
        headers = {'Authorization': 'Bearer ' + self._token, 'Accept': 'application/json'}
        if content_type: headers['Content-Type'] = content_type
        req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with self._open(req, timeout=20) as response:
                body = response.read(2_000_001)
                if len(body) > 2_000_000: raise ProviderError(response.status)
                return json.loads(body) if body else None
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read(4096))
                code = payload.get('error_code') if isinstance(payload, dict) else None
            except (ValueError, UnicodeError): code = None
            retry = error.headers.get('Retry-After') if error.headers else None
            error.close()
            raise ProviderError(error.code, code, retry) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            if isinstance(error, ProviderError): raise
            raise ProviderError(None) from None

    async def user(self):
        return await asyncio.to_thread(self._request, 'GET', 'user')

    async def add_magnet(self, magnet):
        if not isinstance(magnet, str) or len(magnet) > 16384 or not magnet.startswith('magnet:?'):
            raise ValueError('invalid magnet')
        result = await asyncio.to_thread(self._request, 'POST', 'torrents/addMagnet', {'magnet': magnet})
        return _id(result.get('id') if isinstance(result, dict) else None)

    async def add_torrent(self, data):
        if not isinstance(data, bytes) or not 0 < len(data) <= 4_000_000:
            raise ValueError('invalid torrent file')
        result = await asyncio.to_thread(self._request, 'PUT', 'torrents/addTorrent', None, data, 'application/x-bittorrent')
        return _id(result.get('id') if isinstance(result, dict) else None)

    async def info(self, torrent_id, expected_hash=None):
        return await asyncio.to_thread(self._request, 'GET', 'torrents/info/' + _id(torrent_id))

    async def torrents(self,offset=0,limit=100):
        if type(offset) is not int or not 0<=offset<=100_000 or type(limit) is not int or not 1<=limit<=100:
            raise ValueError('invalid pagination')
        path='torrents?'+urllib.parse.urlencode({'offset':offset,'limit':limit})
        value=await asyncio.to_thread(self._request,'GET',path)
        if not isinstance(value,list) or len(value)>limit: raise ProviderError(None)
        return value

    async def remove(self, torrent_id):
        """Take the torrent off the account, giving its download slot back."""
        try:
            await asyncio.to_thread(self._request, 'DELETE', 'torrents/delete/' + _id(torrent_id))
        except ProviderError as error:
            if error.status != 404: raise          # already gone is gone

    async def select_files(self, torrent_id, files):
        if not isinstance(files, (tuple, list)) or not files or any(type(i) is not int or not 0 < i < 2**31 for i in files):
            raise ValueError('invalid selection')
        return await asyncio.to_thread(self._request, 'POST', 'torrents/selectFiles/' + _id(torrent_id),
                                       {'files': ','.join(str(i) for i in files)})

    async def unrestrict(self, link):
        parsed = urllib.parse.urlsplit(link)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or len(link) > 8192:
            raise ValueError('invalid provider link')
        return await asyncio.to_thread(self._request, 'POST', 'unrestrict/link', {'link': link})
