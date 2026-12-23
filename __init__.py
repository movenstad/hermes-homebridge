"""hermes-homebridge: control Homebridge accessories from Hermes.

Talks to the Homebridge UI (homebridge-config-ui-x) REST API. Registers four tools in the
``homebridge`` toolset, the ``/homebridge`` slash command and a bundled skill.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .homebridge import schemas
from .homebridge.settings import Settings, is_configured
from .homebridge.tools import make_handlers, slash_command

logger = logging.getLogger(__name__)

TOOLSET = "homebridge"


def register(ctx):
    settings = Settings(ctx)
    handlers = make_handlers(settings)

    def check() -> bool:
        try:
            return is_configured(settings)
        except Exception:  # a check_fn must not raise; /homebridge shows the error itself
            return False

    for schema, emoji in (
        (schemas.HB_LIST_ACCESSORIES, "🏠"),
        (schemas.HB_GET_ACCESSORY, "🏠"),
        (schemas.HB_SET, "💡"),
        (schemas.HB_SET_MANY, "💡"),
    ):
        ctx.register_tool(
            name=schema["name"],
            toolset=TOOLSET,
            schema=schema,
            handler=handlers[schema["name"]],
            check_fn=check,
            emoji=emoji,
        )

    ctx.register_command(
        "homebridge",
        lambda raw_args="": slash_command(settings, raw_args),
        description="Show Homebridge accessories and their state",
        args_hint="[name filter]",
    )

    skill = Path(__file__).parent / "skills" / "homebridge" / "SKILL.md"
    try:
        ctx.register_skill(
            "homebridge",
            skill,
            description="Use when controlling Homebridge/HomeKit accessories. Characteristic names and values.",
        )
    except Exception as exc:  # a missing skill must not disable the tools
        logger.warning("hermes-homebridge: could not register bundled skill: %s", exc)
