import pytest

from portal.net import client_ip
from portal.sign_in import _rate_buckets


class _Req:
    def __init__(self, xff=None, host="198.51.100.9"):
        self.headers = {"x-forwarded-for": xff} if xff is not None else {}
        self.client = type("C", (), {"host": host})() if host else None


def test_the_last_value_is_the_proxys_not_the_callers():
    assert client_ip(_Req("1.2.3.4, 203.0.113.5")) == "203.0.113.5"
    assert client_ip(_Req("203.0.113.5")) == "203.0.113.5"


def test_without_the_header_the_peer_address_is_used():
    assert client_ip(_Req(None)) == "198.51.100.9"
    assert client_ip(_Req(None, host=None)) == "unknown"


def test_a_badly_shaped_value_becomes_unknown():
    assert client_ip(_Req("203.0.113.5, <script>")) == "unknown"


def test_more_proxies_take_the_value_from_further_in(monkeypatch):
    monkeypatch.setattr("portal.net.settings.trusted_proxy_hops", 2)
    assert client_ip(_Req("9.9.9.9, 203.0.113.5, 10.0.0.1")) == "203.0.113.5"
    assert client_ip(_Req("10.0.0.1")) == "10.0.0.1"     # fewer values than proxies: the first


@pytest.mark.asyncio
async def test_a_caller_cannot_dodge_the_limit_by_changing_the_first_value(client, monkeypatch):
    _rate_buckets.clear()
    monkeypatch.setattr("portal.sign_in.settings.rate_limit_per_min", 2)
    codes = []
    for i in range(3):
        r = await client.post("/sign-in/request", data={"email": "x@example.com"},
                              headers={"X-Forwarded-For": f"1.1.1.{i}, 203.0.113.50"})
        codes.append(r.status_code)
    assert codes == [200, 200, 429]
    _rate_buckets.clear()
