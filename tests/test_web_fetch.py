import io
import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest
from pypdf import PdfWriter

from src.tools.web_fetch import exec_web_fetch


def _make_response(content=b"", content_type="text/html", status_code=200, location=None):
    resp = MagicMock(spec=httpx.Response)
    resp.headers = {"content-type": content_type}
    if location:
        resp.headers["location"] = location
    resp.is_redirect = location is not None
    resp.encoding = "utf-8"
    resp.status_code = status_code
    resp.raise_for_status = MagicMock()
    resp.iter_bytes = lambda: iter([content[i:i + 65536] for i in range(0, len(content), 65536)])
    return resp


def _fetch_patch(*responses):
    """Patch httpx.Client so each request is answered with the next response.

    The patch yields the client's ``stream`` mock; the ``Client`` mock is its ``.client_cls``.
    """
    cms = []
    for r in responses:
        cm = MagicMock()
        cm.__enter__.return_value = r
        cms.append(cm)
    return _ClientPatch(side_effect=cms)


class _ClientPatch:
    def __init__(self, side_effect):
        self.stream = MagicMock(side_effect=side_effect)
        self.client_cls = MagicMock()
        self.client_cls.return_value.__enter__.return_value.stream = self.stream
        self._patch = patch("src.tools.web_fetch.httpx.Client", self.client_cls)

    def __enter__(self):
        self._patch.start()
        return self.stream

    def __exit__(self, *exc):
        self._patch.stop()


@pytest.fixture(autouse=True)
def _public_dns():
    """Every host resolves to a public address unless a test says otherwise."""
    with patch("src.tools.web_fetch.socket.getaddrinfo",
               return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]) as m:
        yield m


def _build_pdf_bytes(pages_text):
    """Build a real PDF in-memory with the given list of page texts."""
    writer = PdfWriter()
    for txt in pages_text:
        # PdfWriter requires at least a blank page; we use add_blank_page and
        # rely on monkeypatching extract_text in tests where text matters.
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class TestHtmlPath:
    def test_html_returns_extracted_text(self, agent_config):
        html = b"<html><body><article><h1>Title</h1><p>Hello world body content here.</p></article></body></html>"
        resp = _make_response(content=html, content_type="text/html")
        with _fetch_patch(resp):
            result = exec_web_fetch({"url": "https://example.com/page"}, agent_config)
        assert "Hello world" in result or "Title" in result

    def test_html_trafilatura_returns_none(self, agent_config):
        resp = _make_response(content=b"<html></html>", content_type="text/html")
        with _fetch_patch(resp), \
             patch("src.tools.web_fetch.extract", return_value=None):
            result = exec_web_fetch({"url": "https://example.com/empty"}, agent_config)
        assert "Could not extract readable content" in result
        assert "https://example.com/empty" in result


class TestPdfPath:
    def test_pdf_content_type_extracts_text(self, agent_config):
        pdf_bytes = _build_pdf_bytes(["page one"])
        resp = _make_response(content=pdf_bytes, content_type="application/pdf")
        with _fetch_patch(resp), \
             patch("src.tools.web_fetch.extract") as mock_trafilatura, \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "Extracted PDF page text"
            mock_reader = MagicMock()
            mock_reader.is_encrypted = False
            mock_reader.pages = [mock_page]
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/doc.pdf"}, agent_config)

        assert "Extracted PDF page text" in result
        mock_trafilatura.assert_not_called()

    def test_pdf_magic_bytes_fallback(self, agent_config):
        pdf_bytes = b"%PDF-1.4\n" + b"x" * 100
        resp = _make_response(content=pdf_bytes, content_type="text/html")
        with _fetch_patch(resp), \
             patch("src.tools.web_fetch.extract") as mock_trafilatura, \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "From magic-byte PDF"
            mock_reader = MagicMock()
            mock_reader.is_encrypted = False
            mock_reader.pages = [mock_page]
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/mystery"}, agent_config)

        assert "From magic-byte PDF" in result
        mock_trafilatura.assert_not_called()

    def test_pdf_octet_stream_with_magic_bytes(self, agent_config):
        pdf_bytes = b"%PDF-1.4\n" + b"x" * 100
        resp = _make_response(content=pdf_bytes, content_type="application/octet-stream")
        with _fetch_patch(resp), \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "octet-stream pdf"
            mock_reader = MagicMock()
            mock_reader.is_encrypted = False
            mock_reader.pages = [mock_page]
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/binary"}, agent_config)

        assert "octet-stream pdf" in result

    def test_encrypted_pdf(self, agent_config):
        pdf_bytes = b"%PDF-1.4\n"
        resp = _make_response(content=pdf_bytes, content_type="application/pdf")
        with _fetch_patch(resp), \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_reader = MagicMock()
            mock_reader.is_encrypted = True
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/locked.pdf"}, agent_config)

        assert "encrypted PDF" in result
        assert "https://example.com/locked.pdf" in result

    def test_scanned_pdf_empty_text(self, agent_config):
        pdf_bytes = b"%PDF-1.4\n"
        resp = _make_response(content=pdf_bytes, content_type="application/pdf")
        with _fetch_patch(resp), \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = "   "
            mock_reader = MagicMock()
            mock_reader.is_encrypted = False
            mock_reader.pages = [mock_page]
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/scan.pdf"}, agent_config)

        assert "scanned" in result.lower() or "image-based" in result.lower()
        assert "https://example.com/scan.pdf" in result

    def test_malformed_pdf(self, agent_config):
        pdf_bytes = b"%PDF-1.4\nbroken garbage"
        resp = _make_response(content=pdf_bytes, content_type="application/pdf")
        from pypdf.errors import PdfReadError
        with _fetch_patch(resp), \
             patch("pypdf.PdfReader", side_effect=PdfReadError("bad pdf")):
            result = exec_web_fetch({"url": "https://example.com/bad.pdf"}, agent_config)

        assert "Error parsing PDF" in result
        assert "https://example.com/bad.pdf" in result

    def test_pdf_truncation(self, agent_config):
        from src.tools import web_fetch
        pdf_bytes = b"%PDF-1.4\n"
        resp = _make_response(content=pdf_bytes, content_type="application/pdf")
        big_text = "A" * (web_fetch._MAX_CONTENT_CHARS + 10_000)
        with _fetch_patch(resp), \
             patch("pypdf.PdfReader") as mock_reader_cls:
            mock_page = MagicMock()
            mock_page.extract_text.return_value = big_text
            mock_reader = MagicMock()
            mock_reader.is_encrypted = False
            mock_reader.pages = [mock_page]
            mock_reader_cls.return_value = mock_reader

            result = exec_web_fetch({"url": "https://example.com/huge.pdf"}, agent_config)

        assert "truncated" in result
        assert len(result) < len(big_text)


class TestErrors:
    def test_missing_url(self, agent_config):
        result = exec_web_fetch({}, agent_config)
        assert "url" in result.lower()

    def test_http_error(self, agent_config):
        with _ClientPatch(side_effect=httpx.HTTPError("boom")):
            result = exec_web_fetch({"url": "https://example.com/bad"}, agent_config)
        assert "Error fetching" in result
        assert "https://example.com/bad" in result


class TestInternalAddresses:
    @pytest.mark.parametrize("addr", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
    def test_non_public_address_is_refused(self, agent_config, _public_dns, addr):
        _public_dns.return_value = [(2, 1, 6, "", (addr, 0))]
        with _ClientPatch(side_effect=[]) as stream:
            result = exec_web_fetch({"url": "http://internal.example/x"}, agent_config)
        assert "non-public address" in result
        stream.assert_not_called()

    def test_redirect_to_private_address_is_refused(self, agent_config, _public_dns):
        _public_dns.side_effect = [
            [(2, 1, 6, "", ("93.184.216.34", 0))],
            [(2, 1, 6, "", ("127.0.0.1", 0))],
        ]
        hop = _make_response(status_code=302, location="http://localhost:8765/")
        with _fetch_patch(hop) as stream:
            result = exec_web_fetch({"url": "https://example.com/go"}, agent_config)
        assert "non-public address" in result
        assert stream.call_count == 1

    def test_public_redirect_is_followed(self, agent_config):
        hop = _make_response(status_code=302, location="/final")
        page = _make_response(content=b"<html><body><article><p>Landed here, with enough text.</p></article></body></html>")
        with _fetch_patch(hop, page) as stream:
            result = exec_web_fetch({"url": "https://example.com/go"}, agent_config)
        assert "Landed" in result
        assert stream.call_args.kwargs["headers"]["Host"] == "example.com"
        assert stream.call_args.args[1] == "https://93.184.216.34/final"

    def test_redirect_loop_stops(self, agent_config):
        hops = [_make_response(status_code=302, location="/again") for _ in range(10)]
        with _fetch_patch(*hops):
            result = exec_web_fetch({"url": "https://example.com/go"}, agent_config)
        assert "too many redirects" in result


class TestConnectionPinning:
    def test_request_goes_to_the_checked_address(self, agent_config):
        page = _make_response(content=b"<html><body><article><p>Pinned page, with enough text.</p></article></body></html>")
        with _fetch_patch(page) as stream:
            exec_web_fetch({"url": "https://example.com:8443/p?q=1"}, agent_config)
        assert stream.call_args.args[1] == "https://93.184.216.34:8443/p?q=1"
        assert stream.call_args.kwargs["headers"]["Host"] == "example.com:8443"
        assert stream.call_args.kwargs["extensions"] == {"sni_hostname": "example.com"}

    def test_idn_host_builds_a_real_request(self, agent_config):
        page = _make_response(content=b"<html><body><article><p>Idn page, with enough text.</p></article></body></html>")
        with _fetch_patch(page) as stream:
            exec_web_fetch({"url": "https://m\u00fcnchen.de:8443/p"}, agent_config)
        kwargs = stream.call_args.kwargs
        request = httpx.Request("GET", stream.call_args.args[1], headers=kwargs["headers"],
                                extensions=kwargs["extensions"])
        assert request.headers["host"] == "xn--mnchen-3ya.de:8443"
        assert request.extensions["sni_hostname"] == "xn--mnchen-3ya.de"

    def test_ipv6_address_is_bracketed(self, agent_config, _public_dns):
        _public_dns.return_value = [(10, 1, 6, "", ("2606:2800:220:1::1", 0, 0, 0))]
        page = _make_response(content=b"<html><body><article><p>Pinned page, with enough text.</p></article></body></html>")
        with _fetch_patch(page) as stream:
            exec_web_fetch({"url": "https://example.com/p"}, agent_config)
        assert stream.call_args.args[1] == "https://[2606:2800:220:1::1]/p"

    def test_proxy_environment_is_ignored(self, agent_config):
        page = _make_response(content=b"<html><body><article><p>Direct page, with enough text.</p></article></body></html>")
        patcher = _fetch_patch(page)
        with patcher:
            exec_web_fetch({"url": "https://example.com/p"}, agent_config)
        assert patcher.client_cls.call_args.kwargs["trust_env"] is False


class TestDeadline:
    def test_slow_body_is_cut_off(self, agent_config):
        from src.tools import web_fetch
        page = _make_response(content=b"a" * 200_000)  # several chunks
        with _fetch_patch(page), patch("src.tools.web_fetch.time.monotonic",
                                       side_effect=[0, web_fetch._DEADLINE + 1, web_fetch._DEADLINE + 2]):
            result = exec_web_fetch({"url": "https://example.com/slow"}, agent_config)
        assert "took longer than" in result


class TestEncoding:
    def test_non_text_charset_does_not_raise(self, agent_config):
        page = _make_response(content=b"<html><body><article><p>Readable body text here.</p></article></body></html>")
        page.encoding = "zlib_codec"
        with _fetch_patch(page):
            result = exec_web_fetch({"url": "https://example.com/z"}, agent_config)
        assert "Readable" in result


class TestSizeCap:
    def test_body_over_cap_is_refused(self, agent_config):
        from src.tools import web_fetch
        big = _make_response(content=b"a" * (web_fetch._MAX_BYTES + 1))
        with _fetch_patch(big):
            result = exec_web_fetch({"url": "https://example.com/big"}, agent_config)
        assert "larger than" in result


class TestUrlValidation:
    def test_oversized_dns_label_does_not_raise(self, agent_config):
        # A single DNS label longer than 63 bytes makes the stdlib IDNA codec
        # raise UnicodeError("label too long") when httpx encodes the host.
        # This reproduces the production crash; web_fetch must return a string.
        label = "nippon-life-insurance-company-enters-into-strategic-partnership-with-blackstone"
        url = f"https://www.{label}/"
        result = exec_web_fetch({"url": url}, agent_config)
        assert isinstance(result, str)
        assert "not a valid URL" in result or "Error" in result
        assert url in result

    def test_oversized_label_reaches_httpx_still_handled(self, agent_config):
        # Even if pre-flight validation were bypassed, a UnicodeError raised
        # from httpx must be caught and returned, never propagated.
        url = "https://example.com/ok"
        with _ClientPatch(side_effect=UnicodeError("label too long")):
            result = exec_web_fetch({"url": url}, agent_config)
        assert "Error fetching" in result
        assert url in result

    def test_non_http_scheme_rejected(self, agent_config):
        result = exec_web_fetch({"url": "ftp://example.com/file"}, agent_config)
        assert "not a valid URL" in result
        assert "ftp://example.com/file" in result

    def test_missing_host_rejected(self, agent_config):
        result = exec_web_fetch({"url": "https:///path-only"}, agent_config)
        assert "not a valid URL" in result

    def test_invalid_url_value_error_handled(self, agent_config):
        url = "https://example.com/ok"
        with _ClientPatch(side_effect=httpx.InvalidURL("bad url")):
            result = exec_web_fetch({"url": url}, agent_config)
        assert "Error fetching" in result
        assert url in result


class TestTrafilaturaLogging:
    def test_trafilatura_warnings_suppressed(self):
        """trafilatura's WARNING-level chatter (e.g. 'missing link attribute'
        on IRS tax-code pages) must not reach the agent log; ERRORs still do."""
        tlog = logging.getLogger("trafilatura")
        assert not tlog.isEnabledFor(logging.WARNING)
        assert tlog.isEnabledFor(logging.ERROR)
