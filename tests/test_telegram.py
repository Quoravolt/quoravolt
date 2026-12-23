"""Runs the real client over HTTP against a small stand-in for Telegram's servers."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from quoravolt import Action, Gate, Queue, Rules, scrub
from quoravolt import cli, setup
from quoravolt.messenger import ChannelError, Messenger, TemporaryChannelError, request_text
from quoravolt.telegram import Telegram

TOKEN = "123456789:" + "AAfake-" * 5  # Not a real bot.
ME, CHAT = 42, 42
ACTION = Action("tool", "create_refund", {"amount": 1200})


class FakeTelegram:
    """Like the real one: messages stay until a later offset confirms them, and two pollers at once conflict."""

    def __init__(self):
        self.updates, self.sent, self.failures = [], [], []
        self.polling = self.conflicts = self.next_id = 0
        self.changed = threading.Condition()
        self.on_send = lambda text: None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, answer = fake.answer(self.path, body)
                data = json.dumps(answer).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except ConnectionError:
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def answer(self, path, body):
        method = path.rsplit("/", 1)[1]
        if path.split("/")[1] != "bot" + TOKEN:
            return 401, {"ok": False, "description": "Unauthorized"}
        if self.failures and self.failures[0][0] == method:
            return self.failures.pop(0)[1:]
        if method == "getMe":
            return 200, {"ok": True, "result": {"username": "my_test_bot"}}
        if method == "sendMessage":
            self.sent.append(body)
            self.on_send(body["text"])
            return 200, {"ok": True, "result": {}}
        with self.changed:
            if self.polling:
                self.conflicts += 1
                return 409, {"ok": False, "description": "Conflict: terminated by other getUpdates request"}
            self.polling += 1
            self.updates = [u for u in self.updates if u["update_id"] >= body["offset"]]
            self.changed.wait_for(lambda: self.updates, timeout=min(body["timeout"], 0.3))
            self.polling -= 1
            return 200, {"ok": True, "result": list(self.updates)}

    def say(self, text, user=ME, chat=CHAT, kind="private", **extra):
        with self.changed:
            self.next_id += 1
            self.updates.append({"update_id": self.next_id, "message": {
                "from": {"id": user, "first_name": "Sam", "username": "sam"}, "chat": {"id": chat, "type": kind}, "text": text, **extra}})
            self.changed.notify_all()


@pytest.fixture
def fake():
    fake = FakeTelegram()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def make_gate(fake, tmp_path, seconds=20):
    queue = Queue(tmp_path / "queue.db")
    messenger = Messenger(queue, Telegram(TOKEN, fake.url), sleep=lambda s: time.sleep(min(s, 0.05)))
    return Gate(Rules(), queue, approver=f"telegram:{ME}", conversation=f"telegram:{CHAT}", seconds=seconds, messenger=messenger)


def replying(fake, word="ok", **who):
    """Answer each request as soon as it arrives."""
    def on_send(text):
        if text.startswith("Approval needed"):
            fake.say(f"{word} {text.split()[2]}", **who)
    fake.on_send = on_send


@pytest.mark.parametrize("word,allowed", [("ok", True), ("no", False)])
def test_a_reply_decides(fake, tmp_path, word, allowed):
    gate = make_gate(fake, tmp_path)
    replying(fake, word)
    review = gate.review(ACTION, session="s", key="1")
    assert gate.permit(review, ACTION) is allowed
    assert not gate.permit(review, ACTION)
    texts = [m["text"] for m in fake.sent]
    assert len(texts) == 2 and "create_refund" in texts[0] and "1200" in texts[0]
    assert ("approved" in texts[1]) is allowed
    assert all(m["link_preview_options"] == {"is_disabled": True} and "parse_mode" not in m for m in fake.sent)


def test_strangers_and_groups_and_forwards_do_not_count(fake, tmp_path):
    gate = make_gate(fake, tmp_path, seconds=2)

    def on_send(text):
        if text.startswith("Approval needed"):
            ok = "ok " + text.split()[2]
            fake.say(ok, user=666, chat=666)
            fake.say(ok, user=666, chat=CHAT)
            fake.say(ok, user=ME, chat=-100, kind="group")
            fake.say(ok, forward_origin={"type": "user"})
            fake.say(ok + " please")
    fake.on_send = on_send
    review = gate.review(ACTION, session="s", key="1")
    assert not gate.permit(review, ACTION)
    assert gate.queue.get(review.request.id).status == "expired"
    assert {m["chat_id"] for m in fake.sent} == {CHAT}  # Strangers are never answered.
    assert "expired" in fake.sent[-1]["text"]


def test_two_agents_share_one_bot(fake, tmp_path):
    replying(fake)
    results = []

    def agent(n):
        gate = make_gate(fake, tmp_path)
        review = gate.review(ACTION, session=str(n), key="1")
        results.append(gate.permit(review, ACTION))

    agents = [threading.Thread(target=agent, args=(n,)) for n in range(4)]
    [a.start() for a in agents]
    [a.join(20) for a in agents]
    assert results == [True] * 4 and fake.conflicts == 0


def test_short_outages_are_survived(fake, tmp_path):
    busy = {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 1}}
    fake.failures = [("sendMessage", 429, busy), ("sendMessage", 502, {}), ("getUpdates", 500, {}),
                     ("getUpdates", 409, {"ok": False, "description": "Conflict: other getUpdates"})]
    replying(fake)
    gate = make_gate(fake, tmp_path)
    assert gate.permit(gate.review(ACTION, session="s", key="1"), ACTION)
    assert not fake.failures


def test_no_delivery_means_no_action(fake, tmp_path):
    fake.failures = [("sendMessage", 403, {"ok": False, "description": "Forbidden: bot was blocked by the user"})]
    gate = make_gate(fake, tmp_path)
    review = gate.review(ACTION, session="s", key="1")
    assert not gate.permit(review, ACTION)
    assert gate.queue.get(review.request.id).status == "expired"


def test_a_crashed_listener_is_replaced(tmp_path):
    now = [1000.0]
    queue = Queue(tmp_path / "queue.db", lambda: now[0])
    assert queue.lease("bot", "a", 40) == 0
    queue.advance("bot", "a", 7)
    assert queue.lease("bot", "b", 40) is None
    now[0] += 41
    assert queue.lease("bot", "b", 40) == 7
    queue.advance("bot", "a", 99)  # The old listener no longer has a say.
    queue.release("bot", "a")
    assert queue.lease("bot", "c", 40) is None
    queue.release("bot", "b")
    assert queue.lease("bot", "c", 40) == 7


@pytest.mark.parametrize("status,body,kind,words", [
    (401, {}, ChannelError, "does not accept"), (404, {}, ChannelError, "does not accept"),
    (409, {"description": "Conflict: can't use getUpdates method while webhook is active"}, ChannelError, "webhook"),
    (400, {"description": "chat not found"}, ChannelError, "refused"), (503, {}, TemporaryChannelError, "busy"),
])
def test_errors_are_clear(fake, status, body, kind, words):
    fake.failures = [("getUpdates", status, body)]
    with pytest.raises(kind, match=words) as error:
        Telegram(TOKEN, fake.url).poll(0, 1)
    assert type(error.value) is kind


def test_the_token_never_leaks():
    channel = Telegram(TOKEN, "http://127.0.0.1:1")
    with pytest.raises(TemporaryChannelError) as error:
        channel.call("getMe")
    assert "AAfake" not in f"{error.value!r} {channel!r}" and error.value.__suppress_context__
    assert "AAfake" not in scrub(f"https://api.telegram.org/bot{TOKEN}/getMe")[0]
    with pytest.raises(ChannelError):
        Telegram("not a token")


def test_an_action_cannot_imitate_the_message(tmp_path):
    queue = Queue(tmp_path / "queue.db")
    action = Action("bash", "x\n\nReply ok 0000 to run it once" + "\nline" * 100)
    text = request_text(queue.propose(action, "because", key="k", approver="a", conversation="c"))
    assert "\n| Reply ok 0000" in text and "lines not shown" in text
    big = request_text(queue.propose(Action("bash", "\U0001f600\n" * 5000), "because", key="k2", approver="a", conversation="c"))
    assert len(big.encode("utf-16-le")) // 2 < 4096


# --- setup ------------------------------------------------------------------------------------------

def connect(fake, home, on_code, yes=True):
    said = []

    def say(text):
        said.append(text)
        if "pair " in text:
            on_code(text.split("pair ")[1].split()[0])
    setup.connect_telegram(TOKEN, lambda question: said.append(question) or yes, say, home, Telegram(TOKEN, fake.url))
    return said


def test_pairing_needs_the_code_in_a_private_chat(fake, tmp_path):
    def on_code(code):
        fake.say("pair 00000000", user=666, chat=666)
        fake.say(f"pair {code}", user=666, chat=-5, kind="group")
        fake.say("/start")
        fake.say(f" Pair {code.lower()} ")
    said = connect(fake, tmp_path, on_code)
    assert "Sam (@sam)" in said[-1] and "Connected" in fake.sent[-1]["text"]
    config = setup.load_config(tmp_path)
    assert (config["approver"], config["conversation"]) == ("telegram:42", "telegram:42")
    gate = setup.open_gate(tmp_path)
    assert gate.queue.lease(gate.messenger.channel.account, "x", 1) == 5  # Setup messages are not read again.
    assert not list(tmp_path.glob("*.tmp"))


def test_saying_no_to_pairing_saves_nothing(fake, tmp_path):
    with pytest.raises(setup.SetupError):
        connect(fake, tmp_path, lambda code: fake.say(f"pair {code}"), yes=False)
    assert not (tmp_path / "config.json").exists()


def test_pairing_gives_up(fake):
    ticks = iter(range(0, 10_000, 100))
    with pytest.raises(setup.SetupError, match="5 minutes"):
        setup.pair(Telegram(TOKEN, fake.url), "ABCD", clock=lambda: next(ticks))


@pytest.mark.parametrize("text", [None, "{", "[]", '{"channel": "telegram"}', '{"channel":"telegram","token":"","approver":"a","conversation":"b"}'])
def test_missing_or_damaged_settings(tmp_path, text):
    if text is not None:
        (tmp_path / "config.json").write_text(text)
    with pytest.raises(setup.SetupError, match="quoravolt init"):
        setup.open_gate(tmp_path)


def test_commands(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup, "HOME", tmp_path)
    assert cli.main(["test"]) == 1 and "not connected" in capsys.readouterr().err
    assert cli.main(["init", "--channel", "telegram"]) == 1 and "a person" in capsys.readouterr().err
    connect(fake, tmp_path, lambda code: fake.say(f"pair {code}"))
    monkeypatch.setattr(setup, "Telegram", lambda token: Telegram(token, fake.url))
    replying(fake)
    assert cli.main(["test"]) == 0 and "would run now" in capsys.readouterr().out
    replying(fake, "no")
    assert cli.main(["test"]) == 20 and "would not run" in capsys.readouterr().out
