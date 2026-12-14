# src/skills.py
import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_TRUTHY = {"true", "1", "yes", "on"}

# Path placeholders in skill/persona markdown. ``{{context}}`` is the agent's
# private context dir and ``{{shared}}`` the container's shared area (see
# AgentConfig.path_vars). Only these two names are substituted; any other
# ``{{...}}`` (docker --format templates, run-file templates) is left alone.
_PATH_PLACEHOLDER = re.compile(r"\{\{\s*(context|shared)\s*\}\}")

# Rendering with no explicit values yields the legacy single-agent layout,
# which is byte-identical to the literals the markdown carried before the
# placeholders existed.
_LEGACY_PATH_VARS = {"context": "context", "shared": "context"}


def render_paths(text: str, paths: dict[str, str] | None = None) -> str:
    """Substitute ``{{context}}`` / ``{{shared}}`` in prompt markdown.

    ``paths`` is ``AgentConfig.path_vars``; ``None`` renders the legacy
    layout (both ``context``). Called wherever markdown enters a prompt:
    ``load_skill`` and ``build_static_prompt``.
    """
    if "{{" not in text:
        return text
    values = paths if paths is not None else _LEGACY_PATH_VARS
    return _PATH_PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    portal_summary: str | None = None
    portal_starter: bool = False
    hidden: bool = False


def load_registry(
    skill_dirs: list[Path], allowlist: set[str] | None = None
) -> dict[str, Skill]:
    """Scan skill dirs in order and return enabled skills keyed by name.

    On name collision, first-seen wins — so passing [system_dir, user_dir]
    makes system skills shadow user skills. Missing dirs are silently skipped.
    Skills with `disabled: true` or missing `name`/`description` are excluded.
    Skills with `hidden: true` are kept in the registry but flagged so that
    `build_skill_manifest` omits them from the agent's system prompt.

    When `allowlist` is given, the registry is filtered down to only those
    skill names (an absolute persona allowlist) plus the sub-skills nested
    under an allowed skill's directory; names in the allowlist that match no
    discovered skill are logged as warnings. `None` leaves the
    registry unfiltered.
    """
    registry: dict[str, Skill] = {}
    for skills_dir in skill_dirs:
        if not skills_dir.exists():
            continue

        for skill_file in sorted(skills_dir.rglob("SKILL.md")):
            fm = parse_frontmatter(skill_file.read_text())
            if "name" not in fm or "description" not in fm:
                continue
            if fm.get("disabled", "").lower() in _TRUTHY:
                logger.info("skipping disabled skill: %s", fm["name"])
                continue
            name = fm["name"]
            if name in registry:
                logger.warning(
                    "skill '%s' at %s shadowed by earlier entry at %s",
                    name,
                    skill_file,
                    registry[name].path,
                )
                continue
            registry[name] = Skill(
                name=name,
                description=fm["description"],
                path=skill_file,
                portal_summary=fm.get("portal_summary") or None,
                portal_starter=fm.get("portal_starter", "").lower() in _TRUTHY,
                hidden=fm.get("hidden", "").lower() in _TRUTHY,
            )
    if allowlist is not None:
        for unknown in sorted(allowlist - registry.keys()):
            logger.warning(
                "persona allowlist names unknown skill '%s'", unknown
            )
        # An allowed skill brings its nested sub-skills (a SKILL.md under its
        # own directory, e.g. onboarding/profile): the parent loads them by
        # name, so a persona that allows the parent must be able to reach them.
        allowed_dirs = [
            v.path.parent for k, v in registry.items() if k in allowlist
        ]
        registry = {
            k: v
            for k, v in registry.items()
            if k in allowlist
            or any(d in v.path.parents for d in allowed_dirs)
        }
    return registry


def build_skill_manifest(
    skill_dirs: list[Path],
    allowlist: set[str] | None = None,
    announce: bool = True,
) -> str:
    """Return markdown table of catalog skills (name + description).

    Skills flagged `hidden: true` are omitted — they stay in the registry
    (loadable, slash-forceable) but the agent won't route to them on its own.
    `allowlist` is forwarded to `load_registry` to scope the manifest to a
    persona's allowed skills. `announce=False` skips the listing log lines
    (the per-conversation rebuild; the boot-time build logs them once).
    """
    registry = load_registry(skill_dirs, allowlist)
    catalog = [s for s in registry.values() if not s.hidden]
    if not catalog:
        if announce:
            logger.info("no catalog skills found in %s", [str(d) for d in skill_dirs])
        return ""

    if announce:
        logger.info("manifest lists %d skills: %s",
                    len(catalog), ", ".join(s.name for s in catalog))

    lines = [
        "## Available Skills",
        "Load any skill below by name with the `load_skill` tool (or "
        "`/<skill-name>`) — do not `find`/`ls`/`grep` the filesystem to "
        "locate its `SKILL.md`.",
        "",
        "| Skill | When to Use |",
        "|-------|-------------|",
    ]
    for skill in sorted(catalog, key=lambda s: s.name):
        lines.append(f"| {skill.name} | {skill.description} |")
    return "\n".join(lines)


def _display_name(name: str) -> str:
    """Derive a user-facing label: 'investment-memo' -> 'Investment memo'."""
    words = name.replace("-", " ").replace("_", " ")
    return words[:1].upper() + words[1:]


def portal_skill_list(
    skill_dirs: list[Path], allowlist: set[str] | None = None
) -> list[dict]:
    """User-facing skills for the portal Skills panel.

    Returns skills that set `portal_summary`, sorted by name. Each entry:
    {name, display_name, summary, starter}.

    Two independent portal gates:
    - `portal_summary` — browse-panel gate. A skill appears in the Skills
      panel only if it sets `portal_summary`; `summary` is that value.
    - `portal_starter` — empty-page starter gate, surfaced as `starter`.
      The empty-state "What would you like to do?" rows filter on this.

    Starters are a subset of the browse panel: a skill that sets
    `portal_starter` without `portal_summary` is excluded entirely (and a
    warning is logged). `hidden` skills are excluded regardless. `allowlist`
    forwards to `load_registry` so a persona's panel matches its allowlist.
    """
    registry = load_registry(skill_dirs, allowlist)
    out = []
    for skill in registry.values():
        if skill.hidden:
            continue
        if not skill.portal_summary:
            if skill.portal_starter:
                logger.warning(
                    "skill '%s' sets portal_starter but lacks portal_summary; "
                    "excluded from portal",
                    skill.name,
                )
            continue
        out.append({
            "name": skill.name,
            "display_name": _display_name(skill.name),
            "summary": skill.portal_summary,
            "starter": skill.portal_starter,
        })
    out.sort(key=lambda s: s["name"])
    return out


def load_skill(
    name: str,
    skill_dirs: list[Path],
    allowlist: set[str] | None = None,
    paths: dict[str, str] | None = None,
) -> str:
    """Load full SKILL.md content by name, honoring registry shadowing rules.

    `allowlist` forwards to `load_registry` so a persona's skill allowlist is
    absolute: skills outside it cannot be loaded via this entry point — which
    is what backs the agent's `load_skill` tool and the `/<skill>` slash
    command. Without this, the persona only hides skills from the catalog
    while still letting the agent reach for them.

    `paths` (``AgentConfig.path_vars``) renders the ``{{context}}`` /
    ``{{shared}}`` placeholders; ``None`` renders the legacy layout.

    The text ends with a line naming the skill's directory, as the registry holds
    it: a skill's files (``references/...``, scripts) sit next to its SKILL.md, and
    a model told only "in this skill's directory" looks in the wrong folder. The
    line goes last, not first, because the frontmatter must stay at the start
    (``parse_frontmatter`` and the agent's ``tools:`` unlock read it from here).
    """
    registry = load_registry(skill_dirs, allowlist)
    skill = registry.get(name)
    if skill is None:
        return f"Skill not found: {name}"
    text = render_paths(skill.path.read_text(), paths)
    return f"{text.rstrip()}\n\n{skill_dir_line(skill)}\n"


def skill_dir_line(skill: "Skill") -> str:
    return (f"This skill's directory: {skill.path.parent}/. "
            "Relative paths in it, such as `references/patterns.md`, are inside that directory.")


def parse_frontmatter(text: str) -> dict:
    """Extract YAML frontmatter from markdown."""
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    fm = parts[1]
    result = {}
    for line in fm.strip().splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            result[key.strip()] = value.strip().strip("'\"")
    return result
