"""Stream a provider file over HTTPS with DNS pinning and bounded size.

The caller owns staging, retry and publication of the destination file.  URLs
and credentials must stay local and must not be included in error messages.
"""
import http.client
import ipaddress
import re
import socket
import ssl
from urllib.parse import urlsplit

import debrid_manifest


class TransferError(Exception):
    pass


def _addresses(host):
    try:
        answers=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
        result=[]
        for family,kind,proto,_,address in answers:
            if family not in (socket.AF_INET,socket.AF_INET6):
                continue
            ip=ipaddress.ip_address(address[0].split('%',1)[0])
            if not ip.is_global or (isinstance(ip,ipaddress.IPv6Address) and ip.ipv4_mapped and not ip.ipv4_mapped.is_global):
                raise TransferError('provider address is not public')
            item=(family,kind,proto,address)
            if item not in result: result.append(item)
        if not result or len(result)>32: raise TransferError('invalid provider addresses')
        return result
    except (socket.gaierror,ValueError,OSError):
        raise TransferError('provider address lookup failed') from None


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,host,addresses,timeout):
        super().__init__(host,443,timeout=timeout,context=ssl.create_default_context())
        self._addresses=addresses

    def connect(self):
        last=None
        for family,kind,proto,address in self._addresses:
            sock=None
            try:
                sock=socket.socket(family,kind,proto)
                sock.settimeout(self.timeout)
                sock.connect(address)
                self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
                return
            except (OSError,ssl.SSLError) as error:
                last=error
                if sock: sock.close()
        raise TransferError('provider connection failed') from last


def strong_etag(value):
    """Return a safe strong HTTP entity tag, or None if it cannot protect a resume."""
    if not isinstance(value,str) or not re.fullmatch(r'"[\x21\x23-\x7e]{1,200}"',value):
        return None
    return value


def download(url,destination,expected_size,timeout=30,stop=None,offset=0,validator=None,on_validator=None):
    """Write exactly expected_size bytes; resume only against a matching strong ETag.

    A server that ignores Range or changes the entity is safely restarted from
    byte zero; malformed partial responses are rejected without publication.
    """
    if type(expected_size) is not int or not 0<=expected_size<2**63:
        raise ValueError('invalid expected size')
    if type(offset) is not int or not 0<=offset<=expected_size or (offset and offset==expected_size):
        raise ValueError('invalid offset')
    if offset and (strong_etag(validator) != validator or destination.tell()!=offset):
        raise ValueError('unsafe resume')
    if on_validator is not None and not callable(on_validator): raise ValueError('invalid callback')
    try:
        if stop is not None and stop.is_set(): raise TransferError('transfer stopped')
        debrid_manifest.safe_link(url)
        parsed=urlsplit(url)
        host=parsed.hostname.encode('idna').decode('ascii')
        if len(host)>253 or any(ord(c)<33 or ord(c)>126 for c in host):
            raise ValueError('invalid hostname')
        target=parsed.path or '/'
        if parsed.query: target+='?'+parsed.query
        if any(ord(c)<33 or ord(c)>126 for c in target): raise ValueError('invalid request target')
        addresses=_addresses(host)
        connection=_PinnedHTTPS(host,addresses,timeout)
        try:
            headers={'Accept-Encoding':'identity','Connection':'close'}
            if offset:
                headers['Range']='bytes=%d-' % offset
                headers['If-Range']=validator
            connection.request('GET',target,headers=headers)
            response=connection.getresponse()
            entity=strong_etag(response.getheader('ETag'))
            if offset and response.status==206:
                expected_range='bytes %d-%d/%d' % (offset,expected_size-1,expected_size)
                if response.getheader('Content-Range')!=expected_range or entity!=validator:
                    raise TransferError('provider resume mismatch')
            elif response.status==200:
                if offset:
                    # If-Range was rejected: overwrite the old partial, never append it.
                    destination.seek(0); destination.truncate(0); offset=0
            else:
                raise TransferError('provider returned an unexpected status')
            if response.getheader('Content-Encoding','identity').lower()!='identity':
                raise TransferError('provider returned encoded data')
            length=response.getheader('Content-Length')
            remaining=expected_size-offset
            if length is not None and (not length.isascii() or not length.isdigit() or int(length)!=remaining):
                raise TransferError('provider size does not match')
            if on_validator is not None: on_validator(entity)
            count=offset
            while True:
                if stop is not None and stop.is_set(): raise TransferError('transfer stopped')
                data=response.read1(min(1024*1024,expected_size-count+1))
                if not data: break
                count+=len(data)
                if count>expected_size: raise TransferError('provider size does not match')
                if destination.write(data)!=len(data): raise TransferError('local write failed')
            if count!=expected_size: raise TransferError('provider size does not match')
            if stop is not None and stop.is_set(): raise TransferError('transfer stopped')
            return count
        finally:
            connection.close()
    except TransferError:
        raise
    except (ValueError,UnicodeError,OSError,ssl.SSLError,http.client.HTTPException):
        raise TransferError('provider transfer failed') from None
