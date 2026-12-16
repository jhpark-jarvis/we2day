"""Shared subscription checks and transport without importing the HTTP app."""

import base64
import re
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ENDPOINT = re.compile(
    r"https://(?:web\.push\.apple\.com/[A-Za-z0-9_/-]+"
    r"|fcm\.googleapis\.com/(?:fcm/send|wp)/[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)?"
    r"|updates\.push\.services\.mozilla\.com/wpush/v2/[A-Za-z0-9_-]+)"
)


def decode_key(value: str, size: int) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid_key")
    data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(data) != size:
        raise ValueError("invalid_key")
    return data


def validate_endpoint(value: str) -> str:
    if len(value) > 2048 or not ENDPOINT.fullmatch(value):
        raise ValueError("invalid_endpoint")
    return value


def push_configuration(settings):
    if not settings.push_enabled or not settings.push_private_key or not settings.push_subject:
        return None
    try:
        subject = settings.push_subject
        parts = urlsplit(subject)
        if not (
            (parts.scheme == "mailto" and "@" in parts.path and not parts.netloc)
            or (parts.scheme == "https" and parts.hostname and parts.hostname != "localhost")
        ) or any(ord(c) < 33 for c in subject):
            return None
        raw = decode_key(settings.push_private_key, 32)
        key = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
        public = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return key, base64.urlsafe_b64encode(public).rstrip(b"=").decode(), subject
    except ValueError:
        return None


class RestrictedSession:
    """Never follow redirects, proxies, or retain/reflect a provider response body."""

    def post(self, url, **kwargs):
        import requests

        validate_endpoint(url)
        kwargs.pop("timeout", None)
        with requests.Session() as session:
            session.trust_env = False
            with session.post(
                url, **kwargs, timeout=(2, 4), allow_redirects=False, stream=True
            ) as response:
                result = requests.Response()
                result.status_code = response.status_code
                result._content = b""
                return result
