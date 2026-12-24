"""Quoravolt checks what an AI agent is about to do: allow, ask or block."""
from typing import TYPE_CHECKING

from .approvals import Queue, QueueError, Request
from .engine import Action, Decision, decide
from .gate import Gate, Review
from .rules import Rules, RulesError, load_rules
from .scrub import scrub, scrub_value

if TYPE_CHECKING:
    from .decorator import NotAllowed, guard

__version__ = "0.1.0.dev0"
__all__ = ["Action", "Decision", "Gate", "NotAllowed", "Queue", "QueueError", "Request", "Review", "Rules", "RulesError", "decide", "guard", "load_rules", "scrub", "scrub_value"]


def __getattr__(name: str):
    """Load @guard when it is first used. The Claude Code hook starts often and does not need it."""
    if name in ("NotAllowed", "guard"):
        from . import decorator
        return getattr(decorator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
