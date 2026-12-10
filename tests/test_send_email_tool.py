"""The send_email tool (src/tools/send_email.py): mail goes out from the main process."""
import json

import pytest

from src.llm import LLMResponse

from src.channels.fastmail import FastmailError
from src.tools.dispatcher import execute_tool_call
from src.tools.schemas import ALL_TOOL_SCHEMAS, get_tool_schemas
from src.tools.send_email import exec_send_email


class FakeClient:
    def __init__(self):
        self.sent = None
        self.closed = False

    async def send_email(self, **kwargs):
        self.sent = kwargs
        return {"id": "msg_123"}

    async def aclose(self):
        self.closed = True


async def send(args, config, fake=None):
    fake = fake or FakeClient()
    out = json.loads(await exec_send_email(args, config, client_factory=lambda: fake))
    return out, fake


async def test_send_flattens_recipients_and_reports_the_id(agent_config):
    out, fake = await send(
        {"to": ["a@x.com,b@x.com", "c@x.com"], "subject": "Hi", "body": "hello"}, agent_config)
    assert out == {"sent": True, "id": "msg_123"}
    assert fake.sent["to"] == ["a@x.com", "b@x.com", "c@x.com"]
    assert fake.sent["subject"] == "Hi" and fake.sent["text_body"] == "hello"
    assert fake.closed is True


async def test_body_file_and_explicit_html_file(tmp_path, agent_config):
    (tmp_path / "b.txt").write_text("from file")
    (tmp_path / "b.html").write_text("<h1>hi</h1>")
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body_file": str(tmp_path / "b.txt"),
                            "html_file": str(tmp_path / "b.html")}, agent_config)
    assert out["sent"] is True
    assert fake.sent["text_body"] == "from file" and fake.sent["html_body"] == "<h1>hi</h1>"


async def test_the_markdown_body_is_rendered_to_html(agent_config):
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body": "# T\n\nSome **bold** text."}, agent_config)
    assert "<strong>bold</strong>" in fake.sent["html_body"]


async def test_an_empty_render_is_a_text_only_send(agent_config, monkeypatch):
    monkeypatch.setattr("src.tools.send_email.render_html", lambda _t: "")
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body": "**hi**"}, agent_config)
    assert out["sent"] is True and fake.sent["html_body"] is None


@pytest.mark.parametrize("args", [
    {"subject": "S", "body": "t"},                                         # no recipient
    {"to": ["a@x.com"], "body": "t"},                                      # no subject
    {"to": ["a@x.com"], "subject": "S"},                                   # no body
    {"to": ["a@x.com"], "subject": "S", "body": "t", "body_file": "/x"},   # both
])
async def test_bad_arguments_are_an_error(agent_config, args):
    out, fake = await send(args, agent_config)
    assert "error" in out and fake.sent is None


async def test_a_client_error_is_a_model_visible_error(agent_config):
    def boom():
        raise FastmailError("recipient not allowed")
    out = json.loads(await exec_send_email(
        {"to": ["x@x.com"], "subject": "S", "body": "t"}, agent_config, client_factory=boom))
    assert "recipient not allowed" in out["error"] and "hint" in out


async def test_a_file_the_fs_gate_refuses_is_not_attached_or_read(tmp_path, agent_config):
    secret = tmp_path / "other" / "c.md"
    secret.parent.mkdir()
    secret.write_text("private")
    agent_config.refused_roots = [secret.parent]
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body": "t", "attach": [str(secret)]}, agent_config)
    assert "private data" in out["error"] and fake.sent is None
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body_file": str(secret)}, agent_config)
    assert "private data" in out["error"] and fake.sent is None


def test_the_tool_is_opt_in_and_the_skill_loads_it():
    assert "send_email" in ALL_TOOL_SCHEMAS
    assert all(s["function"]["name"] != "send_email" for s in get_tool_schemas())
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "skills" / "email-send" / "SKILL.md").read_text()
    assert "\ntools: send_email\n" in text


async def test_dispatcher_routes_send_email(agent_config, monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr("src.tools.send_email.build_client_from_env", lambda: fake)
    out = await execute_tool_call("send_email", {"to": ["a@x.com"], "subject": "S", "body": "t"}, agent_config)
    assert json.loads(out)["sent"] is True and fake.sent["to"] == ["a@x.com"]


def test_no_persona_gives_the_shell_the_fastmail_variables():
    from src.persona import load_persona
    for name in ("default", "finance", "scout", "marketing", "companion"):
        assert not [k for k in load_persona(name).keys if k.startswith("FASTMAIL") or k.startswith("EMAIL_")], name


# --- an agent that was not offered the tool cannot run it ---------------------

def _call(name, args):
    return LLMResponse(text=None, tool_calls=[{
        "id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])


async def test_an_agent_without_the_skill_cannot_run_send_email(agent_config, monkeypatch):
    from unittest.mock import AsyncMock, patch
    from src.agent.agent import Agent
    built = []
    monkeypatch.setattr("src.tools.send_email.build_client_from_env", lambda: built.append(1) or FakeClient())
    agent = Agent(agent_config)
    args = {"to": ["a@x.com"], "subject": "S", "body": "t"}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               side_effect=[_call("send_email", args), LLMResponse(text="ok", tool_calls=None)]):
        await agent.handle("send it", "s1")
    tool_msg = [m for m in agent.sessions["s1"] if m["role"] == "tool"][0]
    assert "not available" in tool_msg["content"] and built == []


@pytest.mark.parametrize("spelling", ["Send_Email", "SEND_EMAIL", " send_email ", "send_email\n"])
async def test_a_different_spelling_of_the_name_does_not_skip_the_check(agent_config, monkeypatch, spelling):
    from unittest.mock import AsyncMock, patch
    from src.agent.agent import Agent
    built = []
    monkeypatch.setattr("src.tools.send_email.build_client_from_env", lambda: built.append(1) or FakeClient())
    agent = Agent(agent_config)
    args = {"to": ["a@x.com"], "subject": "S", "body": "t"}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               side_effect=[_call(spelling, args), LLMResponse(text="ok", tool_calls=None)]):
        await agent.handle("send it", "s1")
    tool_msg = [m for m in agent.sessions["s1"] if m["role"] == "tool"][0]
    assert built == [] and ("not available" in tool_msg["content"] or "Unknown tool" in tool_msg["content"])


async def test_after_the_skill_is_loaded_the_tool_runs(agent_config, monkeypatch):
    from unittest.mock import AsyncMock, patch
    from src.agent.agent import Agent
    fake = FakeClient()
    monkeypatch.setattr("src.tools.send_email.build_client_from_env", lambda: fake)
    agent = Agent(agent_config)
    agent._session_tools["s1"] = {"send_email"}
    args = {"to": ["a@x.com"], "subject": "S", "body": "t"}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               side_effect=[_call("send_email", args), LLMResponse(text="ok", tool_calls=None)]):
        await agent.handle("send it", "s1")
    assert fake.sent is not None


# --- with isolation on, files come only from the agent's own folders ----------

@pytest.fixture
def isolated(tmp_path, agent_config, monkeypatch):
    # the real temp folder is an allowed place, and tmp_path lives in it
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    from src.config import RunAs
    agent_config.run_as = RunAs(uid=12345, gid=12345)
    agent_config.shared_dir = tmp_path / "shared"
    agent_config.context_dir = tmp_path / "ctx"
    agent_config.attachment_dir = str(tmp_path / "att")
    for d in ("shared/workspace", "ctx", "att", "tmp"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    return agent_config


async def test_a_file_in_the_workspace_is_attached(tmp_path, isolated):
    f = tmp_path / "shared" / "workspace" / "report.txt"
    f.write_text("report")
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body": "t", "attach": [str(f)]}, isolated)
    assert out["sent"] is True
    assert fake.sent["attachment_paths"][0].endswith("report.txt")


@pytest.mark.parametrize("where", [".env", "shared/.ws-token", "elsewhere/data.txt"])
async def test_a_file_outside_the_agents_folders_is_not_mailed(tmp_path, isolated, where):
    f = tmp_path / where
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("key=secret")
    for arg in ({"attach": [str(f)]}, {"body_file": str(f)}, {"body": "t", "html_file": str(f)}):
        args = {"to": ["a@x.com"], "subject": "S", **({"body": "t"} if "body" not in arg and "body_file" not in arg else {}), **arg}
        out, fake = await send(args, isolated)
        assert "error" in out and fake.sent is None


async def test_a_symlink_in_the_workspace_pointing_out_is_not_followed(tmp_path, isolated):
    secret = tmp_path / ".env"
    secret.write_text("key=secret")
    link = tmp_path / "shared" / "workspace" / "link.txt"
    link.symlink_to(secret)
    out, fake = await send({"to": ["a@x.com"], "subject": "S", "body": "t", "attach": [str(link)]}, isolated)
    assert "error" in out and fake.sent is None


async def test_no_opt_in_tool_runs_unless_it_was_offered(agent_config):
    """The guard is generic: every opt-in tool, named without its skill, is refused and not run."""
    from unittest.mock import AsyncMock, patch
    from src.agent.agent import Agent
    from src.tools.schemas import _OPT_IN_TOOL_NAMES
    assert "send_email" in _OPT_IN_TOOL_NAMES
    for name in list(_OPT_IN_TOOL_NAMES):
        agent = Agent(agent_config)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
                   side_effect=[_call(name, {}), LLMResponse(text="ok", tool_calls=None)]), \
             patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock) as run:
            await agent.handle("go", "s1")
        tool_msg = [m for m in agent.sessions["s1"] if m["role"] == "tool"][0]
        assert "not available" in tool_msg["content"], name
        run.assert_not_called()
