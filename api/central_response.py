"""Bound and decode registry JSON replies without retaining excess data."""
import json
import zlib

MAX_WIRE = 4 * 1024 * 1024
MAX_BODY = 16 * 1024 * 1024


def read_json(response,max_wire=MAX_WIRE,max_body=MAX_BODY,return_wire=False):
    if (type(max_wire) is not int or not 0<max_wire<=MAX_WIRE
            or type(max_body) is not int or not 0<max_body<=MAX_BODY or type(return_wire) is not bool):
        raise ValueError('invalid central response limit')
    raw=response.read(max_wire+1)
    wire_size=len(raw)
    if wire_size>max_wire: raise ValueError('central response too large')
    encoding=response.headers.get('content-encoding','').lower().strip()
    if encoding=='gzip':
        try:
            decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
            raw=decoder.decompress(raw,max_body+1)
        except zlib.error:
            raise ValueError('invalid central compression') from None
        if len(raw)>max_body or decoder.unconsumed_tail or decoder.unused_data or not decoder.eof:
            raise ValueError('invalid central compression')
    elif encoding and encoding!='identity':
        raise ValueError('unsupported central encoding')
    if len(raw)>max_body: raise ValueError('central response too large')
    result=json.loads(raw.decode('utf8'))
    return (result,wire_size) if return_wire else result
