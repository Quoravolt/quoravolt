import asyncio
import threading
from decimal import Decimal

import pytest
from chat import make_gate

from quoravolt import NotAllowed, Queue, decorator, guard, setup
from quoravolt.messenger import Message, Messenger
from quoravolt.rules import parse_rules


def refunder(gate, calls, **options):
    @guard(gate=gate, **options)
    def create_refund(customer, amount=5, **more):
        """Pay a customer back."""
        calls.append((customer, amount))
        return f"refunded {amount}"
    return create_refund


def test_an_approved_call_runs_and_returns(tmp_path):
    gate, calls = make_gate(tmp_path), []
    refund = refunder(gate, calls)
    assert refund("sam", amount=Decimal("1200.50")) == "refunded 1200.50" and len(calls) == 1
    assert refund.__name__ == "create_refund" and refund.__doc__
    asked = gate.messenger.asked[0]
    assert '"amount": "1200.50", "customer": "sam"' in asked.summary and gate.queue.get(asked.id).status == "succeeded"


@pytest.mark.parametrize("word,seconds,why", [("no", 20, "said no"), ("", 0.2, "in time")])
def test_a_refused_call_does_not_run(tmp_path, word, seconds, why):
    calls = []
    with pytest.raises(NotAllowed, match=why):
        refunder(make_gate(tmp_path, word, seconds=seconds), calls)("sam")
    assert not calls


def test_safe_and_blocked_calls_do_not_ask(tmp_path):
    gate = make_gate(tmp_path)
    assert guard(lambda id: id, name="get_order", gate=gate)(7) == 7
    with pytest.raises(NotAllowed, match="sql.drop"):
        guard(lambda sql: 1, name="run", gate=gate)("DROP TABLE users")
    assert not gate.messenger.asked


def test_amount_limits_see_defaults_and_extra_arguments(tmp_path):
    rules = parse_rules('[[tool]]\nmatch = "*refund*"\namount_field = "amount"\nask_above = 200\nblock_above = 5000')
    gate, calls = make_gate(tmp_path, rules=rules), []
    refunder(gate, calls)("sam")
    assert not gate.messenger.asked
    with pytest.raises(NotAllowed):
        guard(lambda **more: 1, name="refund", gate=gate)(amount=9000)
    refunder(gate, calls)("sam", 300)
    assert len(gate.messenger.asked) == 1


def test_a_failing_function_is_recorded_as_uncertain(tmp_path):
    gate = make_gate(tmp_path)

    @guard(gate=gate)
    def send_money():
        raise ZeroDivisionError
    with pytest.raises(ZeroDivisionError):
        send_money()
    assert gate.queue.get(gate.messenger.asked[0].id).status == "uncertain"


def test_arguments_changed_while_waiting_stop_the_call(tmp_path):
    gate, calls, people = make_gate(tmp_path), [], ["sam"]
    ask = gate.messenger.ask
    gate.messenger.ask = lambda request: (people.append("everyone"), ask(request))
    with pytest.raises(NotAllowed, match="changed"):
        refunder(gate, calls)(people)
    assert not calls


def test_async_functions(tmp_path):
    gate = make_gate(tmp_path)

    @guard(gate=gate)
    async def send_mail(to):
        return f"sent {to}"

    async def both():
        return await asyncio.gather(send_mail("a"), send_mail("b"))
    assert asyncio.run(both()) == ["sent a", "sent b"] and len(gate.messenger.asked) == 2


def test_a_cancelled_async_call_never_runs(tmp_path):
    gate, calls = make_gate(tmp_path, ""), []

    @guard(gate=gate)
    async def send_mail():
        calls.append(1)

    async def main():
        task = asyncio.create_task(send_mail())
        await asyncio.to_thread(gate.messenger.seen.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(main())
    assert not calls and gate.queue.get(gate.messenger.asked[0].id).status == "expired"


def test_generators_are_refused_and_no_connection_means_no_call(tmp_path, monkeypatch):
    with pytest.raises(TypeError):
        @guard
        def stream():
            yield 1
    monkeypatch.setattr(setup, "HOME", tmp_path)
    monkeypatch.setattr(decorator, "_gate", None)
    with pytest.raises(NotAllowed, match="not connected"):
        guard(lambda: 1, name="get_x")()


def test_threads_in_one_program_never_listen_at_the_same_time(tmp_path):
    """Telegram refuses two listeners, so calls waiting together must take turns."""
    listening, overlaps, lock, inbox = [], [], threading.Lock(), []

    class Channel:
        name = account = "chat"

        def send(self, conversation, text):
            if text.startswith("Approval needed"):
                inbox.append(Message("me", "chat", f"ok {text.split()[2]}"))

        def poll(self, position, seconds):
            with lock:
                overlaps.extend(listening)
                listening.append(1)
            threading.Event().wait(0.05)
            with lock:
                listening.pop()
            return inbox[position:], len(inbox)

    gate, calls = make_gate(tmp_path), []
    gate.messenger = Messenger(Queue(tmp_path / "queue.db"), Channel(), sleep=lambda s: threading.Event().wait(0.02))
    threads = [threading.Thread(target=refunder(gate, calls), args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert len(calls) == 6 and not overlaps
