"""Compare declared SDK base URLs without copying URLs into audit receipts."""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit, urlunsplit


def endpoint_fingerprint(value: object) -> str:
    """Fingerprint client configuration, not DNS, routing, or a network peer."""
    invalid = "Endpoint must be an absolute HTTP(S) base URL without credentials, query, or fragment"
    if (not isinstance(value, str) or not value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or "\\" in value or "?" in value or "#" in value):
        raise ValueError(invalid)
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.netloc.endswith(":")):
            raise ValueError(invalid)
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port
    except (ValueError, UnicodeError):
        raise ValueError(invalid) from None
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        host += f":{port}"
    path = parsed.path or "/"
    if not path.endswith("/"):
        path += "/"
    canonical = urlunsplit((parsed.scheme, host, path, "", ""))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
