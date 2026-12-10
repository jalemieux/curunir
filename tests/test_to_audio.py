import os
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.config import AgentConfig
from src.llm import LLMResponse
from src.tools.to_audio import SPEECH_REWRITE_PROMPT, exec_to_audio


def _mock_tts_response(audio_bytes: bytes):
    """Build a mock TTS response with a .content attribute."""
    resp = MagicMock()
    resp.content = audio_bytes
    return resp


def _patch_openai(audio_bytes: bytes):
    """Patch AsyncOpenAI so .audio.speech.create returns audio bytes.

    Returns the create AsyncMock so tests can assert call args.
    """
    create_mock = AsyncMock(return_value=_mock_tts_response(audio_bytes))
    client = MagicMock()
    client.audio.speech.create = create_mock
    return patch("src.tools.to_audio.AsyncOpenAI", return_value=client), create_mock


@pytest.fixture
def tts_config(tmp_path):
    return AgentConfig(
        identity_file=tmp_path / "identity.md",
        context_dir=tmp_path,
        attachment_dir=str(tmp_path / "attachments"),
    )


class TestToAudio:
    async def test_rewrites_and_writes_mp3(self, tts_config):
        attachments: list[dict] = []
        rewrite = LLMResponse(text="Spoken script.", tool_calls=None)

        patcher, create_mock = _patch_openai(b"FAKE_MP3_BYTES")
        with patch(
            "src.tools.to_audio.call_llm", new_callable=AsyncMock, return_value=rewrite
        ) as mock_llm, patcher:
            result = await exec_to_audio(
                {"content": "- bullet\n- list", "filename": "test.mp3"},
                tts_config,
                attachments=attachments,
            )

        assert mock_llm.await_count == 1
        assert mock_llm.await_args.kwargs["reasoning_effort"] == "low"  # #725
        rewrite_messages = mock_llm.await_args.kwargs["messages"]
        # System message must be exactly the rewrite prompt; user message the
        # raw content. Locks the wiring so prompt edits stay safe.
        assert rewrite_messages[0] == {
            "role": "system",
            "content": SPEECH_REWRITE_PROMPT,
        }
        assert rewrite_messages[1] == {
            "role": "user",
            "content": "- bullet\n- list",
        }

        create_mock.assert_awaited_once()
        kwargs = create_mock.await_args.kwargs
        assert kwargs["input"] == "Spoken script."
        assert kwargs["model"] == "tts-1"
        assert kwargs["voice"] == "alloy"

        out_path = Path(tts_config.attachment_dir) / "audio" / "test.mp3"
        assert out_path.exists()
        assert out_path.read_bytes() == b"FAKE_MP3_BYTES"

        assert len(attachments) == 1
        attachment = attachments[0]
        assert attachment["filename"] == "test.mp3"
        assert attachment["path"] == str(out_path)
        assert attachment["mime_type"] == "audio/mpeg"
        assert attachment["size"] == len(b"FAKE_MP3_BYTES")

        assert "test.mp3" in result

    async def test_handles_tts_failure_gracefully(self, tts_config):
        attachments: list[dict] = []
        rewrite = LLMResponse(text="Spoken script.", tool_calls=None)

        create_mock = AsyncMock(side_effect=RuntimeError("openai down"))
        client = MagicMock()
        client.audio.speech.create = create_mock

        with patch(
            "src.tools.to_audio.call_llm", new_callable=AsyncMock, return_value=rewrite
        ), patch("src.tools.to_audio.AsyncOpenAI", return_value=client):
            result = await exec_to_audio(
                {"content": "anything"}, tts_config, attachments=attachments
            )

        assert "error" in result.lower()
        assert attachments == []

    async def test_uses_config_voice_and_model(self, tts_config):
        tts_config.tts_model = "tts-1-hd"
        tts_config.tts_voice = "nova"
        rewrite = LLMResponse(text="Hi.", tool_calls=None)

        patcher, create_mock = _patch_openai(b"abc")
        with patch(
            "src.tools.to_audio.call_llm", new_callable=AsyncMock, return_value=rewrite
        ), patcher:
            await exec_to_audio(
                {"content": "x", "filename": "v.mp3"}, tts_config, attachments=[]
            )

        kwargs = create_mock.await_args.kwargs
        assert kwargs["model"] == "tts-1-hd"
        assert kwargs["voice"] == "nova"

    async def test_arg_overrides_config(self, tts_config):
        rewrite = LLMResponse(text="Hi.", tool_calls=None)
        patcher, create_mock = _patch_openai(b"abc")
        with patch(
            "src.tools.to_audio.call_llm", new_callable=AsyncMock, return_value=rewrite
        ), patcher:
            await exec_to_audio(
                {
                    "content": "x",
                    "filename": "v.mp3",
                    "voice": "shimmer",
                    "model": "tts-1-hd",
                },
                tts_config,
                attachments=[],
            )

        kwargs = create_mock.await_args.kwargs
        assert kwargs["voice"] == "shimmer"
        assert kwargs["model"] == "tts-1-hd"

    async def test_filename_default_uses_today(self, tts_config):
        rewrite = LLMResponse(text="Hi.", tool_calls=None)
        patcher, _ = _patch_openai(b"abc")
        with patch(
            "src.tools.to_audio.call_llm", new_callable=AsyncMock, return_value=rewrite
        ), patcher:
            await exec_to_audio(
                {"content": "x"}, tts_config, attachments=[]
            )

        today = date.today().isoformat()
        expected = Path(tts_config.attachment_dir) / "audio" / f"digest-{today}.mp3"
        assert expected.exists()

    async def test_missing_content_returns_error(self, tts_config):
        attachments: list[dict] = []
        result = await exec_to_audio({}, tts_config, attachments=attachments)
        assert "error" in result.lower()
        assert attachments == []

    async def test_rewrite_failure_returns_error(self, tts_config):
        attachments: list[dict] = []
        with patch(
            "src.tools.to_audio.call_llm",
            new_callable=AsyncMock,
            side_effect=RuntimeError("llm down"),
        ):
            result = await exec_to_audio(
                {"content": "x"}, tts_config, attachments=attachments
            )
        assert "error" in result.lower()
        assert attachments == []


class TestSpeechRewritePrompt:
    """The rewrite prompt must teach TTS-friendly narration (issue #290)."""

    def test_keeps_output_constraints(self):
        prompt = SPEECH_REWRITE_PROMPT.lower()
        # No preamble/sign-off, drop markdown/emoji, output only the script.
        assert "preamble" in prompt
        assert "emoji" in prompt
        assert "markdown" in prompt

    def test_drives_pacing_through_punctuation(self):
        prompt = SPEECH_REWRITE_PROMPT.lower()
        # Pacing comes from punctuation/whitespace, not vague "flowing prose".
        assert "sentence" in prompt
        assert "pause" in prompt or "pauses" in prompt

    def test_handles_technical_identifiers(self):
        prompt = SPEECH_REWRITE_PROMPT.lower()
        # Spell/gloss code-like identifiers and expand acronyms.
        assert "acronym" in prompt
        assert "identifier" in prompt or "spell" in prompt

    def test_requires_verbal_signposting(self):
        prompt = SPEECH_REWRITE_PROMPT.lower()
        assert "signpost" in prompt or "transition" in prompt

    def test_forbids_ssml_markup(self):
        prompt = SPEECH_REWRITE_PROMPT.lower()
        # OpenAI tts-1/tts-1-hd read SSML literally — the prompt must forbid it.
        assert "ssml" in prompt


# --- the file name is the model's: it stays in the audio folder (#762) ---

async def _run_name(config, filename):
    resp = MagicMock()
    resp.content = b"BYTES"
    client = MagicMock()
    client.audio.speech.create = AsyncMock(return_value=resp)
    attachments: list[dict] = []
    with patch("src.tools.to_audio.call_llm", new_callable=AsyncMock,
               return_value=LLMResponse(text="Script.", tool_calls=None)), \
         patch("src.tools.to_audio.AsyncOpenAI", return_value=client):
        result = await exec_to_audio({"content": "hi", "filename": filename}, config, attachments)
    return result, attachments


@pytest.fixture
def audio_cfg(tmp_path, agent_config):
    agent_config.attachment_dir = str(tmp_path / "att")
    return agent_config


async def test_plain_name_is_written_in_the_audio_folder(tmp_path, audio_cfg):
    result, att = await _run_name(audio_cfg, "x.mp3")
    assert att[0]["path"] == str(tmp_path / "att" / "audio" / "x.mp3")
    assert (tmp_path / "att" / "audio" / "x.mp3").read_bytes() == b"BYTES"


@pytest.mark.parametrize("make", [
    lambda t: str(t / "outside.mp3"),                  # absolute name
    lambda t: "../../outside.mp3",                     # ../ name
])
async def test_absolute_and_dotdot_names_stay_in_the_folder(tmp_path, audio_cfg, make):
    result, att = await _run_name(audio_cfg, make(tmp_path))
    assert not (tmp_path / "outside.mp3").exists()
    assert att[0]["path"] == str(tmp_path / "att" / "audio" / "outside.mp3")


async def test_symlink_in_the_folder_does_not_lead_out(tmp_path, audio_cfg):
    audio = tmp_path / "att" / "audio"
    audio.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    (audio / "link.mp3").symlink_to(victim)
    result, att = await _run_name(audio_cfg, "link.mp3")
    assert result.startswith("Error")
    assert att == [] and victim.read_text() == "keep"


async def test_empty_or_dot_name_gets_the_default(tmp_path, audio_cfg):
    for name in ("", "..", "a/.."):
        result, att = await _run_name(audio_cfg, name)
        assert os.path.dirname(att[0]["path"]) == str(tmp_path / "att" / "audio")


async def test_a_symlinked_audio_folder_is_refused(tmp_path, audio_cfg):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "att").mkdir()
    (tmp_path / "att" / "audio").symlink_to(elsewhere)
    result, att = await _run_name(audio_cfg, "x.mp3")
    assert result.startswith("Error") and att == []
    assert list(elsewhere.iterdir()) == []


async def test_a_symlink_made_after_the_check_is_not_followed(tmp_path, audio_cfg):
    audio = tmp_path / "att" / "audio"
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    real_open = os.open

    def swap(path, flags, mode=0o777):
        if str(path).endswith("x.mp3"):   # the agent wins the race
            os.symlink(victim, path)
        return real_open(path, flags, mode)

    with patch("src.tools.to_audio.os.open", swap):
        result, att = await _run_name(audio_cfg, "x.mp3")
    assert result.startswith("Error") and att == []
    assert victim.read_text() == "keep"


async def test_a_symlinked_parent_of_the_audio_folder_is_refused(tmp_path, audio_cfg):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "att").symlink_to(elsewhere)
    result, att = await _run_name(audio_cfg, "x.mp3")
    assert result.startswith("Error") and att == []
    assert list(elsewhere.rglob("*")) == []


async def test_a_symlinked_parent_of_the_attachment_folder_is_allowed(tmp_path, audio_cfg):
    """/tmp is a symlink on macOS; only the attachment folder and below are checked."""
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    audio_cfg.attachment_dir = str(tmp_path / "link" / "att")
    result, att = await _run_name(audio_cfg, "x.mp3")
    assert (real / "att" / "audio" / "x.mp3").read_bytes() == b"BYTES"
