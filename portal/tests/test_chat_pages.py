"""The chat page at /, built on the shared chat module, and the old addresses that now lead to it."""
from pathlib import Path

import pytest

from portal import auth, db

_STATIC = Path(__file__).resolve().parents[1] / "static"

# A representative iPhone Safari UA: phones used to be sent to /m.
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)


async def _auth_cookie() -> dict[str, str]:
    user = await db.create_user("chat@example.com")
    return {auth.SESSION_COOKIE: auth.sign_session(user.id)}


# --- the page at / ----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("ua", [IPHONE_UA, DESKTOP_UA])
async def test_signed_in_visitors_get_the_chat_page_on_any_device(client, ua):
    resp = await client.get("/", cookies=await _auth_cookie(), headers={"user-agent": ua}, follow_redirects=False)
    assert resp.status_code == 200
    body = resp.text
    assert "/static/chat/chat.js" in body and "/static/chat/conversations.js" in body
    assert "/ws/browser" in body and "resyncOnOnline: true" in body
    assert "voiceEntry" in body and "Scratchpad" in body
    assert "open-artifacts" in body and "files_request" in body


@pytest.mark.asyncio
async def test_signed_out_visitors_get_the_public_home_page(client):
    resp = await client.get("/", headers={"user-agent": IPHONE_UA}, follow_redirects=False)
    assert resp.status_code == 200
    assert "/static/chat/chat.js" not in resp.text


# --- the old addresses -------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/m", "/next"])
async def test_old_chat_addresses_lead_to_the_page(client, path):
    for cookies in (await _auth_cookie(), None):
        resp = await client.get(path, cookies=cookies, follow_redirects=False)
        assert resp.status_code in (302, 307)
        assert resp.headers["location"] == "/"


@pytest.mark.asyncio
async def test_manifest_starts_at_the_page(client):
    # Reachable without auth so add-to-homescreen works before the session cookie exists.
    resp = await client.get("/manifest.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data["display"] == "standalone"
    assert data["start_url"] == "/" and data["scope"] == "/"


# --- the shared chat folder --------------------------------------------------

@pytest.mark.asyncio
async def test_the_chat_folder_is_served_to_anyone_as_files_only(client):
    ok = await client.get("/static/chat/chat.js")
    assert ok.status_code == 200 and "createChat" in ok.text
    for name in ("shell.css", "artifacts.css", "artifacts.js"):
        assert (await client.get("/static/chat/" + name)).status_code == 200
    # no directory listing, and nothing outside the folder
    assert (await client.get("/static/chat/")).status_code == 404
    # httpx resolves "../" before it sends, so use an encoded slash to test the guard itself
    assert (await client.get("/static/chat/..%2findex.html")).status_code == 404
    assert (await client.get("/static/chat/%2e%2e/index.html")).status_code == 404
    assert (await client.get("/static/chat/missing.js")).status_code == 404


# --- static shell guards ------------------------------------------------------

def test_shell_disables_double_tap_zoom():
    # Bug #355(1): the first tap on a control did nothing because iOS Safari held it ~300ms
    # waiting for a double-tap-to-zoom. The fix opts tappable controls out of the gesture with
    # `touch-action: manipulation` instead of the OS-ignored `user-scalable=no` viewport flags.
    assert "touch-action: manipulation" in (_STATIC / "chat" / "shell.css").read_text()
    page = (_STATIC / "index.html").read_text()
    assert "user-scalable=no" not in page and "maximum-scale" not in page


def test_page_rebootstraps_when_the_agent_comes_online():
    # Bug #355(2) / #334: the browser's socket opens before the agent container has dialled in,
    # so the first requests go nowhere. The page turns on resyncOnOnline, and the module repeats
    # the bootstrap on the offline-to-online edge.
    assert "resyncOnOnline: true" in (_STATIC / "index.html").read_text()
    assert "offlineSinceBootstrap" in (_STATIC / "chat" / "chat.js").read_text()


# --- the voice page -----------------------------------------------------------

@pytest.mark.asyncio
async def test_voice_page_requires_auth(client):
    resp = await client.get("/m/voice")
    assert resp.status_code in (401, 302, 303, 307)


@pytest.mark.asyncio
async def test_voice_page_serves_shell_when_authed(client):
    resp = await client.get("/m/voice", cookies=await _auth_cookie())
    assert resp.status_code == 200
    assert "Curunir Voice" in resp.text
    assert "/voice/screen.js" in resp.text and "/ws/browser" in resp.text
    assert 'href="/"' in resp.text        # Back goes to the chat page


def test_scratch_discard_is_sent_once_and_before_the_chat_asks_for_its_history():
    """The portal binds a socket to the session of the last frame it carries, and holds back
    replies for any other session (#729). So the page's one scratch_discard must go out before
    the chat's own frames, and not again on every bootstrap."""
    page = (_STATIC / "index.html").read_text()
    on_open = page.split("onOpen:", 1)[1].split("});", 1)[0]
    assert on_open.index("discardScratch()") < on_open.index("chat.bootstrap()")
    assert "scratch-overlay" in on_open      # a reconnect must not drop a Scratchpad that is open
    on_socket_open = page.split("onSocketOpen:", 1)[1].split("\n", 1)[0]
    assert "discardScratch" not in on_socket_open
