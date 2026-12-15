"""GitHub webhook signature check.

The MAC is computed over the raw request body bytes. Callers must not parse
JSON before this returns true.
"""
import hashlib
import hmac


def verify_signature(raw_body, header, secret):
    """Return True only when header is sha256=HMAC(secret, raw_body).

    Comparison uses hmac.compare_digest. A missing or malformed header is False
    and does not raise.
    """
    if not isinstance(raw_body, (bytes, bytearray)):
        raise TypeError('raw_body must be bytes')
    if not isinstance(secret, str) or secret == '':
        return False
    mac = hmac.new(secret.encode('utf-8'), bytes(raw_body), hashlib.sha256).hexdigest()
    presented = ''
    if isinstance(header, str) and header.startswith('sha256='):
        presented = header[len('sha256='):].strip().lower()
    if len(presented) != len(mac):
        return False
    return hmac.compare_digest(presented, mac)
