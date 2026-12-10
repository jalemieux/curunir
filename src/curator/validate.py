"""Rules a proposed shared fact must pass before it is stored."""

import ipaddress
import re
import unicodedata

MAX_CHARS = 200
MAX_FILE_BYTES = 8 * 1024   # the published file; the prompt reader stops at the same size

_URL = re.compile(
    r"(?i)(?:[a-z][a-z0-9+.-]*://|\bwww\.|\b[a-z0-9-]+\.(?:com|net|org|io|dev|app|co|ai|me|ly|xyz|info|edu|gov)\b)"
)
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_PHONE = re.compile(r"(?:\+?\d[\s().-]?){7,}")
_KEY_PREFIX = re.compile(r"\b(?:sk-|pk-|ghp_|gho_|xox[abp]-|AKIA|AIza)", re.I)
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_\-+/=]{20,}\b")
_IPV4 = re.compile(r"(?<!\d)(?<!\d\.)\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)")
_IPV6 = re.compile(r"[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*")
# Text that could pass for the prompt's own structure or a speaker label.
DELIMITERS = re.compile(r"[<>`]|\[\[|\]\]|---|###|===|\{\{|\}\}")
ROLE = re.compile(r"(?i)\b(?:system|assistant|user|human|developer|tool)\s*:")
# Classes refused by default: credentials, health, money, children, other people.
# A word list is a first filter only; the user confirms every entry.
_SENSITIVE = re.compile(
    r"(?i)\b(?:password|passcode|pin code|secret|token|api key|private key|ssn|social security|"
    r"passport|credit card|debit card|iban|account number|routing number|"
    r"diagnos\w*|medication|prescription|therapy|therapist|cancer|diabet\w*|pregnan\w*|"
    r"depress\w*|salary|income|debt|mortgage|loan|net worth|bank|"
    r"child|children|kid|kids|son|daughter|baby|toddler|"
    r"wife|husband|girlfriend|boyfriend|partner|mother|father|brother|sister|"
    r"home address|lives at)\b"
)


def normalise(text: str) -> str:
    """Compatibility forms folded to plain ones (fullwidth ``＜`` becomes ``<``); every rule runs on this."""
    return unicodedata.normalize("NFKC", text)


def _has_ip_address(text: str) -> bool:
    for token in (*_IPV4.findall(text), *_IPV6.findall(text)):
        try:
            ipaddress.ip_address(token.rstrip("."))
        except ValueError:
            continue
        return True
    return False


def validate(text: str) -> str | None:
    """Why ``text`` may not be proposed, or None when it may."""
    if not text or not text.strip():
        return "the text is empty"
    if len(text) > MAX_CHARS:
        return f"the text is longer than {MAX_CHARS} characters"
    text = normalise(text)
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp", "Cn") for c in text):
        return "the text must be plain text on one line"
    if _URL.search(text):
        return "the text may not contain a URL or domain"
    if _has_ip_address(text):
        return "the text may not contain an IP address"
    if _EMAIL.search(text):
        return "the text may not contain an email address"
    if _PHONE.search(text):
        return "the text may not contain a phone number"
    if _KEY_PREFIX.search(text) or any(
        any(c.isdigit() for c in t) and any(c.isalpha() for c in t)
        for t in _LONG_TOKEN.findall(text)
    ):
        return "the text may not contain a key or token"
    if DELIMITERS.search(text) or ROLE.search(text):
        return "the text may not imitate prompt delimiters or role markers"
    if _SENSITIVE.search(text):
        return "the text touches a class that is not shared by default (credentials, health, money, children, other people)"
    return None


def neutralise(line: str) -> str:
    """``line`` with anything that could pass for prompt structure or a speaker label removed.

    The same two patterns ``validate`` refuses, so what a reader strips and what
    the curator rejects cannot drift apart.
    """
    line = normalise(line)
    return ROLE.sub(lambda m: m.group(0).rstrip(": \t") + " -", DELIMITERS.sub(" ", line))
