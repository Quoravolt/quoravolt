"""@guard: checks a Python function each time an agent calls it.

    @guard
    def create_refund(customer: str, amount: float): ...

The call waits for approval when it needs one, and raises NotAllowed instead of
running if it is refused.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import secrets
import threading
from decimal import Decimal
from typing import Any, Callable

from . import setup
from .engine import Action
from .gate import Gate, Review
from .rules import ALLOW

_SESSION = f"python:{secrets.token_hex(8)}"
_lock = threading.Lock()
_gate: Gate | None = None


class NotAllowed(PermissionError):
    """The function did not run. The message says why and is safe to show to the agent."""


def _default_gate() -> Gate:
    global _gate
    with _lock:
        if _gate is None:
            try:
                _gate = setup.open_gate()
            except Exception as error:
                raise NotAllowed(f"Quoravolt could not start, so this did not run: {error}") from error
        return _gate


def _plain(value: Any) -> Any:
    """Arguments as JSON, for the rules and for the person deciding."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(name): _plain(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return repr(value)


def guard(function: Callable | None = None, *, name: str | None = None, session: str | None = None, gate: Gate | None = None):
    """Check every call. `name` is what your [[tool]] rules match; it defaults to the function's own name."""
    if function is None:
        return functools.partial(guard, name=name, session=session, gate=gate)
    if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function):
        raise TypeError("guard cannot check a generator, because its work starts after the call returns")
    signature = inspect.signature(function)

    def describe(args: tuple, kwargs: dict) -> Action:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        shown: dict[str, Any] = {}
        for parameter, value in bound.arguments.items():
            if signature.parameters[parameter].kind is inspect.Parameter.VAR_KEYWORD:
                shown |= {k: _plain(v) for k, v in value.items()}  # So a limit on "amount" also sees **{"amount": 5}.
            else:
                shown[parameter] = _plain(value)
        return Action("tool", name or function.__name__, shown)

    def begin(args: tuple, kwargs: dict) -> tuple[Gate, Action, Review]:
        action, used = describe(args, kwargs), gate or _default_gate()
        return used, action, used.review(action, session=session or _SESSION, key=secrets.token_hex(16))

    def allow(used: Gate, action: Action, review: Review) -> None:
        if not used.permit(review, action):
            raise NotAllowed(used.explain(review))

    def unchanged(used: Gate, action: Action, review: Review, args: tuple, kwargs: dict) -> None:
        """A list or object could have been altered while a person was deciding."""
        if review.outcome != ALLOW and describe(args, kwargs) != action:
            used.done(review, succeeded=False)
            raise NotAllowed("The arguments changed while waiting for approval, so this did not run.")

    if inspect.iscoroutinefunction(function):
        @functools.wraps(function)
        async def guarded(*args, **kwargs):
            used, action, review = await asyncio.to_thread(begin, args, kwargs)
            try:
                await asyncio.to_thread(allow, used, action, review)
            except asyncio.CancelledError:
                if review.request:
                    used.queue.withdraw(review.request.id, "cancelled by the agent")
                raise
            unchanged(used, action, review, args, kwargs)
            succeeded = False
            try:
                result = await function(*args, **kwargs)
                succeeded = True
                return result
            finally:
                used.done(review, succeeded=succeeded)
    else:
        @functools.wraps(function)
        def guarded(*args, **kwargs):
            used, action, review = begin(args, kwargs)
            allow(used, action, review)
            unchanged(used, action, review, args, kwargs)
            succeeded = False
            try:
                result = function(*args, **kwargs)
                succeeded = True
                return result
            finally:
                used.done(review, succeeded=succeeded)
    return guarded
