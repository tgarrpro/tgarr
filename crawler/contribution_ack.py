"""Validate an optional compact, ordered resource acknowledgement."""
import base64
import binascii
import zlib

MAX_WIRE = 64 * 1024
MAX_BODY = 128 * 1024


def read_response(response):
    raw = response.read(MAX_WIRE + 1)
    if len(raw) > MAX_WIRE:
        raise ValueError('contribution response too large')
    encoding = response.headers.get('content-encoding', '').lower()
    if encoding == 'gzip':
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(raw, MAX_BODY + 1)
        if len(raw) > MAX_BODY or decoder.unconsumed_tail or decoder.unused_data or not decoder.eof:
            raise ValueError('invalid contribution response compression')
    elif encoding:
        raise ValueError('unsupported contribution response encoding')
    return raw


def partition(result, rows):
    if not isinstance(result, dict) or result.get('status') != 'ok':
        raise ValueError('invalid contribution response')
    accepted, rejected = result.get('accepted'), result.get('rejected')
    if (type(accepted) is not int or type(rejected) is not int or accepted < 0
            or rejected < 0 or accepted + rejected != len(rows)):
        raise ValueError('invalid contribution counts')
    bitmap = result.get('accepted_bitmap_v1')
    if bitmap is None:
        # Older registries return aggregate counts only. Partial success is
        # ambiguous, so retain all rows rather than invent an acknowledgement.
        return ([r['id'] for r in rows], []) if rejected == 0 else ([], [])
    if not isinstance(bitmap, str):
        raise ValueError('invalid contribution bitmap')
    if len(bitmap) != 4 * (((len(rows) + 7) // 8 + 2) // 3):
        raise ValueError('invalid contribution bitmap length')
    try:
        bits = base64.b64decode(bitmap, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError('invalid contribution bitmap') from None
    if len(bits) != (len(rows) + 7) // 8 or (len(rows) % 8 and bits[-1] >> (len(rows) % 8)):
        raise ValueError('invalid contribution bitmap length')
    yes = [r['id'] for i, r in enumerate(rows) if bits[i // 8] & (1 << (i % 8))]
    no = [r['id'] for i, r in enumerate(rows) if not bits[i // 8] & (1 << (i % 8))]
    if len(yes) != accepted or len(no) != rejected:
        raise ValueError('contribution bitmap does not match counts')
    return yes, no
