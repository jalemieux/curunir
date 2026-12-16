"""Curunir runtime — configures channels, wires queues, starts the agent loop."""

import asyncio
import logging
import logging.handlers
import os
import secrets
from pathlib import Path


from dotenv import load_dotenv

from src.agent.agent import Agent
from src.channels.email import EmailChannel
from src.channels.local_web import LocalWebChannel
from src.channels.peer import PeerChannel
from src.channels.portal import PortalChannel
from src.channels.ws import WebSocketChannel
from src.channels.router import route_outbound
from src import isolation
from src.config import AgentConfig, EmailChannelConfig, LocalWebConfig
from src.container import (
    Container, build_agent_config, check_airtight, context_root, resolve_manifest, route_inbound,
)
from src.curator.confirm import pending_cards
from src.curator.store import Curator, curator_dir, purge_hourly, require_isolation
from src.persona import load_persona, warn_missing_keys
from src.runtime_settings import apply_saved
from onboarding.bootstrap import bootstrap_context, bootstrap_shared
from src.document_ingest import ingest_document
from src.schedule_store import db as schedule_db
from src.scheduler import run_scheduler
from src.skills import portal_skill_list
from src.usage_store import UsageStore



from src.memory_loops import periodic_dreaming, periodic_extraction
from src.worker import _detect_vision_support, agent_worker

logger = logging.getLogger(__name__)


def _ensure_ws_token(path: Path) -> str:
    """Return the pairing token written at *path*, creating it if absent.

    Reusing an existing token across restarts lets long-lived CLI sessions
    survive a server bounce without having to re-read the file. Written 0600
    so other local users can't read it.
    """
    try:
        existing = path.read_text().strip()
        if existing:
            try:
                os.chmod(str(path), 0o600)   # a token from an older deployment too
            except OSError:
                pass
            return existing
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Could not read %s (%s); regenerating", path, exc)

    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    # Write atomically with restrictive mode, then chmod to be sure on
    # filesystems where the umask leaked through.
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(str(path), 0o600)
    except OSError:
        pass
    logger.info("WebSocket pairing token at %s", path)
    return token


_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# Full date so the introspect skill can filter the rotating log file by a
# time window (the flat file spans multiple days; time-only stamps can't be
# windowed). `docker logs` adds its own dated prefix, so this only affects
# the file handler's lines in practice.
_LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
_LOG_MAX_BYTES = 10_000_000
_LOG_BACKUP_COUNT = 3


def _configure_logging(log_file: str | None) -> None:
    """Configure root logging.

    Always logs to stderr so ``docker logs`` shows agent activity. When
    ``log_file`` is set, also attaches a rotating file handler (10 MB ×
    3 backups) at that path for the introspection skill and
    ``docker exec ... tail``.

    A ``PermissionError`` while opening the file (host-mounted volume
    owned by another UID) is downgraded to a warning — stderr still works.
    """
    level = getattr(
        logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO
    )
    logging.basicConfig(
        level=level, format=_LOG_FORMAT, datefmt=_LOG_DATEFMT
    )

    if not log_file:
        return

    try:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
        )
    except (PermissionError, OSError) as e:
        logging.getLogger(__name__).warning(
            "LOG_FILE=%s could not be opened (%s); stderr-only.",
            log_file, e,
        )
        return

    handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATEFMT))
    logging.getLogger().addHandler(handler)


async def main():
    load_dotenv()
    _configure_logging(os.environ.get("LOG_FILE", ""))
    logging.getLogger("LiteLLM").setLevel(logging.WARNING)
    model = os.environ.get("MODEL")
    api_base = os.environ.get("API_BASE")
    openrouter_provider = os.environ.get("OPENROUTER_PROVIDER")
    max_history_chars = os.environ.get("MAX_HISTORY_CHARS")
    max_tool_result_chars = os.environ.get("MAX_TOOL_RESULT_CHARS")
    read_gate_bytes = os.environ.get("READ_GATE_BYTES")
    max_iterations = os.environ.get("MAX_ITERATIONS")
    attachment_dir = os.environ.get("EMAIL_ATTACHMENT_DIR")
    tts_model = os.environ.get("TTS_MODEL")
    tts_voice = os.environ.get("TTS_VOICE")
    vision_model = os.environ.get("VISION_MODEL")
    vision_api_base = os.environ.get("VISION_API_BASE")
    vision_openrouter_provider = os.environ.get("VISION_OPENROUTER_PROVIDER")
    reasoning_effort = os.environ.get("REASONING_EFFORT")
    if reasoning_effort and reasoning_effort not in ("low", "medium", "high"):
        logger.warning("REASONING_EFFORT=%r is not low, medium or high; reasoning stays off", reasoning_effort)

    # The container manifest: CURUNIR_CONTAINER=<path> for a multi-agent
    # container, else a one-agent container synthesized from CURUNIR_PERSONA
    # with its context at the root — today's deployment, unchanged.
    manifest = resolve_manifest(os.environ)
    container_root = context_root(os.environ)
    env_overrides = dict(
        **({"model": model} if model else {}),
        **({"api_base": api_base} if api_base else {}),
        **({"openrouter_provider": openrouter_provider} if openrouter_provider else {}),
        **({"max_history_chars": int(max_history_chars)} if max_history_chars else {}),
        **({"max_tool_result_chars": int(max_tool_result_chars)} if max_tool_result_chars else {}),
        **({"read_gate_bytes": int(read_gate_bytes)} if read_gate_bytes is not None else {}),
        **({"max_iterations": int(max_iterations)} if max_iterations else {}),
        **({"attachment_dir": attachment_dir} if attachment_dir else {}),
        **({"tts_model": tts_model} if tts_model else {}),
        **({"tts_voice": tts_voice} if tts_voice else {}),
        **({"vision_model": vision_model} if vision_model else {}),
        **({"vision_api_base": vision_api_base} if vision_api_base else {}),
        **({"vision_openrouter_provider": vision_openrouter_provider} if vision_openrouter_provider else {}),
        **({"reasoning_effort": reasoning_effort} if reasoning_effort in ("low", "medium", "high") else {}),
        default_agent_name=manifest.default_agent.name,
    )
    configs: dict[str, AgentConfig] = {}
    for entry in manifest.agents:
        persona = load_persona(entry.persona)
        logger.info(
            "Agent '%s'%s: persona '%s', skills=%s, context=%s",
            entry.name, " (default)" if entry.default else "", persona.name,
            f"{len(persona.skills)} allowlisted" if persona.skills else "all on disk",
            entry.context_dir(container_root),
        )
        warn_missing_keys(persona, os.environ)
        cfg = build_agent_config(entry, container_root, manifest, **env_overrides)
        # Seed the agent's context dir from context.default/ on first run
        # (non-overwriting). Must run before building the system prompt so a
        # fresh deployment boots with the baseline identity.md instead of
        # failing.
        bootstrap_context(Path(cfg.context_dir))
        apply_saved(cfg)   # a level set in the console beats the environment
        configs[entry.name] = cfg
    # One user profile per container at <shared>/profile.md: move a legacy
    # memory/profile.md there once (default agent first), park any other
    # per-agent copy, and seed it from context.default/ if still missing.
    bootstrap_shared(
        container_root,
        [configs[manifest.default_agent.name].context_dir]
        + [c.context_dir for n, c in configs.items() if n != manifest.default_agent.name],
    )
    # With several agents, run each one's shell as its own OS user (src/isolation.py).
    isolation.apply(configs, container_root)
    # The default agent's config also carries the container-wide settings
    # (model, shared paths) the rest of boot reads.
    config = configs[manifest.default_agent.name]

    curator = None
    if manifest.curator:
        require_isolation(configs, container_root)
        curator = Curator(curator_dir(container_root), config.shared_dir, manifest.name)

    supports_vision = _detect_vision_support(config.model)
    if not supports_vision:
        if not config.vision_model:
            raise RuntimeError(
                f"Main model {config.model} lacks vision support and no "
                "VISION_MODEL is configured. Set VISION_MODEL in the "
                "environment to a vision-capable model (e.g. "
                "openai/gpt-4o-mini) or switch MODEL to one that supports "
                "images."
            )
        logger.info(
            "Main model %s lacks vision support; routing image attachments "
            "through VISION_MODEL=%s.",
            config.model, config.vision_model,
        )
    for cfg in configs.values():
        cfg.main_model_supports_vision = supports_vision

    # One usage ledger per container (shared area); one schedule store per agent.
    usage_store = UsageStore(config.usage_db)
    agents: dict[str, Agent] = {}
    for name, cfg in configs.items():
        schedule_db.init_db(str(cfg.schedules_db))
        agents[name] = Agent(cfg, usage_store=usage_store)
    container = Container(manifest, agents)
    container.curator = curator
    agent = container.default_agent
    logger.info(
        "Container '%s' hosts %d agent(s): %s",
        manifest.name, len(agents), ", ".join(manifest.agent_names),
    )
    in_queue = asyncio.Queue()
    out_queue = asyncio.Queue()

    # Per-agent providers for the channels. A frame without an `agent`
    # field (every pre-multi-agent client) resolves to the default agent.
    def history_provider(sid: str, agent: str | None = None) -> list[dict]:
        a = container.resolve(agent)
        return a.history_snapshot(sid) if a else []

    def shared_fact_cards_provider(sid: str, agent: str | None = None) -> list[dict]:
        return pending_cards(container, sid, agent)

    def skills_provider(agent: str | None = None) -> list[dict]:
        a = container.resolve(agent) or container.default_agent
        return portal_skill_list(
            a.config.skill_dirs,
            set(a.config.skill_allowlist) if a.config.skill_allowlist else None,
        )

    def conversations_provider(agent: str | None = None) -> list[dict]:
        a = container.resolve(agent)
        return a.conversations_snapshot() if a else []

    def interactive_conversations_provider(agent: str | None = None) -> list[dict]:
        # conversations_snapshot() already drops email + scratch; the extra
        # filter drops scheduled-task transcripts (interactive only).
        return [
            c for c in conversations_provider(agent)
            if not str(c.get("session_id", "")).startswith("sched:")
        ]

    # Register channels
    channels = {}
    ws_host = os.environ.get("WS_HOST", "127.0.0.1")
    ws_port = int(os.environ.get("WS_PORT", "8765"))
    # Container-shared paths (the pairing token, uploads, email state) live
    # under config.shared_dir; for the legacy layout that is context/ itself.
    shared_dir = Path(config.shared_dir)
    # Absolute, like the channels' historical os.getcwd()-based default, so
    # staged attachment paths keep their shape.
    uploads_dir = str((Path(config.repo_root) / shared_dir / "uploads").resolve())
    ws_token_path = shared_dir / ".ws-token"
    ws_pairing_token = _ensure_ws_token(ws_token_path)
    ws_allowed_origins_env = os.environ.get("WS_ALLOWED_ORIGINS", "").strip()
    if ws_allowed_origins_env:
        ws_allowed_origins = frozenset(
            o.strip() for o in ws_allowed_origins_env.split(",") if o.strip()
        )
    else:
        ws_allowed_origins = None  # channel default (localhost set)
    ws = WebSocketChannel(
        in_queue, host=ws_host, port=ws_port, model=config.model,
        persona=manifest.default_agent.persona,
        cancel_session=container.request_cancel,
        allowed_origins=ws_allowed_origins,
        pairing_token=ws_pairing_token,
        uploads_dir=uploads_dir,
        project_root=str(config.repo_root),
        agents=container.describe(),
    )
    channels["cli"] = ws

    # Email channel (conditional)
    email_config = EmailChannelConfig.from_env(os.environ, shared_dir)
    if email_config.enabled:
        if not email_config.user or not email_config.password:
            logger.error("EMAIL_ENABLED=true but FASTMAIL_USER or FASTMAIL_PASSWORD is unset; skipping email channel")
        else:
            email_channel = EmailChannel(
                in_queue, email_config, agent_addresses=manifest.email_addresses,
            )
            channels["email"] = email_channel
            logger.info("Email channel enabled for inbox %s (poll every %ds)",
                        email_config.inbox, email_config.poll_interval_sec)

    # Portal channel (conditional)
    portal_url = os.environ.get("CURUNIR_PORTAL_URL", "").strip()
    portal_token = os.environ.get("CURUNIR_PORTAL_TOKEN", "").strip()
    if portal_url and portal_token:
        portal_channel = PortalChannel(
            in_queue=in_queue,
            url=portal_url,
            token=portal_token,
            history_provider=history_provider,
            skills_provider=skills_provider,
            shared_fact_cards_provider=shared_fact_cards_provider,
            conversations_provider=conversations_provider,
            cancel_session=container.request_cancel,
            uploads_dir=uploads_dir,
            project_root=str(config.repo_root),
            config=config,
            agent_configs=configs,
        )
        channels["portal"] = portal_channel
        logger.info("Portal channel enabled for %s", portal_url)
        # One-shot boot snapshot of what the Skills panel will show, so a
        # deployment can be diagnosed from logs alone (issue #342). The
        # provider above recomputes this live per request; this is the same
        # computation, logged once. `allowlist=none (unfiltered)` ⇒ persona
        # not applied (check CURUNIR_PERSONA); correct allowlist but
        # out-of-persona skills present ⇒ image predates the allowlist wiring.
        _panel = portal_skill_list(
            config.skill_dirs,
            set(config.skill_allowlist) if config.skill_allowlist else None,
        )
        logger.info(
            "Portal skills panel: %d skill(s) [persona=%s, allowlist=%s]: %s",
            len(_panel), persona_name,
            f"{len(config.skill_allowlist)} skills"
            if config.skill_allowlist else "none (unfiltered)",
            ", ".join(s["name"] for s in _panel),
        )

    # Local web console (conditional). Loopback-bound, operator-only; reuses
    # the same .ws-token pairing token and Origin allowlist as the WS channel.
    local_web_config = LocalWebConfig.from_env(os.environ)
    if local_web_config.enabled:
        local_web_channel = LocalWebChannel(
            in_queue=in_queue,
            config=config,
            host=local_web_config.host,
            port=local_web_config.port,
            model=config.model,
            persona=manifest.default_agent.persona,
            uploads_dir=uploads_dir,
            cancel_session=container.request_cancel,
            allowed_origins=ws_allowed_origins,
            pairing_token=ws_pairing_token,
            history_provider=history_provider,
            skills_provider=skills_provider,
            shared_fact_cards_provider=shared_fact_cards_provider,
            conversations_provider=interactive_conversations_provider,
            agents=container.describe(),
            agent_configs=configs,
            # Eager document ingestion on upload (docs/document-ingestion.md):
            # one tool-less LLM pass writes <path>.card.md; the SPA blocks
            # submit until the card frame lands.
            ingest=lambda path: ingest_document(path, config, usage_store=usage_store),
            doc_card_min_bytes=int(os.environ.get("DOC_CARD_MIN_BYTES", "50000")),
        )
        channels["local_web"] = local_web_channel
        logger.info(
            "Local web console enabled on http://%s:%d/?token=%s",
            local_web_config.host, local_web_config.port, ws_pairing_token,
        )

    # Cross-container lists. Checked once every channel is known: a
    # user_delivery channel must be enabled, and a private container
    # (outbound: [user]) may not run email with an open allowlist.
    check_airtight(
        manifest,
        enabled_channels=set(channels),
        email_enabled="email" in channels,
        email_restrict_outbound=email_config.restrict_outbound,
        email_allowed_senders=email_config.allowed_senders,
    )
    # The peer listener exists only when `inbound` names a container; with
    # inbound: [user] no port is opened. It is never put in `channels`: it
    # has no send(), and a handoff enters on the user_delivery channel, so
    # the answer goes to the user and never back to the sender.
    peer_channel = None
    if manifest.inbound_containers:
        delivery_address: dict = {}
        if manifest.user_delivery == "email":
            if not email_config.allowed_senders:
                raise ValueError(
                    "user_delivery is email but EMAIL_ALLOWED_SENDERS is empty, "
                    "so a handoff answer has no user address to go to"
                )
            delivery_address = {
                "to": email_config.allowed_senders[0],
                "subject": "Handoff",
                "new_thread": True,
            }
        peer_channel = PeerChannel(
            in_queue, manifest,
            host=os.environ.get("PEER_HOST", "127.0.0.1"),
            port=int(os.environ.get("PEER_PORT", "8767")),
            delivery_address=delivery_address,
        )

    extraction_interval = int(os.environ.get("EXTRACTION_INTERVAL_SEC", "60"))
    dreaming_interval = int(os.environ.get("DREAMING_INTERVAL_SEC", "86400"))

    # Background loops. All three default to on, so a normal boot is
    # unchanged; an eval boot (`set -a; source .env.eval; set +a`) turns them
    # off so the instance under test does nothing but answer the harness — no
    # background LLM calls or context/memory/ writes racing the run.
    extraction_enabled = os.environ.get("MEMORY_EXTRACTION_ENABLED", "true").lower() == "true"
    dreaming_enabled = os.environ.get("DREAMING_ENABLED", "true").lower() == "true"
    scheduler_enabled = os.environ.get("SCHEDULER_ENABLED", "true").lower() == "true"
    logger.info(
        "Background loops: extraction=%s dreaming=%s scheduler=%s",
        extraction_enabled, dreaming_enabled, scheduler_enabled,
    )

    logger.info("Starting %d channel(s): %s", len(channels), ", ".join(channels.keys()))

    # Start all channels, the routers, one worker per agent, and the loops.
    # Inbound: channels → in_queue → route_inbound → per-agent queue →
    # agent_worker. A long turn in one agent no longer blocks the others.
    all_agents = list(container.agents.values())
    async with asyncio.TaskGroup() as tg:
        for channel in channels.values():
            tg.create_task(channel.start())
        if peer_channel is not None:
            tg.create_task(peer_channel.start())
        tg.create_task(route_outbound(out_queue, channels))
        tg.create_task(route_inbound(in_queue, container, out_queue))
        for name, a in container.agents.items():
            tg.create_task(agent_worker(a, container.queues[name], out_queue))
        if curator is not None:
            tg.create_task(purge_hourly(curator))
        if extraction_enabled:
            tg.create_task(periodic_extraction(all_agents, extraction_interval))
        if dreaming_enabled:
            tg.create_task(periodic_dreaming(all_agents, dreaming_interval))
        if scheduler_enabled:
            for a in all_agents:
                tg.create_task(run_scheduler(a))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError):
        pass
