import multiprocessing
import os
import sqlite3
import threading

import pytest

from quoravolt import Action, Gate, Queue, QueueError
from quoravolt.approvals import summarize
from quoravolt.rules import Rules, parse_rules

REFUND = Action("tool", "create_refund", {"amount": 1200})
ME = {"user": "telegram:1", "conversation": "chat:1"}


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def queue(tmp_path, clock):
    return Queue(tmp_path / "q" / "queue.db", clock)


def ask(queue, action=REFUND, key="k1", **extra):
    return queue.propose(action, "because", key=key, approver=ME["user"], conversation=ME["conversation"], **extra)


def test_approve_runs_exactly_once(queue):
    request = ask(queue)
    assert not queue.claim(request.id, REFUND)  # Not approved yet.
    assert queue.reply(f"ok {request.code}", **ME).message.endswith("approved.")
    assert queue.claim(request.id, REFUND)
    assert not queue.claim(request.id, REFUND)
    assert queue.finish(request.id, succeeded=True) and queue.get(request.id).status == "succeeded"
    assert not queue.finish(request.id, succeeded=False)
    assert "Nothing changed" in queue.reply(f"ok {request.code}", **ME).message
    assert not queue.claim(request.id, REFUND)


def test_no_means_no(queue):
    request = ask(queue)
    queue.reply(f"NO {request.code.lower()}!", **ME)
    queue.reply(f"ok {request.code}", **ME)
    assert queue.get(request.id).status == "cancelled" and not queue.claim(request.id, REFUND)


def test_approval_only_fits_the_exact_action(queue):
    request = ask(queue)
    queue.reply(f"ok {request.code}", **ME)
    assert not queue.claim(request.id, Action("tool", "create_refund", {"amount": 1201}))
    assert queue.claim(request.id, REFUND)


@pytest.mark.parametrize("who", [
    {"user": "telegram:2", "conversation": "chat:1"}, {"user": "telegram:1", "conversation": "chat:2"},
    {"user": "slack:1", "conversation": "chat:1"},
])
def test_wrong_person_or_chat_is_refused_and_logged(queue, who):
    request = ask(queue)
    wrong = queue.reply(f"ok {request.code}", **who)
    unknown = queue.reply(f"ok {'0000' if request.code != '0000' else '1111'}", **ME)
    assert wrong.message.split()[:8] == unknown.message.split()[:8]  # Does not reveal that the code exists.
    assert queue.get(request.id).status == "pending"
    with sqlite3.connect(queue.path) as db:
        assert db.execute("SELECT detail FROM log WHERE event='rejected_reply' AND request_id=?", (request.id,)).fetchone()
    db.close()


@pytest.mark.parametrize("text", ["ok", "ok {0} thanks", "please ok {0}", "ok {0}\nno {0}", "ok{0}", "yes {0}", "> ok {0}", "ok {0}0"])
def test_only_exact_replies_count(queue, text):
    request = ask(queue)
    assert not queue.reply(text.format(request.code), **ME).handled
    assert queue.get(request.id).status == "pending"


def test_silence_expires(queue, clock):
    request = ask(queue)
    clock.now += 300
    assert "already expired" in queue.reply(f"ok {request.code}", **ME).message
    assert queue.get(request.id).status == "expired" and not queue.claim(request.id, REFUND)


def test_approval_goes_stale(queue, clock):
    request = ask(queue)
    clock.now += 299
    queue.reply(f"ok {request.code}", **ME)
    clock.now += 59
    assert queue.get(request.id).status == "approved"
    clock.now += 1
    assert not queue.claim(request.id, REFUND) and queue.get(request.id).status == "expired"


def test_a_run_that_never_reports_back_is_uncertain(queue, clock):
    request = ask(queue)
    queue.reply(f"ok {request.code}", **ME)
    assert queue.claim(request.id, REFUND)
    clock.now += 3600
    assert queue.get(request.id).status == "uncertain" and not queue.claim(request.id, REFUND)


def test_same_key_is_the_same_request(queue):
    assert ask(queue).id == ask(queue).id
    with pytest.raises(QueueError):
        ask(queue, Action("sql", "DROP TABLE a"))


def test_old_codes_are_not_reused_too_soon(queue, clock, monkeypatch):
    codes = iter(["aaaa", "aaaa", "bbbb", "aaaa"])
    monkeypatch.setattr("quoravolt.approvals.secrets.token_hex", lambda n: next(codes) if n == 2 else os.urandom(n).hex())
    assert ask(queue, key="1").code == "AAAA"
    assert ask(queue, key="2").code == "BBBB"
    clock.now += 86401
    assert ask(queue, key="3").code == "AAAA"


def test_summary_hides_secrets_and_shows_tricks():
    text = summarize(Action("bash", "echo \u202egnp.exe \x1b[2K sk-" + "a1B2" * 8))
    assert "\\u202e" in text and "\\u001b" in text and "a1B2" not in text
    long = summarize(Action("bash", "a" * 5000 + "END"))
    assert "characters not shown" in long and long.endswith("END")


def test_the_file_holds_no_raw_secrets(queue):
    secret = "sk-" + "a1B2" * 8
    ask(queue, Action("tool", "x", {"key": secret}))
    assert secret.encode() not in queue.path.read_bytes()


# --- several processes ------------------------------------------------------------------------------

def _claim(path, request_id, start, results):
    queue = Queue(path)
    start.wait()
    results.put(queue.claim(request_id, REFUND))


def _claim_and_die(path, request_id):
    assert Queue(path).claim(request_id, REFUND)
    os._exit(9)


def test_one_winner_between_processes(tmp_path):
    queue = Queue(tmp_path / "queue.db")
    spawn = multiprocessing.get_context("spawn")
    request = ask(queue)
    queue.reply(f"ok {request.code}", **ME)
    start, results = spawn.Event(), spawn.Queue()
    workers = [spawn.Process(target=_claim, args=(queue.path, request.id, start, results)) for _ in range(4)]
    for worker in workers:
        worker.start()
    start.set()
    won = [results.get(timeout=30) for _ in workers]
    for worker in workers:
        worker.join()
    assert sorted(won) == [False, False, False, True]


def test_one_winner_between_many_threads(tmp_path):
    queue = Queue(tmp_path / "queue.db")
    for round_number in range(10):
        request = ask(queue, key=str(round_number))
        barrier, won = threading.Barrier(8), []

        def race(n):
            barrier.wait()
            queue.reply(f"{'ok' if n % 2 else 'no'} {request.code}", **ME)
            won.append(queue.claim(request.id, REFUND))

        threads = [threading.Thread(target=race, args=(n,)) for n in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        approved = queue.get(request.id).status == "running"
        assert len(won) == 8 and sum(won) == approved


def test_a_killed_process_never_leads_to_a_second_run(tmp_path):
    queue = Queue(tmp_path / "queue.db")
    request = ask(queue)
    queue.reply(f"ok {request.code}", **ME)
    worker = multiprocessing.get_context("spawn").Process(target=_claim_and_die, args=(queue.path, request.id))
    worker.start()
    worker.join()
    assert worker.exitcode == 9
    restarted = Queue(queue.path)
    assert restarted.get(request.id).status == "running" and not restarted.claim(request.id, REFUND)
    assert ask(restarted).id == request.id  # Retrying the same attempt does not ask again.


# --- the gate ---------------------------------------------------------------------------------------

LIMITS = parse_rules("""
[limits]
calls_per_minute = 5
[[tool]]
match = "*refund*"
amount_field = "amount"
ask_above = 500
hourly_limit = 1000
""")


@pytest.fixture
def gate(queue):
    return Gate(LIMITS, queue, approver=ME["user"], conversation=ME["conversation"])


def refund(amount):
    return Action("tool", "create_refund", {"amount": amount})


def answer(gate, review, action, word="ok"):
    gate.queue.reply(f"{word} {review.request.code}", **ME)
    return gate.permit(review, action)


def test_gate_basics(gate):
    review = gate.review(Action("bash", "ls"), session="s", key="1")
    assert review.outcome == "allow" and gate.permit(review, Action("bash", "ls"))
    drop = Action("sql", "DROP TABLE a")
    review = gate.review(drop, session="s", key="2")
    assert review.outcome == "block" and review.request is None and not gate.permit(review, drop)
    review = gate.review(refund(600), session="s", key="3")
    assert review.outcome == "ask" and answer(gate, review, refund(600))
    assert not gate.permit(review, refund(600))


def test_gate_waits_for_the_answer(gate):
    review = gate.review(refund(600), session="s", key="1")
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 3:
            gate.queue.reply(f"ok {review.request.code}", **ME)

    assert gate.permit(review, refund(600), sleep=sleep) and len(naps) == 3


def test_gate_gives_up_when_nobody_answers(gate, clock):
    review = gate.review(refund(600), session="s", key="1")
    assert not gate.permit(review, refund(600), sleep=lambda s: setattr(clock, "now", clock.now + 60))


def test_many_small_refunds_trip_the_hourly_limit(gate, clock):
    outcomes = []
    for n in range(3):
        clock.now += 20
        outcomes.append(gate.review(refund(450), session=f"s{n}", key="k").outcome)
    assert outcomes == ["allow", "allow", "ask"]
    # Everything else on that limit is refused, without another message, even from a new session.
    paused = gate.review(refund(1), session="new", key="k")
    assert paused.decision.rules == ("limit.paused",) and paused.request is None
    assert gate.review(Action("bash", "ls"), session="s0", key="k2").outcome == "allow"


def test_approving_over_the_limit_covers_one_action_only(gate, clock):
    for n in range(2):
        gate.review(refund(450), session="s", key=str(n))
    over = gate.review(refund(450), session="s", key="over")
    assert answer(gate, over, refund(450))
    assert gate.review(refund(450), session="s", key="next").decision.rules == ("limit.amount",)
    clock.now += 3601
    assert gate.review(refund(450), session="s", key="later").outcome == "allow"


def test_refused_amounts_are_not_counted(gate):
    review = gate.review(refund(900), session="s", key="1")
    assert not answer(gate, review, refund(900), "no")
    assert gate.review(refund(450), session="s", key="2").outcome == "allow"


def test_runaway_loop_pauses_one_session(gate, clock):
    ls = Action("bash", "ls")
    outcomes = [gate.review(ls, session="s", key=str(n)) for n in range(8)]
    assert [r.outcome for r in outcomes] == ["allow"] * 5 + ["ask", "block", "block"]
    assert gate.review(ls, session="other", key="1").outcome == "allow"
    assert answer(gate, outcomes[5], ls)
    assert gate.review(ls, session="s", key="9").outcome == "allow"


def test_refusing_a_runaway_loop_keeps_it_paused(gate, clock):
    ls = Action("bash", "ls")
    review = [gate.review(ls, session="s", key=str(n)) for n in range(6)][-1]
    assert not answer(gate, review, ls, "no")
    clock.now += 599
    assert gate.review(ls, session="s", key="a").outcome == "block"
    clock.now += 1
    assert gate.review(ls, session="s", key="b").outcome == "allow"


def test_hammering_on_blocked_actions_also_trips(gate):
    drop = Action("sql", "DROP TABLE a")
    [gate.review(drop, session="s", key=str(n)) for n in range(5)]
    assert gate.review(Action("bash", "ls"), session="s", key="x").decision.rules == ("limit.calls",)


def test_every_reason_is_shown(gate):
    [gate.review(Action("bash", "ls"), session="s", key=str(n)) for n in range(5)]
    review = gate.review(refund(1200), session="s", key="big")
    assert review.decision.rules == ("limit.calls", "limit.amount", "tool.amount")
    assert review.request.reason.count(". ") >= 2


def test_retrying_one_attempt_is_counted_once(gate):
    first = gate.review(refund(600), session="s", key="1")
    for _ in range(10):
        again = gate.review(refund(600), session="s", key="1")
        assert again.request.id == first.request.id
    assert answer(gate, first, refund(600))
    assert not gate.permit(again, refund(600))


def test_queue_failures_block(gate, monkeypatch):
    def broken():
        raise sqlite3.OperationalError("disk full")
    review = gate.review(refund(600), session="s", key="1")
    monkeypatch.setattr(gate.queue, "transaction", broken)
    assert gate.review(Action("bash", "ls"), session="s", key="2").decision.rules == ("guard.error",)
    assert not gate.permit(review, refund(600))


def test_limits_can_be_turned_off(queue):
    assert Rules().calls_per_minute == 50 and parse_rules("[limits]\ncalls_per_minute = 0").calls_per_minute is None
    gate = Gate(parse_rules("[limits]\ncalls_per_minute = 0"), queue, approver="a", conversation="c")
    assert {gate.review(Action("bash", "ls"), session="s", key=str(n)).outcome for n in range(60)} == {"allow"}
