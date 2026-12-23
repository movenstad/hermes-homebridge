"""hermes-homebridge: control Homebridge accessories from Hermes.

Talks to the Homebridge UI (homebridge-config-ui-x) REST API. Hermes loads ``plugin``: four tools
in the ``homebridge`` toolset, the ``/homebridge`` slash command and a bundled skill.
"""

from .homebridge.tools import plugin

__all__ = ["plugin"]
