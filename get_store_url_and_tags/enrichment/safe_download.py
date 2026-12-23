"""Download a photo URL that came from a store page, and nothing else.

Only https, only public addresses (also after a redirect), only images, and at most
`MAX_PHOTO_BYTES`.
"""

import http.client
import ipaddress
import socket
import urllib.request

from ..utils.urls import is_https_url

MAX_PHOTO_BYTES = 10 * 1024 * 1024
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class PhotoRefused(Exception):
    """The URL or the answer is not an acceptable photo."""


def check_url(url: str) -> None:
    if not is_https_url(url):
        raise PhotoRefused("not an https link")


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def _connect(address, timeout=None, source_address=None) -> socket.socket:
    """socket.create_connection that connects only to the addresses it has checked, so a
    name cannot resolve to a public address for the check and a private one for the call."""
    host, port = address
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in found]
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise PhotoRefused(f"{host} is a private or local address")
    error: OSError | None = None
    for ip in addresses:
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as exc:
            error = exc
    raise error or OSError(f"no address for {host}")


class _Connection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect  # TLS still checks the certificate of the name


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Connection, req)


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    # Built by hand: no file:, ftp: or data: handler, and no proxy, which would resolve the
    # name itself and so skip the address check.
    opener = urllib.request.OpenerDirector()
    for handler in (
        _HTTPSHandler(),
        _RedirectHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener


def read_photo(response, limit: int = MAX_PHOTO_BYTES) -> bytes:
    content_type = response.headers.get_content_type()
    if not content_type.startswith("image/"):
        raise PhotoRefused(f"not an image ({content_type})")
    data = response.read(limit + 1)
    if len(data) > limit:
        raise PhotoRefused(f"larger than {limit} bytes")
    return data


def download(request: urllib.request.Request, timeout: float) -> bytes:
    check_url(request.full_url)
    with _opener().open(request, timeout=timeout) as response:
        return read_photo(response)
