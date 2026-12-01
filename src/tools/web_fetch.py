# src/tools/web_fetch.py
import io
import ipaddress
import logging
import socket
import time
from urllib.parse import urljoin, urlsplit

import httpx
import pypdf
from pypdf.errors import PdfReadError
from trafilatura import extract

from src.config import AgentConfig

logger = logging.getLogger(__name__)

# trafilatura logs one WARNING per unresolved anchor ("missing link attribute")
# while extracting list-heavy pages (e.g. IRS tax-code sections), drowning the
# agent's own log signal. Quiet its chatter; genuine ERRORs still surface.
logging.getLogger("trafilatura").setLevel(logging.ERROR)

_MAX_CONTENT_CHARS = 20_000  # ~5k tokens
_TIMEOUT = 30
_DEADLINE = 60  # seconds for the whole fetch, redirects included
_PDF_MAGIC = b"%PDF-"
_MAX_BYTES = 5 * 1024 * 1024
_MAX_REDIRECTS = 5
_MAX_DNS_LABEL = 63  # bytes; the IDNA codec raises "label too long" past this


def _validate_url(url: str) -> str | None:
    """Return an error string if the URL is structurally unfetchable, else None.

    Catches hallucinated/malformed URLs (e.g. a hostname whose dot-separated
    label exceeds 63 bytes) before httpx encodes the host as IDNA and raises a
    bare UnicodeError("label too long").
    """
    try:
        parts = urlsplit(url)
    except ValueError as e:
        return f"Error: {url} is not a valid URL ({e})"

    if parts.scheme not in ("http", "https"):
        return f"Error: {url} is not a valid URL (scheme must be http or https)"

    try:
        host = parts.hostname
    except ValueError as e:
        return f"Error: {url} is not a valid URL ({e})"
    if not host:
        return f"Error: {url} is not a valid URL (missing host)"

    for label in host.split("."):
        if len(label.encode("utf-8")) > _MAX_DNS_LABEL:
            return (
                f"Error: {url} is not a valid URL "
                f"(hostname label exceeds {_MAX_DNS_LABEL} characters)"
            )

    return None


def _resolve_public(url: str) -> tuple[str | None, str | None]:
    """Resolve the host and return ``(error, address)``.

    Refuses loopback, private, link-local and reserved addresses (the local
    console, a peer container, cloud metadata) unless every address the host
    resolves to is public. The returned address is the one to connect to, so
    the name is not resolved a second time.
    """
    host = urlsplit(url).hostname
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError) as e:
        return f"Error fetching {url}: cannot resolve {host} ({e})", None
    for info in infos:
        addr = info[4][0].split("%")[0]
        if not ipaddress.ip_address(addr).is_global:
            return f"Error: {url} points to a non-public address; refusing to fetch it.", None
    return None, infos[0][4][0].split("%")[0]


def _pin(url: str, addr: str) -> str:
    """``url`` with its host replaced by ``addr``."""
    parts = urlsplit(url)
    host = f"[{addr}]" if ":" in addr else addr
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return parts._replace(netloc=netloc).geturl()


def _fetch(url: str) -> tuple[str, bytes, str] | str:
    """GET ``url``, checking every redirect hop, and return (content-type, body, encoding).

    Returns an error string instead when a hop is refused or the body passes
    ``_MAX_BYTES``.
    """
    deadline = time.monotonic() + _DEADLINE
    # trust_env=False: an HTTP_PROXY would connect somewhere the address check never saw.
    with httpx.Client(timeout=_TIMEOUT, follow_redirects=False, trust_env=False) as client:
        for _ in range(_MAX_REDIRECTS + 1):
            error = _validate_url(url)
            addr = None
            if not error:
                error, addr = _resolve_public(url)
            if error:
                return error
            parts = urlsplit(url)
            name = parts.hostname.encode("idna").decode()  # httpx headers are ASCII
            host_header = f"[{name}]" if ":" in name else name
            if parts.port is not None:
                host_header += f":{parts.port}"
            # Connect to the address that was checked; keep the name for Host and TLS.
            with client.stream(
                "GET", _pin(url, addr),
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; research-agent/1.0)",
                    "Host": host_header,
                },
                extensions={"sni_hostname": name},
            ) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        return f"Error fetching {url}: redirect without a Location header"
                    url = urljoin(url, location)
                    continue
                resp.raise_for_status()
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > _MAX_BYTES:
                        return f"Error: {url} is larger than {_MAX_BYTES // 1024 // 1024} MB; refusing to read it."
                    if time.monotonic() > deadline:
                        return f"Error fetching {url}: took longer than {_DEADLINE} s"
                return resp.headers.get("content-type", "").lower(), bytes(body), resp.encoding
    return f"Error fetching {url}: too many redirects"


def exec_web_fetch(args: dict, config: AgentConfig) -> str:
    """Fetch a URL and return extracted text content (HTML or PDF)."""
    url = args.get("url", "")
    if not url:
        return "Error: 'url' is required"

    try:
        fetched = _fetch(url)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, ValueError) as e:
        return f"Error fetching {url}: {e}"
    if isinstance(fetched, str):
        return fetched
    content_type, content, encoding = fetched

    if "pdf" in content_type or content[:5] == _PDF_MAGIC:
        return _extract_pdf_text(content, url)

    try:
        html = content.decode(encoding, errors="replace")
    except LookupError:  # a header can name a codec that is not a text encoding
        html = content.decode("utf-8", errors="replace")
    text = extract(html, include_links=True, include_tables=True)
    if not text:
        return f"Could not extract readable content from {url}"

    if len(text) > _MAX_CONTENT_CHARS:
        text = text[:_MAX_CONTENT_CHARS] + f"\n\n... truncated ({len(text)} chars total)"

    return text


def _extract_pdf_text(content: bytes, url: str) -> str:
    """Extract plain text from PDF bytes via pypdf."""
    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
    except PdfReadError as e:
        return f"Error parsing PDF at {url}: {e}"
    except Exception as e:
        return f"Error parsing PDF at {url}: {e}"

    if reader.is_encrypted:
        return f"Error: {url} is an encrypted PDF; cannot extract text."

    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception as e:
            logger.warning("pypdf page extract failed for %s: %s", url, e)

    text = "\n\n".join(p for p in pages if p).strip()
    if not text:
        return (
            f"Could not extract text from PDF at {url} "
            "(likely scanned/image-based; OCR not supported)."
        )

    page_count = len(reader.pages)
    original_len = len(text)
    if original_len > _MAX_CONTENT_CHARS:
        text = text[:_MAX_CONTENT_CHARS] + f"\n\n... truncated ({original_len} chars total)"

    logger.info(
        "web_fetch extracted PDF: url=%s pages=%d chars=%d",
        url, page_count, original_len,
    )
    return text
