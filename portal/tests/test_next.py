"""/next: the chat page on the shared module, and the /static/chat mount it loads from."""
import pytest

from portal import auth, db


async def _auth_cookie() -> dict[str, str]:
    user = await db.create_user("next@example.com")
    return {auth.SESSION_COOKIE: auth.sign_session(user.id)}


@pytest.mark.asyncio
async def test_next_requires_sign_in(client):
    assert (await client.get("/next")).status_code == 401


@pytest.mark.asyncio
async def test_next_serves_the_page_and_loads_the_shared_module(client):
    resp = await client.get("/next", cookies=await _auth_cookie())
    assert resp.status_code == 200
    body = resp.text
    assert "/static/chat/chat.js" in body and "/static/chat/conversations.js" in body
    assert "/ws/browser" in body and "resyncOnOnline: true" in body


@pytest.mark.asyncio
async def test_the_chat_folder_is_served_to_anyone_as_files_only(client):
    ok = await client.get("/static/chat/chat.js")
    assert ok.status_code == 200 and "createChat" in ok.text
    assert (await client.get("/static/chat/shell.css")).status_code == 200
    # no directory listing, and nothing outside the folder
    assert (await client.get("/static/chat/")).status_code == 404
    # httpx resolves "../" before it sends, so use an encoded slash to test the guard itself
    assert (await client.get("/static/chat/..%2findex.html")).status_code == 404
    assert (await client.get("/static/chat/%2e%2e/index.html")).status_code == 404
    assert (await client.get("/static/chat/missing.js")).status_code == 404
