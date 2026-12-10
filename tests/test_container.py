"""Container manifest, runtime and inbound routing (agents-and-containers, phase 2)."""
import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.channels.base import IncomingMessage
from src.config import AgentConfig
from src.container import (
    RESERVED_SESSION_IDS,
    AgentEntry,
    Container,
    ContainerManifest,
    build_agent_config,
    load_container,
    resolve_manifest,
    route_inbound,
    synthesize_container,
)


@pytest.fixture
def personas(tmp_path, monkeypatch):
    """personas/{default,finance,marketing} under a temp PERSONAS_DIR."""
    root = tmp_path / "personas"
    monkeypatch.setattr("src.persona.PERSONAS_DIR", root)
    for name, skills in (("default", None), ("finance", ["balance-sheet", "identity"]), ("marketing", ["crm"])):
        d = root / name
        d.mkdir(parents=True)
        body = f"name: {name}\ndescription: the {name} persona\n"
        if skills:
            body += "skills:\n" + "".join(f"  - {s}\n" for s in skills)
        (d / "persona.yaml").write_text(body)
    return root


def _write(tmp_path, text: str) -> Path:
    p = tmp_path / "container.yaml"
    p.write_text(text)
    return p


TWO_AGENTS = """
name: home
agents:
  - name: everyday
    persona: default
    context: .
    default: true
  - name: finance
"""


# --- synthesize / load -------------------------------------------------------

def test_synthesize_is_the_legacy_single_agent_layout(personas):
    m = synthesize_container("finance")
    assert m.name == "finance"
    assert [a.name for a in m.agents] == ["finance"]
    a = m.default_agent
    assert a.persona == "finance" and a.context == "." and a.default
    assert a.description == "the finance persona"
    assert m.inbound == ("user",) and m.outbound == ("user",)
    assert not m.multi_agent and m.source is None


def test_synthesize_defaults_to_the_default_persona(personas):
    assert synthesize_container(None).default_agent.persona == "default"
    assert synthesize_container("  ").default_agent.persona == "default"


def test_load_two_agent_manifest(personas, tmp_path):
    m = load_container(_write(tmp_path, TWO_AGENTS))
    assert m.name == "home" and m.multi_agent
    assert m.agent_names == ["everyday", "finance"]
    everyday, finance = m.agents
    assert everyday.default and everyday.context == "."
    # persona defaults to the agent name; context defaults to agents/<name>
    assert finance.persona == "finance" and finance.context == "agents/finance"
    assert not finance.default and finance.description == "the finance persona"
    assert [a.name for a in m.siblings_of("everyday")] == ["finance"]
    assert m.source == tmp_path / "container.yaml"


def test_context_dir_resolution(personas, tmp_path):
    m = load_container(_write(tmp_path, TWO_AGENTS))
    root = Path("./context")
    assert m.agent("everyday").context_dir(root) == root
    assert m.agent("finance").context_dir(root) == root / "agents" / "finance"


def test_single_agent_manifest_implies_default(personas, tmp_path):
    m = load_container(_write(tmp_path, "name: solo\nagents:\n  - name: finance\n"))
    assert m.default_agent.name == "finance"


def test_agent_may_be_a_bare_name(personas, tmp_path):
    m = load_container(_write(tmp_path, "name: solo\nagents: [finance]\n"))
    assert m.default_agent.persona == "finance"


@pytest.mark.parametrize("yaml_text, message", [
    ("agents:\n  - name: finance\n", "`name` is required"),
    ("name: x\n", "at least one agent"),
    ("name: x\nagents: []\n", "at least one agent"),
    ("name: x\nagents:\n  - name: a\n    persona: finance\n  - name: a\n    persona: default\n", "duplicate agent name"),
    ("name: x\nagents:\n  - name: finance\n  - name: marketing\n", "exactly one agent must have `default: true` (found 0)"),
    ("name: x\nagents:\n  - name: finance\n    default: true\n  - name: marketing\n    default: true\n", "(found 2)"),
    ("name: x\nagents:\n  - name: ghost\n", "persona 'ghost', which does not exist"),
    ("name: x\nagents:\n  - name: a\n    persona: finance\n    context: same\n    default: true\n  - name: b\n    persona: default\n    context: same\n", "share the same `context`"),
    ("name: x\nagents: [finance]\ninbound: [vault]\n", "`user` must appear in both"),
    ("name: x\nagents: [finance]\noutbound: [user, vault]\n", "'vault' is in a list but has no `peers` entry"),
    ("name: x\nagents: [finance]\noutbound: [user, vault]\npeers:\n  vault:\n    url: http://v\n    token_env: PEER_VAULT_TOKEN\n", "token env 'PEER_VAULT_TOKEN', which is not set"),
    ("name: x\nagents: [finance]\npeers:\n  vault:\n    url: http://v\n", "peer 'vault' needs `url` and `token_env`"),
    ("name: x\nagents: [finance]\nuser_delivery: cli\n", "`user_delivery` must be one of email, local_web, portal"),
    ("name: x\nagents:\n  - name: a/b\n    persona: finance\n", "may not contain '/'"),
    ("- just\n- a list\n", "must be a mapping"),
])
def test_manifest_validation_errors(personas, tmp_path, yaml_text, message):
    with pytest.raises(ValueError, match=__import__("re").escape(message)):
        load_container(_write(tmp_path, yaml_text), environ={})


def test_peer_with_token_set_is_accepted(personas, tmp_path, caplog):
    text = (
        "name: x\nagents: [finance]\noutbound: [user, vault]\n"
        "peers:\n  vault:\n    url: http://vault:8767\n    token_env: PEER_VAULT_TOKEN\n"
        "user_delivery: portal\n"
    )
    with caplog.at_level("WARNING"):
        m = load_container(_write(tmp_path, text), environ={"PEER_VAULT_TOKEN": "s3cret"})
    assert m.outbound_containers == ["vault"] and m.inbound_containers == []
    assert m.peers["vault"].url == "http://vault:8767"
    assert m.user_delivery == "portal"
    assert "not active yet" not in caplog.text


def test_missing_manifest_file_raises(personas, tmp_path):
    with pytest.raises(FileNotFoundError):
        load_container(tmp_path / "nope.yaml")


def test_invalid_yaml_raises_value_error(personas, tmp_path):
    with pytest.raises(ValueError, match="not valid YAML"):
        load_container(_write(tmp_path, "name: [unclosed\n"))


def test_resolve_manifest_prefers_container_env(personas, tmp_path):
    path = _write(tmp_path, TWO_AGENTS)
    m = resolve_manifest({"CURUNIR_CONTAINER": str(path), "CURUNIR_PERSONA": "marketing"})
    assert m.name == "home"
    m2 = resolve_manifest({"CURUNIR_PERSONA": "marketing"})
    assert m2.default_agent.persona == "marketing" and not m2.multi_agent


# --- build_agent_config --------------------------------------------------------

def test_build_agent_config_legacy_entry_equals_bare_config(personas):
    entry = synthesize_container("default").default_agent
    cfg = build_agent_config(entry, Path("./context"))
    bare = AgentConfig()
    for f in ("context_dir", "shared_dir", "identity_file", "schedules_db", "portfolio_db",
              "crm_db", "usage_db", "skill_dirs", "agent_name", "is_default", "persona"):
        assert getattr(cfg, f) == getattr(bare, f), f
    assert cfg.skill_allowlist is None


def test_build_agent_config_for_a_sibling(personas, tmp_path):
    m = load_container(_write(tmp_path, TWO_AGENTS))
    root = tmp_path / "context"
    cfg = build_agent_config(m.agent("finance"), root, model="openai/gpt-4o")
    assert cfg.agent_name == "finance" and cfg.is_default is False
    assert cfg.persona == "finance" and cfg.skill_allowlist == ["balance-sheet", "identity"]
    assert cfg.context_dir == root / "agents" / "finance"
    assert cfg.shared_dir == root
    assert cfg.usage_db == root / "usage.db"
    assert cfg.model == "openai/gpt-4o"


def test_build_agent_config_refuses_the_siblings_private_data(personas, tmp_path):
    m = load_container(_write(tmp_path, TWO_AGENTS))
    root = tmp_path / "context"
    default = build_agent_config(m.default_agent, root, m)
    finance = build_agent_config(m.agent("finance"), root, m)
    # the finance agent has its own dir; the default agent lives at the root
    # (also the shared area), so only its private children are refused
    assert root / "agents" / "finance" in default.refused_roots
    assert root / "conversations" in finance.refused_roots
    assert root / "schedules.db-wal" in finance.refused_roots and root / ".home" in finance.refused_roots
    assert root not in finance.refused_roots and root / "agents" / "finance" not in finance.refused_roots
    assert build_agent_config(m.agent("finance"), root).refused_roots == []


def test_isolation_adds_the_secret_refusals(personas, tmp_path):
    from pathlib import Path as P
    m = load_container(_write(tmp_path, TWO_AGENTS))
    root = tmp_path / "context"
    for entry in m.agents:   # the default agent's too
        cfg = build_agent_config(entry, root, m)
        assert root / ".ws-token" in cfg.refused_roots
        assert root / "email_state.json" in cfg.refused_roots
        assert P("/proc") in cfg.refused_roots and cfg.refuse_env_files is True
    # one agent, no curator: isolation is off and nothing changes
    one = build_agent_config(synthesize_container("default").default_agent, root,
                             synthesize_container("default"))
    assert one.refused_roots == [] and one.refuse_env_files is False


def test_one_agent_refuses_nothing(personas):
    m = synthesize_container("default")
    assert build_agent_config(m.default_agent, Path("./context"), m).refused_roots == []


# --- runtime + routing ---------------------------------------------------------

def _fake_agent(name: str, default: bool) -> MagicMock:
    a = MagicMock()
    a.config = AgentConfig.for_agent(name, Path("/tmp/x") / name, Path("/tmp/x"), is_default=default)
    a.request_cancel = MagicMock(return_value=False)
    return a


def _container() -> Container:
    manifest = ContainerManifest(
        name="home",
        agents=(
            AgentEntry("everyday", "default", ".", True, "generalist"),
            AgentEntry("finance", "finance", "agents/finance", False, "money"),
        ),
    )
    return Container(manifest, {"everyday": _fake_agent("everyday", True), "finance": _fake_agent("finance", False)})


def test_container_sets_back_reference_and_resolves():
    c = _container()
    assert c.multi_agent
    assert c.default_agent is c.agents["everyday"]
    assert c.agents["finance"].container is c
    assert c.resolve(None) is c.default_agent
    assert c.resolve("") is c.default_agent
    assert c.resolve("finance") is c.agents["finance"]
    assert c.resolve("nope") is None
    assert set(c.queues) == {"everyday", "finance"}


def test_container_requires_an_agent_per_entry():
    manifest = ContainerManifest(name="x", agents=(AgentEntry("a", "default", ".", True),))
    with pytest.raises(ValueError, match="no Agent built"):
        Container(manifest, {})


def test_container_describe():
    assert _container().describe() == [
        {"name": "everyday", "persona": "default", "description": "generalist", "default": True},
        {"name": "finance", "persona": "finance", "description": "money", "default": False},
    ]


def test_request_cancel_targets_named_agent_or_tries_all():
    c = _container()
    c.agents["finance"].request_cancel.return_value = True
    assert c.request_cancel("s1", agent="finance") is True
    assert c.request_cancel("s1", agent="everyday") is False
    assert c.request_cancel("s1", agent="ghost") is False
    assert c.request_cancel("s1") is True  # any agent
    c.agents["finance"].request_cancel.return_value = False
    assert c.request_cancel("s1") is False


def _msg(agent, sid="abc"):
    return IncomingMessage(content="hi", channel="cli", session_id=sid, reply_address={}, agent=agent)


async def _route_one(c: Container, msg: IncomingMessage):
    in_q, out_q = asyncio.Queue(), asyncio.Queue()
    await in_q.put(msg)
    task = asyncio.create_task(route_inbound(in_q, c, out_q))
    await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return out_q


@pytest.mark.asyncio
async def test_route_inbound_default_agent_when_field_missing():
    c = _container()
    await _route_one(c, _msg(None))
    routed = c.queues["everyday"].get_nowait()
    assert routed.agent == "everyday"  # canonical name stamped
    assert c.queues["finance"].empty()


@pytest.mark.asyncio
async def test_route_inbound_named_agent():
    c = _container()
    await _route_one(c, _msg("finance"))
    assert c.queues["finance"].get_nowait().agent == "finance"
    assert c.queues["everyday"].empty()


@pytest.mark.asyncio
async def test_route_inbound_unknown_agent_gets_error_reply_and_no_enqueue():
    c = _container()
    out_q = await _route_one(c, _msg("ghost", sid="s9"))
    reply = out_q.get_nowait()
    assert "Unknown agent 'ghost'" in reply.content and "everyday, finance" in reply.content
    assert reply.session_id == "s9" and reply.channel == "cli" and reply.agent == "ghost"
    assert c.queues["everyday"].empty() and c.queues["finance"].empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("sid", sorted(RESERVED_SESSION_IDS))
async def test_route_inbound_reserved_session_ids_belong_to_the_default_agent(sid):
    c = _container()
    out_q = await _route_one(c, _msg("finance", sid=sid))
    reply = out_q.get_nowait()
    assert "reserved for the default agent" in reply.content
    assert c.queues["finance"].empty()
    # ...but the default agent may use them
    await _route_one(c, _msg(None, sid=sid))
    assert c.queues["everyday"].get_nowait().session_id == sid


# --- per-agent email addresses (#587) ----------------------------------------

def test_agent_email_is_parsed_and_lowercased(personas, tmp_path):
    m = load_container(_write(tmp_path, TWO_AGENTS + "    email: Finance@Curunir.AI\n"), environ={})
    assert m.agent("finance").email == "finance@curunir.ai"
    assert m.agent("everyday").email is None
    assert m.email_addresses == {"finance@curunir.ai": "finance"}


def test_no_agent_email_by_default(personas, tmp_path):
    assert load_container(_write(tmp_path, TWO_AGENTS), environ={}).email_addresses == {}
    assert synthesize_container("finance").email_addresses == {}
    assert synthesize_container("finance").default_agent.email is None


@pytest.mark.parametrize("yaml_text, message", [
    (TWO_AGENTS + "    email: FINANCE@curunir.ai\n  - name: marketing\n    email: finance@curunir.ai\n",
     "agents 'finance' and 'marketing' share the email address 'finance@curunir.ai'"),
    (TWO_AGENTS + "    email: not-an-address\n", "agent 'finance' has an invalid `email`"),
    (TWO_AGENTS + "    email: 'Finance <finance@curunir.ai>'\n", "agent 'finance' has an invalid `email`"),
    (TWO_AGENTS + "    email: [finance@curunir.ai]\n", "agent 'finance' has an invalid `email`"),
])
def test_agent_email_validation_errors(personas, tmp_path, yaml_text, message):
    with pytest.raises(ValueError, match=__import__("re").escape(message)):
        load_container(_write(tmp_path, yaml_text), environ={})


def test_default_agent_email_is_allowed_and_logged(personas, tmp_path, caplog):
    text = TWO_AGENTS.replace("    default: true\n", "    default: true\n    email: home@curunir.ai\n")
    with caplog.at_level("INFO", logger="src.container"):
        m = load_container(_write(tmp_path, text), environ={})
    assert m.default_agent.email == "home@curunir.ai"
    assert "default agent 'everyday' sets `email`" in caplog.text


def test_request_cancel_also_stops_the_sessions_voice_speaker(monkeypatch):
    from src.voice import speaker as speaker_mod

    calls = []
    monkeypatch.setattr(speaker_mod.registry, "stop", lambda sid, agent=None, played_seq=None: calls.append((sid, agent, played_seq)) or True)
    c = _container()
    c.agents["finance"].request_cancel.return_value = False
    assert c.request_cancel("s1", agent="finance", played_seq=3) is True  # nothing running, speaker stopped
    assert calls == [("s1", "finance", 3)]


def test_context_root_defaults_to_the_local_context_dir():
    from pathlib import Path
    from src.container import context_root
    assert context_root({}) == Path("./context")
    assert context_root({"CURUNIR_CONTEXT_ROOT": "  "}) == Path("./context")


def test_context_root_reads_the_override():
    from pathlib import Path
    from src.container import context_root
    assert context_root({"CURUNIR_CONTEXT_ROOT": "/tmp/run-1"}) == Path("/tmp/run-1")


def test_curator_flag_and_its_directory_is_refused(personas, tmp_path):
    from src.curator.store import curator_dir
    text = TWO_AGENTS + "\ncurator: true\n"
    m = load_container(_write(tmp_path, text))
    assert m.curator is True
    root = tmp_path / "context"
    for entry in m.agents:
        assert curator_dir(root) in build_agent_config(entry, root, m).refused_roots
    assert load_container(_write(tmp_path, TWO_AGENTS)).curator is False
    with pytest.raises(ValueError, match="curator"):
        load_container(_write(tmp_path, TWO_AGENTS + "\ncurator: yes please\n"))


def test_the_legacy_agents_cards_and_settings_are_private(personas, tmp_path):
    """Document cards and the runtime settings sit at the container root for the legacy agent."""
    from src.tools.fs_tools import _write_roots, exec_read
    m = load_container(_write(tmp_path, TWO_AGENTS))
    root = tmp_path / "context"
    (root / "cards").mkdir(parents=True)
    (root / "cards" / "x.card.md").write_text("summary of the owner's document")
    finance = build_agent_config(m.agent("finance"), root, m)
    default = build_agent_config(m.default_agent, root, m)
    for name in ("cards", "settings.json"):
        assert root / name in finance.refused_roots
    assert "private data" in exec_read({"file_path": str(root / "cards" / "x.card.md")}, finance)
    # the legacy agent keeps writing its cards with isolation on (the write allow list)
    assert root / "cards" in _write_roots(default)
