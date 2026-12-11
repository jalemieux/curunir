"""Tests for the local web console channel (src/channels/local_web.py).

Covers the read-only REST endpoints, the loopback/token auth gate on
/ws/browser, the chat bridge into the agent queues, and send() delivery.
"""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from src.channels.base import IncomingMessage, OutgoingMessage
from src.channels.local_web import LocalWebChannel
from src.config import AgentConfig
from src.crm import db as crm_db
from src.crm import engine as crm_engine
from src.portfolio import db as pdb
from src.portfolio import engine
from src.schedule_store import db as sdb
from src.schedule_store import engine as sengine
from src.usage_store import UsageRecord, UsageStore


GOOD_ORIGIN = {"Origin": "http://localhost:8766"}
TOKEN = "test-token-123"


@pytest.fixture
def config(tmp_path):
    ctx = tmp_path / "context"
    (ctx / "memory").mkdir(parents=True)
    cfg = AgentConfig(
        identity_file=ctx / "identity.md",
        context_dir=ctx,
        usage_db=ctx / "usage.db",
        schedules_db=ctx / "schedules.db",
        portfolio_db=str(ctx / "memory" / "portfolio.db"),
        crm_db=str(ctx / "memory" / "crm.db"),
    )
    # Seed a bit of each store so the REST endpoints have data to return.
    store = UsageStore(cfg.usage_db)
    store.record(UsageRecord(
        ts=datetime.now(timezone.utc), session_id="cli", model="m",
        prompt_tokens=10, completion_tokens=2, cost_usd=0.1, elapsed_sec=1.0,
    ))
    store.close()
    pdb.init_db(cfg.portfolio_db)
    engine.add_asset(cfg.portfolio_db, {"class": "cash", "label": "Bank", "value": 100})
    crm_db.init_db(cfg.crm_db)
    crm_engine.add_lead(cfg.crm_db, {"name": "Jane", "email": "jane@x.com",
                                     "source": "beta-signup"})
    sdb.init_db(str(cfg.schedules_db))
    sengine.create(
        str(cfg.schedules_db),
        {"id": "t", "cron": "0 7 * * *", "prompt": "p", "enabled": True},
    )
    (ctx / "memory" / "profile.md").write_text("# Profile")
    return cfg


@pytest.fixture
def channel(config):
    return LocalWebChannel(
        in_queue=asyncio.Queue(),
        config=config,
        pairing_token=TOKEN,
        cancel_session=MagicMock(return_value=True),
    )


@pytest.fixture
def client(channel):
    return TestClient(channel.app)


# --- REST endpoints --------------------------------------------------------


def test_root_serves_spa(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_spa_assets_are_served(client):
    """Every local js/css asset the SPA references must be fetchable.

    Regression: the chat module was extracted into chat.js/chat.css/
    connection.js, but index.html referenced them with ``./`` paths that
    resolve to ``/chat.js`` while StaticFiles is mounted at ``/static`` —
    so every module 404'd and the chat pane rendered blank.
    """
    import re
    from urllib.parse import urljoin

    html = client.get("/").text
    refs = re.findall(r'["\']([^"\']+\.(?:js|css))["\']', html)
    local = [r for r in refs if not r.startswith("http")]
    assert local, "expected the SPA to reference local js/css assets"
    for ref in local:
        url = urljoin("/", ref)
        assert client.get(url).status_code == 200, f"{ref} -> {url} 404'd"


def test_api_usage(client):
    r = client.get("/api/usage", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    body = r.json()
    assert body["rows"][0]["calls"] == 1


def _portfolio_client(config):
    """A client whose persona owns the portfolio module (balance-sheet)."""
    config.skill_allowlist = ["balance-sheet"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    return TestClient(ch.app)


def test_api_portfolio(config):
    client = _portfolio_client(config)
    r = client.get("/api/portfolio", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["networth"]["assets"] == 100


def test_api_portfolio_404_when_module_disabled(config):
    # Marketing-style allowlist: no balance-sheet → module off → 404.
    config.skill_allowlist = ["crm", "research"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get(
        "/api/portfolio", headers={"X-Curunir-Token": TOKEN}
    ).status_code == 404


def test_api_portfolio_404_for_default_persona(config):
    # default persona: None allowlist → no modules → 404.
    config.skill_allowlist = None
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get(
        "/api/portfolio", headers={"X-Curunir-Token": TOKEN}
    ).status_code == 404


def test_api_portfolio_token_takes_precedence_over_404(config):
    # Unauthenticated probe gets 401, not 404 — can't enumerate modules.
    config.skill_allowlist = ["crm"]  # module disabled
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get("/api/portfolio").status_code == 401


def _crm_client(config):
    """A client whose persona owns the crm module (crm skill)."""
    config.skill_allowlist = ["crm"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    return TestClient(ch.app)


def test_api_crm(config):
    client = _crm_client(config)
    r = client.get("/api/crm", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["pipeline"]["total"] == 1
    assert body["leads"][0]["name"] == "Jane"


def test_api_crm_404_when_module_disabled(config):
    # Finance-style allowlist: no crm → module off → 404.
    config.skill_allowlist = ["balance-sheet", "research"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get(
        "/api/crm", headers={"X-Curunir-Token": TOKEN}
    ).status_code == 404


def test_api_crm_404_for_default_persona(config):
    # default persona: None allowlist → no modules → 404.
    config.skill_allowlist = None
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get(
        "/api/crm", headers={"X-Curunir-Token": TOKEN}
    ).status_code == 404


def test_api_crm_token_takes_precedence_over_404(config):
    # Unauthenticated probe gets 401, not 404 — can't enumerate modules.
    config.skill_allowlist = ["balance-sheet"]  # module disabled
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    client = TestClient(ch.app)
    assert client.get("/api/crm").status_code == 401


def test_api_crm_requires_token(config):
    client = _crm_client(config)
    assert client.get("/api/crm").status_code == 401


def test_api_schedules(client):
    r = client.get("/api/schedules", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    body = r.json()
    assert body[0]["id"] == "t"
    assert body[0]["next_fire"]


# --- schedule mutations ----------------------------------------------------


def _schedule_ids(client):
    r = client.get("/api/schedules", headers={"X-Curunir-Token": TOKEN})
    return [s["id"] for s in r.json()]


def test_create_schedule(client):
    r = client.post(
        "/api/schedules",
        headers={"X-Curunir-Token": TOKEN},
        json={"id": "new", "cron": "0 9 * * *", "prompt": "do it"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "new"
    assert body["cron"] == "0 9 * * *"
    assert body["enabled"] is True
    assert "new" in _schedule_ids(client)


def test_create_schedule_bad_cron_400(client):
    r = client.post(
        "/api/schedules",
        headers={"X-Curunir-Token": TOKEN},
        json={"id": "bad", "cron": "not a cron", "prompt": "p"},
    )
    assert r.status_code == 400
    assert "error" in r.json()


def test_create_schedule_duplicate_400(client):
    r = client.post(
        "/api/schedules",
        headers={"X-Curunir-Token": TOKEN},
        json={"id": "t", "cron": "0 9 * * *", "prompt": "p"},
    )
    assert r.status_code == 400
    assert "error" in r.json()


def test_create_schedule_missing_field_400(client):
    r = client.post(
        "/api/schedules",
        headers={"X-Curunir-Token": TOKEN},
        json={"id": "x", "cron": "0 9 * * *"},
    )
    assert r.status_code == 400


def test_create_schedule_skill_not_allowed_400(config):
    config.skill_allowlist = ["allowed-skill"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN
    )
    with TestClient(ch.app) as c:
        r = c.post(
            "/api/schedules",
            headers={"X-Curunir-Token": TOKEN},
            json={"id": "x", "cron": "0 9 * * *", "prompt": "p",
                  "skill": "forbidden"},
        )
        assert r.status_code == 400
        assert "error" in r.json()


def test_update_schedule(client):
    r = client.put(
        "/api/schedules/t",
        headers={"X-Curunir-Token": TOKEN},
        json={"cron": "30 8 * * *", "prompt": "changed"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["cron"] == "30 8 * * *"
    assert body["prompt"] == "changed"


def test_update_schedule_bad_cron_400(client):
    r = client.put(
        "/api/schedules/t",
        headers={"X-Curunir-Token": TOKEN},
        json={"cron": "nope"},
    )
    assert r.status_code == 400


def test_update_schedule_not_found_400(client):
    r = client.put(
        "/api/schedules/missing",
        headers={"X-Curunir-Token": TOKEN},
        json={"prompt": "x"},
    )
    assert r.status_code == 400


def test_toggle_schedule_flips_enabled(client):
    r = client.post("/api/schedules/t/toggle", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["enabled"] is False
    r2 = client.post("/api/schedules/t/toggle", headers={"X-Curunir-Token": TOKEN})
    assert r2.json()["enabled"] is True


def test_toggle_schedule_not_found_400(client):
    r = client.post(
        "/api/schedules/missing/toggle", headers={"X-Curunir-Token": TOKEN}
    )
    assert r.status_code == 400


def test_delete_schedule(client):
    r = client.delete("/api/schedules/t", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    assert "t" not in _schedule_ids(client)


def test_delete_schedule_not_found_400(client):
    r = client.delete("/api/schedules/missing", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 400


def test_schedule_mutations_require_token(client):
    # No token / wrong token rejected on every mutating route.
    assert client.post(
        "/api/schedules", json={"id": "z", "cron": "0 9 * * *", "prompt": "p"}
    ).status_code == 401
    assert client.put(
        "/api/schedules/t", json={"prompt": "x"},
        headers={"X-Curunir-Token": "wrong"},
    ).status_code == 401
    assert client.post("/api/schedules/t/toggle").status_code == 401
    assert client.delete(
        "/api/schedules/t", headers={"X-Curunir-Token": "wrong"}
    ).status_code == 401
    # Nothing mutated.
    assert _schedule_ids(client) == ["t"]


def test_api_memory_tree(client):
    r = client.get("/api/memory", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    names = {n["name"] for n in r.json()}
    assert "profile.md" in names


def test_api_memory_file(client):
    r = client.get("/api/memory/file", params={"path": "profile.md"},
                   headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["content"] == "# Profile"


def test_api_memory_file_traversal_rejected(client):
    r = client.get("/api/memory/file", params={"path": "../identity.md"},
                   headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 400


# --- generated files (deliverables) ----------------------------------------


@pytest.fixture
def files_config(config):
    gen = config.context_dir / "workspace" / "generated"
    gen.mkdir(parents=True)
    (gen / "memo.md").write_text("# Memo\nbody")
    (gen / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    return config


@pytest.fixture
def files_client(files_config):
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=files_config, pairing_token=TOKEN
    )
    return TestClient(ch.app)


def test_api_files_list(files_client):
    r = files_client.get("/api/files", headers={"X-Curunir-Token": TOKEN})
    assert r.status_code == 200
    names = {f["name"] for f in r.json()}
    assert names == {"memo.md", "report.pdf"}


def test_api_files_list_requires_token(files_client):
    assert files_client.get("/api/files").status_code == 401


def test_api_files_download(files_client):
    r = files_client.get(
        "/api/files/download", params={"path": "memo.md"},
        headers={"X-Curunir-Token": TOKEN},
    )
    assert r.status_code == 200
    assert r.content == b"# Memo\nbody"
    assert "attachment" in r.headers["content-disposition"]
    assert "memo.md" in r.headers["content-disposition"]


def test_api_files_download_requires_token(files_client):
    r = files_client.get("/api/files/download", params={"path": "memo.md"})
    assert r.status_code == 401


def test_api_files_download_traversal_400(files_client):
    r = files_client.get(
        "/api/files/download", params={"path": "../../identity.md"},
        headers={"X-Curunir-Token": TOKEN},
    )
    assert r.status_code == 400


def test_api_files_download_missing_404(files_client):
    r = files_client.get(
        "/api/files/download", params={"path": "nope.md"},
        headers={"X-Curunir-Token": TOKEN},
    )
    assert r.status_code == 404


def test_api_files_download_token_precedes_error(files_client):
    # Unauthenticated caller gets 401, not 400/404 — can't probe existence.
    assert files_client.get(
        "/api/files/download", params={"path": "../../identity.md"}
    ).status_code == 401
    assert files_client.get(
        "/api/files/download", params={"path": "nope.md"}
    ).status_code == 401


def test_api_requires_token(client):
    assert client.get("/api/usage").status_code == 401
    assert client.get("/api/usage",
                      headers={"X-Curunir-Token": "wrong"}).status_code == 401


def test_api_token_via_query_param(client):
    r = client.get("/api/usage", params={"token": TOKEN})
    assert r.status_code == 200


# --- WebSocket auth gate ---------------------------------------------------


def test_ws_rejected_without_token(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/browser", headers=GOOD_ORIGIN):
            pass


def test_ws_rejected_with_bad_token(client):
    with pytest.raises(Exception):
        with client.websocket_connect(
            "/ws/browser?token=wrong", headers=GOOD_ORIGIN
        ):
            pass


def test_ws_rejected_with_bad_origin(client):
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/ws/browser?token={TOKEN}",
            headers={"Origin": "https://evil.example.com"},
        ):
            pass


def test_ws_accepts_with_good_token(client):
    with client.websocket_connect(
        f"/ws/browser?token={TOKEN}", headers=GOOD_ORIGIN
    ) as ws:
        msg = json.loads(ws.receive_text())
        assert msg["type"] == "agent_status"
        assert msg["status"] == "online"


def test_ws_meta_frame_carries_model_and_persona(config):
    """After 'online', the console receives a meta frame for the header."""
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        model="anthropic/x", persona="finance",
    )
    with TestClient(ch.app) as c:
        with c.websocket_connect(
            f"/ws/browser?token={TOKEN}", headers=GOOD_ORIGIN
        ) as ws:
            assert json.loads(ws.receive_text())["type"] == "agent_status"
            meta = json.loads(ws.receive_text())
            assert meta["type"] == "meta"
            assert meta["model"] == "anthropic/x"
            assert meta["persona"] == "finance"


def _meta_frame(ch):
    with TestClient(ch.app) as c:
        with c.websocket_connect(
            f"/ws/browser?token={TOKEN}", headers=GOOD_ORIGIN
        ) as ws:
            json.loads(ws.receive_text())  # agent_status
            return json.loads(ws.receive_text())


def test_ws_meta_frame_lists_enabled_modules_for_finance(config):
    config.skill_allowlist = ["balance-sheet", "research"]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        persona="finance",
    )
    assert _meta_frame(ch)["modules"] == ["portfolio"]


def test_ws_meta_frame_lists_crm_module_for_marketing(config):
    config.skill_allowlist = ["crm", "research"]  # no balance-sheet
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        persona="marketing",
    )
    assert _meta_frame(ch)["modules"] == ["crm"]


def test_ws_meta_frame_finance_excludes_crm(config):
    config.skill_allowlist = ["balance-sheet", "research"]  # no crm
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        persona="finance",
    )
    assert "crm" not in _meta_frame(ch)["modules"]


def test_ws_meta_frame_no_modules_for_default(config):
    config.skill_allowlist = None  # default persona — full catalog, no allowlist
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
    )
    assert _meta_frame(ch)["modules"] == []


def test_ws_no_token_configured_allows_connection(config):
    # pairing_token=None disables the gate (mirrors ws.py).
    ch = LocalWebChannel(in_queue=asyncio.Queue(), config=config, pairing_token=None)
    with TestClient(ch.app) as c:
        with c.websocket_connect("/ws/browser", headers=GOOD_ORIGIN) as ws:
            assert json.loads(ws.receive_text())["type"] == "agent_status"


# --- chat bridge -----------------------------------------------------------


@pytest.mark.asyncio
async def test_inbound_frame_enqueues_message(channel):
    await channel._handle_inbound_frame({"content": "hello world"})
    msg = channel.in_queue.get_nowait()
    assert isinstance(msg, IncomingMessage)
    assert msg.channel == "local_web"
    assert msg.session_id == "local"
    assert msg.content == "hello world"


@pytest.mark.asyncio
async def test_inbound_interrupt_calls_cancel(channel):
    await channel._handle_inbound_frame({"command": "interrupt"})
    channel.cancel_session.assert_called_once_with("local")
    assert channel.in_queue.empty()


@pytest.mark.asyncio
async def test_inbound_slash_forwarded(channel):
    await channel._handle_inbound_frame({"command": "slash", "text": "/skills"})
    msg = channel.in_queue.get_nowait()
    assert msg.command == "slash"
    assert msg.content == "/skills"


@pytest.mark.asyncio
async def test_inbound_history_request_responds_with_snapshot(config):
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        history_provider=lambda sid: [{"role": "user", "content": "hi"}],
    )
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({"command": "history_request"}, respond=respond)
    assert sent[0]["type"] == "history_snapshot"
    assert sent[0]["messages"] == [{"role": "user", "content": "hi"}]


@pytest.mark.asyncio
async def test_inbound_skills_request_responds_with_snapshot(config):
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        skills_provider=lambda: [{"name": "demo"}],
    )
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({"command": "skills_request"}, respond=respond)
    assert sent[0]["type"] == "skills_snapshot"
    assert sent[0]["skills"] == [{"name": "demo"}]


# --- conversation sidebar (multi-conversation) -----------------------------


@pytest.mark.asyncio
async def test_inbound_conversations_request_responds_with_snapshot(config):
    convs = [
        {"session_id": "cli", "channel": "ws", "title": "First"},
        {"session_id": "portal", "channel": "portal", "title": "Second"},
    ]
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        conversations_provider=lambda: convs,
    )
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame(
        {"command": "conversations_request"}, respond=respond
    )
    assert sent[0]["type"] == "conversations_snapshot"
    assert sent[0]["conversations"] == convs


@pytest.mark.asyncio
async def test_inbound_frame_uses_explicit_session_id(channel):
    await channel._handle_inbound_frame(
        {"content": "hi", "session_id": "abc-123"}
    )
    msg = channel.in_queue.get_nowait()
    assert msg.session_id == "abc-123"
    assert msg.content == "hi"


@pytest.mark.asyncio
async def test_inbound_frame_defaults_to_local_session_id(channel):
    await channel._handle_inbound_frame({"content": "hi"})
    msg = channel.in_queue.get_nowait()
    assert msg.session_id == "local"


@pytest.mark.asyncio
async def test_inbound_clear_with_session_id_enqueues_clear(channel):
    await channel._handle_inbound_frame(
        {"command": "clear", "session_id": "abc-123", "content": ""}
    )
    msg = channel.in_queue.get_nowait()
    assert msg.command == "clear"
    assert msg.session_id == "abc-123"


@pytest.mark.asyncio
async def test_inbound_interrupt_cancels_explicit_session(channel):
    await channel._handle_inbound_frame(
        {"command": "interrupt", "session_id": "abc-123"}
    )
    channel.cancel_session.assert_called_once_with("abc-123")
    assert channel.in_queue.empty()


@pytest.mark.asyncio
async def test_history_snapshot_echoes_requested_session_id(config):
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        history_provider=lambda sid: [{"role": "user", "content": sid}],
    )
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame(
        {"command": "history_request", "session_id": "abc-123"}, respond=respond
    )
    assert sent[0]["session_id"] == "abc-123"
    assert sent[0]["messages"] == [{"role": "user", "content": "abc-123"}]


@pytest.mark.asyncio
async def test_skills_snapshot_echoes_requested_session_id(config):
    ch = LocalWebChannel(
        in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
        skills_provider=lambda: [{"name": "demo"}],
    )
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame(
        {"command": "skills_request", "session_id": "abc-123"}, respond=respond
    )
    assert sent[0]["session_id"] == "abc-123"


# --- client_msg_id idempotency (durable-frame replay dedup) ----------------


@pytest.mark.asyncio
async def test_duplicate_client_msg_id_enqueues_once(channel):
    # The browser buffers durable frames and replays them on reconnect, so a
    # frame can arrive twice. A repeated client_msg_id must enqueue only once.
    frame = {"content": "hi", "client_msg_id": "abc"}
    await channel._handle_inbound_frame(frame)
    await channel._handle_inbound_frame(frame)
    assert channel.in_queue.qsize() == 1


@pytest.mark.asyncio
async def test_distinct_client_msg_ids_enqueue_twice(channel):
    await channel._handle_inbound_frame({"content": "a", "client_msg_id": "id1"})
    await channel._handle_inbound_frame({"content": "b", "client_msg_id": "id2"})
    assert channel.in_queue.qsize() == 2


@pytest.mark.asyncio
async def test_missing_client_msg_id_always_enqueues(channel):
    # Back-compat: a client that doesn't stamp ids is never deduped.
    await channel._handle_inbound_frame({"content": "a"})
    await channel._handle_inbound_frame({"content": "a"})
    assert channel.in_queue.qsize() == 2


@pytest.mark.asyncio
async def test_duplicate_slash_client_msg_id_enqueues_once(channel):
    frame = {"command": "slash", "text": "/skills", "client_msg_id": "s1"}
    await channel._handle_inbound_frame(frame)
    await channel._handle_inbound_frame(frame)
    assert channel.in_queue.qsize() == 1


@pytest.mark.asyncio
async def test_recent_msg_id_set_is_bounded(channel):
    # The dedup ledger is bounded; old ids age out so it can't grow unbounded.
    from src.channels.local_web import _RECENT_MSG_CAP

    for i in range(_RECENT_MSG_CAP + 50):
        await channel._handle_inbound_frame(
            {"content": "x", "client_msg_id": f"id{i}"}
        )
    assert len(channel._recent_msg_ids) <= _RECENT_MSG_CAP


# --- send() ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_delivers_to_bound_socket(channel):
    sent = []

    class FakeSocket:
        async def send_text(self, data):
            sent.append(json.loads(data))

    channel._socket = FakeSocket()
    await channel.send(OutgoingMessage(
        content="reply", channel="local_web", session_id="local",
        reply_address={}, final=True,
    ))
    assert len(sent) == 1
    assert sent[0]["content"] == "reply"
    assert sent[0]["session_id"] == "local"
    assert sent[0]["final"] is True


@pytest.mark.asyncio
async def test_send_carries_sibling_handoffs_only_when_present(channel):
    sent = []

    class FakeSocket:
        async def send_text(self, data):
            sent.append(json.loads(data))

    channel._socket = FakeSocket()
    handoffs = [{"agent": "coach", "session_id": "handoff:abc"}]
    await channel.send(OutgoingMessage(
        content="handed off", channel="local_web", session_id="s1",
        reply_address={}, final=True, handoffs=handoffs,
    ))
    await channel.send(OutgoingMessage(
        content="plain", channel="local_web", session_id="s1", reply_address={},
    ))
    assert sent[0]["handoffs"] == handoffs
    assert "handoffs" not in sent[1]


@pytest.mark.asyncio
async def test_send_without_socket_is_noop(channel):
    # No socket bound — must not raise.
    await channel.send(OutgoingMessage(
        content="x", channel="local_web", session_id="local", reply_address={},
    ))


# --- upload frame + eager document ingestion --------------------------------


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode()).decode()


def _upload_channel(config, tmp_path, ingest=None, doc_card_min_bytes=10):
    return LocalWebChannel(
        in_queue=asyncio.Queue(),
        config=config,
        pairing_token=TOKEN,
        uploads_dir=str(tmp_path / "uploads"),
        ingest=ingest,
        doc_card_min_bytes=doc_card_min_bytes,
    )


async def _drain_ingest(channel):
    if channel._ingest_tasks:
        await asyncio.gather(*list(channel._ingest_tasks))


@pytest.mark.asyncio
async def test_upload_frame_stages_files_and_responds_with_manifest(config, tmp_path):
    ch = _upload_channel(config, tmp_path)  # no ingest callable
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({
        "command": "upload", "upload_id": "u1",
        "attachments": [
            {"filename": "doc.txt", "mime_type": "text/plain", "data": _b64("x" * 50)},
        ],
    }, respond=respond)

    assert ch.in_queue.empty()
    assert sent[0]["type"] == "upload_result"
    assert sent[0]["upload_id"] == "u1"
    files = sent[0]["files"]
    assert len(files) == 1
    assert files[0]["filename"] == "doc.txt"
    assert files[0]["ingest"] == "skipped"  # no ingest callable wired
    from pathlib import Path
    staged = Path(files[0]["path"])
    assert staged.is_file()
    assert staged.read_text() == "x" * 50


@pytest.mark.asyncio
async def test_upload_frame_ingests_eligible_docs_and_sends_card_frames(config, tmp_path):
    seen = []

    async def fake_ingest(path):
        seen.append(path)
        return "# Document card"

    ch = _upload_channel(config, tmp_path, ingest=fake_ingest, doc_card_min_bytes=10)
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({
        "command": "upload", "upload_id": "u2",
        "attachments": [
            {"filename": "big.txt", "mime_type": "text/plain", "data": _b64("y" * 100)},
        ],
    }, respond=respond)
    await _drain_ingest(ch)

    assert sent[0]["files"][0]["ingest"] == "pending"
    cards = [f for f in sent if f.get("type") == "document_card"]
    assert len(cards) == 1
    assert cards[0]["upload_id"] == "u2"
    assert cards[0]["filename"] == "big.txt"
    assert cards[0]["status"] == "ok"
    assert seen == [sent[0]["files"][0]["path"]]


@pytest.mark.asyncio
async def test_upload_frame_skips_images_and_small_files(config, tmp_path):
    async def fake_ingest(path):  # pragma: no cover - must not be called
        raise AssertionError("ingest called for ineligible file")

    ch = _upload_channel(config, tmp_path, ingest=fake_ingest, doc_card_min_bytes=50)
    sent = []

    async def respond(frame):
        sent.append(frame)

    png = "\x89PNG fake" + "p" * 100
    await ch._handle_inbound_frame({
        "command": "upload", "upload_id": "u3",
        "attachments": [
            {"filename": "img.png", "mime_type": "image/png", "data": _b64(png)},
            {"filename": "tiny.txt", "mime_type": "text/plain", "data": _b64("hi")},
        ],
    }, respond=respond)
    await _drain_ingest(ch)

    statuses = {f["filename"]: f["ingest"] for f in sent[0]["files"]}
    assert statuses == {"img.png": "skipped", "tiny.txt": "skipped"}
    assert not [f for f in sent if f.get("type") == "document_card"]


@pytest.mark.asyncio
async def test_upload_ingest_failure_sends_error_card_frame(config, tmp_path):
    async def fake_ingest(path):
        raise RuntimeError("model unavailable")

    ch = _upload_channel(config, tmp_path, ingest=fake_ingest, doc_card_min_bytes=10)
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({
        "command": "upload", "upload_id": "u4",
        "attachments": [
            {"filename": "bad.txt", "mime_type": "text/plain", "data": _b64("z" * 100)},
        ],
    }, respond=respond)
    await _drain_ingest(ch)

    cards = [f for f in sent if f.get("type") == "document_card"]
    assert len(cards) == 1
    assert cards[0]["status"] == "error"
    assert "model unavailable" in cards[0]["error"]


@pytest.mark.asyncio
async def test_upload_frame_rejects_bad_attachments(config, tmp_path):
    ch = _upload_channel(config, tmp_path)
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({
        "command": "upload", "upload_id": "u5",
        "attachments": [{"filename": "doc.txt", "mime_type": "text/plain", "data": "!!not-b64!!"}],
    }, respond=respond)

    assert sent[0]["type"] == "upload_result"
    assert sent[0]["upload_id"] == "u5"
    assert "base64" in sent[0]["error"]
    assert ch.in_queue.empty()


@pytest.mark.asyncio
async def test_message_frame_with_staged_files_builds_manifest(config, tmp_path):
    ch = _upload_channel(config, tmp_path)
    staged_dir = tmp_path / "uploads" / "local" / "batch1"
    staged_dir.mkdir(parents=True)
    doc = staged_dir / "report.txt"
    doc.write_text("q" * 30)

    await ch._handle_inbound_frame({
        "content": "what does this say?",
        "staged_files": [{"path": str(doc), "filename": "report.txt"}],
    })

    msg = ch.in_queue.get_nowait()
    assert msg.content == "what does this say?"
    assert len(msg.attachments) == 1
    att = msg.attachments[0]
    assert att["filename"] == "report.txt"
    assert att["path"] == str(doc)
    assert att["size"] == 30
    assert att["mime_type"] == "text/plain"


@pytest.mark.asyncio
async def test_message_frame_rejects_staged_path_outside_uploads(config, tmp_path):
    ch = _upload_channel(config, tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({
        "content": "read it",
        "staged_files": [{"path": str(secret), "filename": "secret.txt"}],
    }, respond=respond)

    assert ch.in_queue.empty()


@pytest.mark.asyncio
async def test_upload_flow_end_to_end_over_websocket(config, tmp_path):
    """Full socket path: upload frame in → upload_result + document_card out."""
    async def fake_ingest(path):
        return "# card"

    ch = _upload_channel(config, tmp_path, ingest=fake_ingest, doc_card_min_bytes=10)
    with TestClient(ch.app) as c:
        with c.websocket_connect(
            f"/ws/browser?token={TOKEN}", headers=GOOD_ORIGIN
        ) as ws:
            assert json.loads(ws.receive_text())["type"] == "agent_status"
            assert json.loads(ws.receive_text())["type"] == "meta"
            ws.send_text(json.dumps({
                "command": "upload", "upload_id": "e2e",
                "attachments": [{
                    "filename": "doc.txt", "mime_type": "text/plain",
                    "data": _b64("d" * 100),
                }],
            }))
            result = json.loads(ws.receive_text())
            assert result["type"] == "upload_result"
            assert result["files"][0]["ingest"] == "pending"
            card = json.loads(ws.receive_text())
            assert card["type"] == "document_card"
            assert card["status"] == "ok"
            assert card["upload_id"] == "e2e"


# --- voice turns (#551) -----------------------------------------------------


@pytest.mark.asyncio
async def test_send_audio_chunk_is_its_own_frame_type(channel):
    sent = []

    class FakeSocket:
        async def send_text(self, data):
            sent.append(json.loads(data))

    channel._socket = FakeSocket()
    audio = {"type": "audio_chunk", "turn_id": "t", "seq": 1, "sentence": 0, "mime": "audio/pcm;rate=24000",
             "data": "AAA=", "final": False, "text": "Hi."}
    await channel.send(OutgoingMessage(
        content="", channel="local_web", session_id="s1", reply_address={}, final=False, agent="default", audio=audio,
    ))
    assert sent == [{**audio, "session_id": "s1", "agent": "default"}]
    assert "content" not in sent[0]  # not a chat chunk: chat.js routes it by type


@pytest.mark.asyncio
async def test_inbound_voice_flag_and_played_seq_reach_the_worker_and_the_cancel(channel):
    await channel._handle_inbound_frame({"content": "hello", "voice": True})
    msg = channel.in_queue.get_nowait()
    assert msg.voice is True and msg.content == "hello"
    await channel._handle_inbound_frame({"content": "text only"})
    assert channel.in_queue.get_nowait().voice is False
    await channel._handle_inbound_frame({"command": "interrupt", "session_id": "s1", "played_seq": 7})
    channel.cancel_session.assert_called_with("s1", played_seq=7)


@pytest.mark.asyncio
async def test_voice_frames_open_a_listener_and_enqueue_the_transcript(channel, monkeypatch):
    from src.voice import listener as listener_mod

    monkeypatch.setattr(listener_mod, "listeners", listener_mod.Listeners())

    class STT:
        async def transcribe(self, pcm):
            return "hello there"

    class Providers:
        stt = STT()

        def turn_detector(self):
            return None

    monkeypatch.setattr("src.voice.providers.get_providers", lambda: Providers())
    replies = []

    async def respond(frame):
        replies.append(frame)

    await channel._handle_inbound_frame({"type": "voice_on", "session_id": "s1"}, respond=respond)
    await asyncio.sleep(0.02)  # the listener opens in a task
    assert replies[-1] == {"type": "voice_state", "state": "ready", "server_vad": False, "provider": "unknown", "session_id": "s1"}
    await channel._handle_inbound_frame({"type": "audio", "session_id": "s1", "data": "AQEBAQ=="}, respond=respond)
    await channel._handle_inbound_frame({"type": "audio_end", "session_id": "s1"}, respond=respond)
    await listener_mod.listeners.get("local_web", "s1", None).flush()
    msg = channel.in_queue.get_nowait()
    assert (msg.content, msg.voice, msg.channel, msg.session_id) == ("hello there", True, "local_web", "s1")
    assert replies[-1]["type"] == "transcript" and replies[-1]["text"] == "hello there"
    await channel._handle_inbound_frame({"type": "voice_off", "session_id": "s1"}, respond=respond)
    assert listener_mod.listeners.get("local_web", "s1", None) is None


# --- memory items ----------------------------------------------------------


def _facts(config):
    (config.context_dir / "memory" / "prefs.md").write_text(
        "## Dentist\n**Source:** companion - 2026-11-02\n**Fact:** On the 5th.\n\n## Gym\n**Fact:** Tuesdays.\n")


def test_api_memory_items_and_delete(client, config):
    _facts(config)
    h = {"X-Curunir-Token": TOKEN}
    r = client.get("/api/memory/items", params={"path": "prefs.md"}, headers=h)
    assert r.status_code == 200 and [i["heading"] for i in r.json()] == ["Dentist", "Gym"]
    assert r.json()[0]["source"] == "companion - 2026-11-02"
    r = client.delete("/api/memory/item", params={"path": "prefs.md", "heading": "Dentist"}, headers=h)
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = client.get("/api/memory/items", params={"path": "prefs.md"}, headers=h)
    assert [i["heading"] for i in r.json()] == ["Gym"]


def test_api_memory_item_errors_and_token(client, config):
    _facts(config)
    h = {"X-Curunir-Token": TOKEN}
    p = {"path": "prefs.md", "heading": "Nope"}
    assert client.delete("/api/memory/item", params=p).status_code == 401           # no token
    assert client.delete("/api/memory/item", params=p, headers=h).status_code == 404
    assert client.delete("/api/memory/item", params={"path": "../identity.md", "heading": "x"},
                         headers=h).status_code == 400
    assert client.get("/api/memory/items", params={"path": "prefs.md"}).status_code == 401


# --- settings --------------------------------------------------------------


def test_api_settings_get_and_put(client, config):
    h = {"X-Curunir-Token": TOKEN}
    r = client.get("/api/settings", headers=h)
    body = r.json()
    assert r.status_code == 200 and body["level"] is None and body["levels"] == ["low", "medium", "high"]
    assert body["model"] == config.model and body["default"] is None and isinstance(body["supported"], bool)
    r = client.put("/api/settings", json={"level": "medium"}, headers=h)
    assert r.status_code == 200 and r.json()["level"] == "medium" and r.json()["levels"] == body["levels"]
    assert client.get("/api/settings", headers=h).json()["level"] == "medium"
    assert config.reasoning_effort == "medium"
    assert client.put("/api/settings", json={"level": None}, headers=h).json()["level"] is None


def test_api_settings_errors_and_token(client):
    h = {"X-Curunir-Token": TOKEN}
    assert client.get("/api/settings").status_code == 401
    assert client.put("/api/settings", json={"level": "low"}).status_code == 401
    assert client.put("/api/settings", json={"level": "extreme"}, headers=h).status_code == 400
    assert client.put("/api/settings", json=["not", "an", "object"], headers=h).status_code == 400


@pytest.mark.asyncio
async def test_inbound_shared_fact_commands_carry_the_proposal_id(channel):
    await channel._handle_inbound_frame(
        {"command": "confirm_shared_fact", "proposal_id": 4, "text": "a b", "agent": "x"})
    await channel._handle_inbound_frame({"command": "dismiss_shared_fact", "proposal_id": True})
    ok, bad = channel.in_queue.get_nowait(), channel.in_queue.get_nowait()
    assert (ok.command, ok.proposal_id, ok.content, ok.agent) == ("confirm_shared_fact", 4, "a b", "x")
    assert bad.proposal_id is None   # a bool is not an id


@pytest.mark.asyncio
async def test_outgoing_shared_fact_is_its_own_frame(config):
    from src.channels.base import OutgoingMessage
    ch = LocalWebChannel(in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN)
    sent = []
    ch._socket = SimpleNamespace(send_text=lambda s: _append(sent, s))
    await ch.send(OutgoingMessage(content="", channel="local_web", session_id="s", reply_address={},
                                  agent="a", shared_fact={"proposal_id": 2, "text": "x y"}))
    frame = json.loads(sent[0])
    assert frame["type"] == "confirm_shared_fact" and frame["proposal_id"] == 2 and frame["session_id"] == "s"


async def _append(lst, s):
    lst.append(s)


def test_token_ok_compares_in_constant_time_and_handles_odd_input(config):
    ch = LocalWebChannel(in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN)
    assert ch._token_ok(TOKEN) is True
    assert ch._token_ok(TOKEN + "x") is False
    assert ch._token_ok("") is False
    assert ch._token_ok(None) is False
    assert ch._token_ok("tökén") is False   # non-ASCII must be refused, not raise
    open_ch = LocalWebChannel(in_queue=asyncio.Queue(), config=config, pairing_token=None)
    assert open_ch._token_ok(None) is True


@pytest.mark.asyncio
async def test_history_request_draws_pending_shared_fact_cards_again(config):
    cards = lambda sid, agent=None: [{"proposal_id": 3, "text": "a b", "agent": "x"}] if sid == "s1" else []
    ch = LocalWebChannel(in_queue=asyncio.Queue(), config=config, pairing_token=TOKEN,
                         history_provider=lambda sid, agent=None: [], shared_fact_cards_provider=cards)
    sent = []

    async def respond(frame):
        sent.append(frame)

    await ch._handle_inbound_frame({"command": "history_request", "session_id": "s1"}, respond=respond)
    assert [f["type"] for f in sent] == ["history_snapshot", "confirm_shared_fact"]
    assert sent[1]["proposal_id"] == 3 and sent[1]["text"] == "a b" and sent[1]["session_id"] == "s1" and sent[1]["agent"] == "x"
    sent.clear()
    await ch._handle_inbound_frame({"command": "history_request", "session_id": "s2"}, respond=respond)
    assert [f["type"] for f in sent] == ["history_snapshot"]
