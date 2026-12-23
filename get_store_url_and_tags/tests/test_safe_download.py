"""The photo download: https only, public addresses only, images only, limited size."""

import email.message
import io
import socket
import urllib.request
from unittest.mock import patch

import pytest

from get_store_url_and_tags.enrichment import safe_download
from get_store_url_and_tags.enrichment.photos import PhotoFetcher
from get_store_url_and_tags.enrichment.safe_download import PhotoRefused

URL = "https://img.example.com/a.jpg"


class _Response(io.BytesIO):
    def __init__(self, body: bytes, content_type: str, status: int = 200, location: str = ""):
        super().__init__(body)
        self.code = self.status = status
        self.msg = "OK"
        self.headers = email.message.Message()
        self.headers["Content-Type"] = content_type
        if location:
            self.headers["Location"] = location

    def info(self):
        return self.headers


def _serve(*responses):
    """Answer the https requests of the real opener with `responses`, without a network."""
    queue = list(responses)
    asked: list[str] = []

    def https_open(self, req):
        asked.append(req.full_url)
        return queue.pop(0)

    return asked, patch.object(safe_download._HTTPSHandler, "https_open", https_open)


def _download(url: str = URL) -> bytes:
    return safe_download.download(urllib.request.Request(url), 5)


def test_an_image_is_returned() -> None:
    _, served = _serve(_Response(b"jpeg", "image/jpeg"))
    with served:
        assert _download() == b"jpeg"


@pytest.mark.parametrize(
    "url", ["http://img.example.com/a.jpg", "file:///etc/passwd", "data:image/png;base64,AA=="]
)
def test_a_link_that_is_not_https_is_not_opened(url: str) -> None:
    asked, served = _serve()
    with served, pytest.raises(PhotoRefused):
        _download(url)
    assert asked == []


@pytest.mark.parametrize("target", ["http://img.example.com/b.jpg", "ftp://img.example.com/b"])
def test_a_redirect_away_from_https_is_refused(target: str) -> None:
    asked, served = _serve(_Response(b"", "text/html", 302, target))
    with served, pytest.raises(PhotoRefused):
        _download()
    assert asked == [URL]


def test_a_redirect_to_a_private_address_is_refused() -> None:
    def resolve(host, port, **kwargs):
        ip = "127.0.0.1" if host == "inner.example.com" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    real_open = safe_download._HTTPSHandler.https_open

    def https_open(self, req):
        if req.host == "img.example.com":
            return _Response(b"", "text/html", 302, "https://inner.example.com/x")
        return real_open(self, req)

    with (
        patch.object(safe_download._HTTPSHandler, "https_open", https_open),
        patch("socket.getaddrinfo", resolve),
        patch("socket.create_connection", side_effect=AssertionError("connected")),
        pytest.raises(PhotoRefused, match="private or local"),
    ):
        _download()


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "224.0.0.1",
        "::1",
        "fe80::1%eth0",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a00:5",
    ],
)
def test_private_and_local_addresses(address: str) -> None:
    assert not safe_download.is_public_address(address)


def test_public_addresses() -> None:
    assert safe_download.is_public_address("93.184.216.34")
    assert safe_download.is_public_address("2606:2800:220:1:248:1893:25c8:1946")


@pytest.mark.parametrize("url", ["https://localhost/a.jpg", "https://[::1]/a.jpg"])
def test_a_local_link_is_refused_at_connect(url: str) -> None:
    with (
        patch("socket.create_connection", side_effect=AssertionError("connected")),
        pytest.raises(PhotoRefused, match="private or local"),
    ):
        _download(url)


def test_a_wrong_content_type_is_refused() -> None:
    _, served = _serve(_Response(b"<html>", "text/html"))
    with served, pytest.raises(PhotoRefused, match="not an image"):
        _download()


def test_a_large_answer_is_refused(monkeypatch) -> None:
    body = _Response(b"x" * 100, "image/png")
    with pytest.raises(PhotoRefused, match="larger than"):
        safe_download.read_photo(body, limit=10)
    assert body.tell() == 11  # the rest is not read
    assert safe_download.read_photo(_Response(b"x" * 10, "image/png"), limit=10) == b"x" * 10


def test_the_fetcher_counts_refusals_and_skips_a_cached_bad_link(tmp_path) -> None:
    def opener(req, timeout):
        raise PhotoRefused("not an image (text/html)")

    fetcher = PhotoFetcher(tmp_path, "UA", opener=opener)
    old = "http://img.example.com/old.jpg"
    fetcher._cache_path(old).write_bytes(b"cached")
    assert fetcher(old) is None
    assert fetcher(URL) is None
    assert (fetcher.refused, fetcher.downloads, fetcher.cache_hits) == (2, 0, 0)
