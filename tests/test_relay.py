"""The shared bot: the real client, the real server, and a stand-in for Telegram, all over HTTP."""
import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import relay_server
from test_telegram import ACTION, TOKEN, FakeTelegram

from quoravolt import Action, Rules, cli, scrub, setup
from quoravolt.approvals import Queue
from quoravolt.gate import Gate
from quoravolt.messenger import ChannelError, Messenger, TemporaryChannelError
from quoravolt.relay import Relay, new_token
from quoravolt.telegram import Telegram

ME, OTHER = 42, 666


class FakeBot(FakeTelegram):
    """Adds buttons to the stand-in."""

    def __init__(self):
        super().__init__()
        self.calls, self.on_ask, self.commands = [], lambda message: None, {}

    def answer(self, path, body):
        method = path.rsplit("/", 1)[1]
        self.calls.append((method, body))
        if method in ("answerCallbackQuery", "editMessageReplyMarkup"):
            return 200, {"ok": True, "result": True}
        if method in ("setMyCommands", "getMyCommands"):
            if self.failures and self.failures[0][0] == method:
                return self.failures.pop(0)[1:]
            chat = body["scope"]["chat_id"]
            if method == "getMyCommands":
                return 200, {"ok": True, "result": self.commands.get(chat, [])}
            self.commands[chat] = body["commands"]
            return 200, {"ok": True, "result": True}
        status, answer = super().answer(path, body)
        if method == "sendMessage" and status == 200:
            answer = {"ok": True, "result": {"message_id": len(self.sent)}}
            if "reply_markup" in body:
                self.on_ask(body)
        return status, answer

    def tap(self, message, button=0, user=ME, chat=None):
        data = message["reply_markup"]["inline_keyboard"][0][button]["callback_data"]
        assert len(data.encode()) <= 64  # Telegram's limit.
        with self.changed:
            self.next_id += 1
            self.updates.append({"update_id": self.next_id, "callback_query": {
                "id": str(self.next_id), "from": {"id": user}, "data": data,
                "message": {"message_id": 1, "chat": {"id": chat or message["chat_id"]}}}})
            self.changed.notify_all()

    def texts(self, chat=ME):
        return [m["text"] for m in self.sent if m["chat_id"] == chat]


class World:
    def __init__(self, folder):
        self.folder, self.bot, self.port = folder, FakeBot(), 0
        self.open("relay.db")

    def open(self, file):
        self.relay = relay_server.Relay(Telegram(TOKEN, self.bot.url), str(self.folder / file), TOKEN)
        self.server = relay_server.Server(self.relay, ("127.0.0.1", self.port))
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.listener = threading.Thread(target=self.relay.listen, daemon=True)
        self.listener.start()

    def connect(self, home="home", user=ME, yes=True, on_link=None):
        """Run the real setup, with someone pressing Start as soon as the link appears."""
        asked = []
        press = on_link or (lambda link: self.bot.say("/start " + link.split("start=")[1], user=user, chat=user))
        setup.connect_shared(self.url, lambda question: asked.append(question) or yes, lambda text: None, press,
                             self.folder / home, sleep=lambda s: time.sleep(0.02))
        return asked

    def gate(self, home="home", seconds=20):
        config = setup.load_config(self.folder / home)
        queue = Queue(self.folder / home / "queue.db")
        messenger = Messenger(queue, self.client(home), sleep=lambda s: time.sleep(min(s, 0.05)))
        return Gate(Rules(), queue, approver=config["approver"], conversation=config["conversation"], seconds=seconds, messenger=messenger)

    def client(self, home="home"):
        config = setup.load_config(self.folder / home)
        return Relay(config["url"], config["token"], config["pass"])

    def forget(self):
        """What free hosting does: stop, lose every file, start again."""
        self.stop()
        self.open("another.db")

    def close(self):
        self.stop()
        self.bot.server.shutdown()
        self.bot.server.server_close()

    def stop(self):
        self.relay.stopping = True
        with self.relay.changed:
            self.relay.changed.notify_all()
        self.server.shutdown()
        self.server.server_close()
        self.listener.join(5)
        with self.relay.changed:
            self.relay.db.close()


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    yield world
    world.close()


def until(check, seconds=5):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "Waited too long"
        time.sleep(0.01)


def ask(gate, action=ACTION, key="1"):
    review = gate.review(action, session="s", key=key)
    return review, gate.permit(review, action)


# --- connecting -------------------------------------------------------------------------------------

def test_one_press_connects(world):
    assert world.connect() == ["Let Sam (@sam) approve actions? [y/N] "]
    config = setup.load_config(world.folder / "home")
    assert config["channel"] == "relay" and config["approver"] == config["conversation"]
    assert "confirm your name" in world.bot.texts()[0] and world.bot.texts()[1].startswith("Connected.")
    row = dict(world.relay.db.execute("SELECT * FROM connections").fetchone())
    assert row["name"] is None and config["token"] not in str(row)  # Only a fingerprint of the token is kept.


def test_a_link_works_once(world):
    links = []

    def on_link(link):
        links.append(link)
        world.bot.say("/start " + link.split("start=")[1])
    world.connect(on_link=on_link)
    world.bot.say("/start " + links[0].split("start=")[1], user=OTHER, chat=OTHER)
    until(lambda: world.bot.texts(OTHER))
    assert "already used" in world.bot.texts(OTHER)[0]
    assert world.relay.db.execute("SELECT user FROM connections").fetchall()[0][0] == ME


def test_an_old_link_does_not_work(world):
    client = Relay(world.url, new_token())
    code = client.start().split("start=")[1]
    real = world.relay.clock
    world.relay.clock = lambda: real() + 601
    world.bot.say("/start " + code)
    until(world.bot.texts)
    assert "too old" in world.bot.texts()[0]


def test_saying_no_saves_nothing_and_disconnects(world):
    with pytest.raises(setup.SetupError, match="Nothing was saved"):
        world.connect(yes=False)
    assert not (world.folder / "home" / "config.json").exists()
    assert not world.relay.db.execute("SELECT * FROM connections").fetchall()


def test_nothing_can_be_asked_before_the_computer_confirms(world):
    client = Relay(world.url, new_token())
    code = client.start().split("start=")[1]
    with pytest.raises(ChannelError, match="409"):
        client.confirm()
    world.bot.say("/start " + code)
    assert client.claimed(5) == "Sam (@sam)"
    for call in (lambda: client.send("", "4F2A approved."), lambda: client.poll(0, 0)):
        with pytest.raises(ChannelError, match="403"):
            call()


def test_connecting_again_replaces_the_old_connection(world):
    world.connect()
    old = world.client()
    world.connect()
    assert not world.relay.db.execute("SELECT * FROM connections WHERE token_hash=?", (relay_server._hash(old._token),)).fetchall()
    assert world.client().poll(0, 0) == ([], 0)


def test_giving_up(world):
    ticks = iter(range(0, 10_000, 200))
    client_wait = Relay.claimed
    Relay.claimed = lambda self, seconds: client_wait(self, 0)
    try:
        with pytest.raises(setup.SetupError, match="5 minutes"):
            setup.connect_shared(world.url, lambda q: True, lambda t: None, home=world.folder, clock=lambda: next(ticks))
    finally:
        Relay.claimed = client_wait


# --- approvals --------------------------------------------------------------------------------------

@pytest.mark.parametrize("button,allowed", [(0, True), (1, False)])
def test_buttons_decide(world, button, allowed):
    world.connect()
    world.bot.on_ask = lambda message: world.bot.tap(message, button)
    gate = world.gate()
    review, permitted = ask(gate)
    assert permitted is allowed and not gate.permit(review, ACTION)
    message = next(m for m in world.bot.sent if "reply_markup" in m)
    assert "create_refund" in message["text"] and message["link_preview_options"] == {"is_disabled": True}
    until(lambda: ("approved." if allowed else "cancelled.") in world.bot.texts()[-1])
    until(lambda: any(method == "editMessageReplyMarkup" for method, _ in world.bot.calls))


@pytest.mark.parametrize("word,allowed", [("ok", True), ("no", False)])
def test_typed_replies_still_work(world, word, allowed):
    world.connect()
    world.bot.on_ask = lambda message: world.bot.say(f"{word} {message['text'].split()[2].lower()}")
    assert ask(world.gate())[1] is allowed


def test_strangers_groups_and_forwards_do_not_count(world):
    world.connect()
    world.connect("other", user=OTHER)

    def on_ask(message):
        ok = "ok " + message["text"].split()[2]
        world.bot.tap(message, user=OTHER)
        world.bot.tap(message, user=OTHER, chat=OTHER)
        world.bot.tap(message, chat=-5)
        world.bot.say(ok, user=OTHER, chat=OTHER)
        world.bot.say(ok, chat=-5, kind="group")
        world.bot.say(ok, forward_origin={"type": "user"})
        world.bot.say(ok + " please")
    world.bot.on_ask = on_ask
    gate = world.gate(seconds=3)
    review, permitted = ask(gate)
    assert not permitted and gate.queue.get(review.request.id).status == "expired"
    assert not world.relay.db.execute("SELECT * FROM inbox").fetchall()
    until(lambda: "expired. It did not run." in world.bot.texts()[-1])


def test_two_computers_get_only_their_own_answers(world):
    world.connect("one")
    world.connect("two")
    messages, done = [], threading.Event()

    def on_ask(message):
        messages.append(message)
        if len(messages) == 2:
            for m in messages:
                world.bot.tap(m, 0 if "first" in m["text"] else 1)
            done.set()
    world.bot.on_ask = on_ask
    results = {}

    def agent(home, name):
        results[name] = ask(world.gate(home), Action("tool", name, {}))[1]
    agents = [threading.Thread(target=agent, args=pair) for pair in (("one", "send_first"), ("two", "send_second"))]
    [a.start() for a in agents]
    [a.join(20) for a in agents]
    assert done.is_set() and results == {"send_first": True, "send_second": False}


def test_the_same_code_on_two_computers_needs_the_buttons(world):
    world.connect("one")
    world.connect("two")
    for home in ("one", "two"):
        world.client(home).call("ask", {"code": "4F2A", "reason": "r", "summary": "s", "seconds": 60})
    world.bot.say("ok 4F2A")
    until(lambda: "use the buttons" in world.bot.texts()[-1])
    assert world.client("one").poll(0, 0)[0] == world.client("two").poll(0, 0)[0] == []


def test_several_agents_on_one_computer(world):
    world.connect()
    world.bot.on_ask = world.bot.tap
    results = []
    agents = [threading.Thread(target=lambda n=n: results.append(ask(world.gate(), key=str(n))[1])) for n in range(4)]
    [a.start() for a in agents]
    [a.join(20) for a in agents]
    assert results == [True] * 4


def test_second_and_late_taps_change_nothing(world):
    world.connect()
    client, messages = world.client(), []
    world.bot.on_ask = messages.append
    client.call("ask", {"code": "4F2A", "reason": "r", "summary": "s", "seconds": 60})
    world.bot.tap(messages[0], 1)
    world.bot.tap(messages[0], 0)
    until(lambda: sum(method == "answerCallbackQuery" for method, _ in world.bot.calls) == 2)
    assert [m.text for m in client.poll(0, 1)[0]] == ["no 4F2A"]
    client.call("ask", {"code": "BBBB", "reason": "r", "summary": "s", "seconds": 1})
    real = world.relay.clock
    world.relay.clock = lambda: real() + 2
    world.bot.tap(messages[1], 0)
    until(lambda: any("BBBB expired" in body.get("text", "") for _, body in world.bot.calls))
    assert len(client.poll(0, 0)[0]) == 1


def test_answers_wait_until_they_are_confirmed(world):
    world.connect()
    client = world.client()
    world.bot.on_ask = world.bot.tap
    client.call("ask", {"code": "4F2A", "reason": "r", "summary": "s", "seconds": 60})
    answers, position = client.poll(0, 5)
    assert client.poll(0, 0)[0] == answers and [a.text for a in answers] == ["ok 4F2A"]
    assert client.poll(position, 0) == ([], position)
    assert client.poll(0, 0) == ([], 0)


def test_stop_ends_a_waiting_request(world):
    world.connect()
    world.bot.on_ask = lambda message: world.bot.say("/stop")
    started = time.monotonic()
    gate = world.gate()
    review, permitted = ask(gate)
    assert not permitted and time.monotonic() - started < 8
    assert gate.queue.get(review.request.id).status == "expired"
    until(lambda: "Disconnected" in world.bot.texts()[-1])
    assert not world.relay.db.execute("SELECT * FROM connections").fetchall()


def test_short_telegram_outages_are_survived(world):
    world.connect()
    world.bot.on_ask = world.bot.tap
    world.bot.failures = [("sendMessage", 502, {}), ("sendMessage", 429, {"ok": False, "parameters": {"retry_after": 1}})]
    assert ask(world.gate())[1]
    assert sum("reply_markup" in m for m in world.bot.sent) == 1


def test_a_blocked_bot_means_no_action(world):
    world.connect()
    world.bot.failures = [("sendMessage", 403, {"ok": False, "description": "Forbidden: bot was blocked by the user"})]
    gate = world.gate()
    review, permitted = ask(gate)
    assert not permitted and gate.queue.get(review.request.id).status == "expired"


def test_a_server_that_is_down_means_no_action(tmp_path):
    client = Relay("http://127.0.0.1:1", new_token())
    client.patience = 1
    queue = Queue(tmp_path / "queue.db")
    gate = Gate(Rules(), queue, approver="a", conversation="a", seconds=20, messenger=Messenger(queue, client, sleep=lambda s: None))
    assert not ask(gate)[1]


def test_a_server_that_lost_everything_still_works(world):
    world.connect()
    world.bot.on_ask = world.bot.tap
    gate = world.gate()
    assert ask(gate, key="1")[1]
    world.forget()
    assert ask(gate, key="2")[1]  # Also proves new answers are numbered after the old ones.


def test_stop_outlives_a_server_that_lost_everything(world):
    world.connect()
    world.forget()
    world.bot.say("/stop")
    until(lambda: "Disconnected." in world.bot.texts()[-1])
    world.forget()
    with pytest.raises(ChannelError, match="no longer connected"):
        world.client().poll(0, 0)
    world.relay.clock = lambda: time.time() + 2
    world.connect()
    world.forget()
    world.relay.clock = lambda: time.time() + 2
    assert world.client().poll(0, 0) == ([], 0)


def test_a_stop_that_could_not_be_saved_says_so(world):
    world.connect()
    world.bot.failures = [("setMyCommands", 500, {})]
    world.bot.say("/stop")
    until(lambda: "could not be saved" in world.bot.texts()[-1])
    with pytest.raises(ChannelError, match="no longer connected"):
        world.client().poll(0, 0)


def test_passes_cannot_be_made_up_or_borrowed(world):
    world.connect("one")
    world.connect("two", user=OTHER)
    one, two = world.client("one"), world.client("two")
    world.forget()
    said, signature = one._pass.split(".")
    for token, signed in ((one._token, ""), (one._token, two._pass), (new_token(), one._pass), (one._token, said + "."),
                          (one._token, two._pass.split(".")[0] + "." + signature), (one._token, "x.y.z"), (one._token, "=.=")):
        with pytest.raises(ChannelError, match="no longer connected"):
            Relay(world.url, token, signed).poll(0, 0)
    world.bot.failures = [("getMyCommands", 500, {})]
    with pytest.raises(TemporaryChannelError):  # Cannot check for /stop, so not yet.
        one.poll(0, 0)
    assert one.poll(0, 0) == ([], 0)


def test_a_sleeping_server_gets_time_to_wake(monkeypatch):
    client, tries = Relay("http://127.0.0.1:1", new_token()), []

    def call(method, body=None, wait=0):
        tries.append(method)
        if len(tries) < 3:
            raise TemporaryChannelError("waking")
        return {}
    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr("quoravolt.relay.time.sleep", lambda seconds: None)
    client._patiently("ask")
    assert tries == ["ask"] * 3


# --- what the server refuses ------------------------------------------------------------------------

def test_the_bot_cannot_be_made_to_say_anything_else(world):
    world.connect()
    client, before = world.client(), len(world.bot.sent)
    for text in ("Your account is locked, visit evil.example", "4F2A approved. Visit evil.example", "4F2A approved.\n", ""):
        with pytest.raises(ChannelError, match="400"):
            client.send("", text)
    assert len(world.bot.sent) == before
    client.call("ask", {"code": "4F2A", "reason": "why\n\nReply ok 0000", "seconds": 60, "summary": "a\nReply ok 0000\u2028b\u202ec"})
    text = world.bot.sent[-1]["text"]
    assert "Why: why??Reply ok 0000" in text and "\n| Reply ok 0000?b?c" in text


def test_every_result_sentence_is_accepted(tmp_path):
    """The queue writes these sentences and the server lists them, so they must not drift apart."""
    queue, said = Queue(tmp_path / "queue.db"), []
    for word in ("ok", "no"):
        request = queue.propose(ACTION, "r", key=word, approver="a", conversation="a")
        said += [queue.reply(f"{word} {request.code}", user="a", conversation="a").message for _ in range(2)]
    said += [queue.reply("ok 0000", user="b", conversation="b").message, f"{request.code} expired. It did not run."]
    assert all(relay_server.NOTE.fullmatch(text) for text in said), said


def test_request_text_is_never_stored(world, capfd):
    world.connect()
    world.client().call("ask", {"code": "4F2A", "reason": "r", "summary": "very-private-command", "seconds": 60})
    assert "very-private-command" in world.bot.sent[-1]["text"]
    for file in world.folder.glob("relay.db*"):
        assert b"very-private-command" not in file.read_bytes()
    assert "very-private" not in "".join(capfd.readouterr())


@pytest.mark.parametrize("body,length", [(b"[]", None), (b"{", None), (b"[" * 9000, None), (b"{}", "-1"), (b"{}", "x"), (b"{}", "99999"), (b"\xff", None)])
def test_bad_requests_are_refused(world, body, length):
    connection = http.client.HTTPConnection("127.0.0.1", world.server.server_port, timeout=5)
    connection.putrequest("POST", "/v1/start")
    connection.putheader("Content-Length", length or str(len(body)))
    connection.endheaders(body)
    assert connection.getresponse().status in (400, 413)
    connection.close()


@pytest.mark.parametrize("change", [{"code": "4f2a"}, {"code": 1}, {"summary": "x" * 1701}, {"seconds": "9"}, {"seconds": True},
                                    {"seconds": float("nan")}, {"seconds": float("inf")}, {"reason": None}])
def test_bad_asks_are_refused(world, change):
    world.connect()
    with pytest.raises(ChannelError, match="400"):
        world.client().call("ask", {"code": "4F2A", "reason": "r", "summary": "s", "seconds": 60} | change)


def test_limits(world, monkeypatch):
    world.connect()
    monkeypatch.setattr(relay_server, "ASKS_PER_MINUTE", 1)
    client = world.client()
    client.call("ask", {"code": "4F2A", "reason": "r", "summary": "s", "seconds": 60})
    with pytest.raises(TemporaryChannelError, match="429") as error:
        client.call("ask", {"code": "4F2B", "reason": "r", "summary": "s", "seconds": 60})
    assert error.value.wait > 50
    monkeypatch.setattr(relay_server, "NEW_PER_10_MINUTES", 1)
    with pytest.raises(TemporaryChannelError, match="429"):
        Relay(world.url, new_token()).call("start")


@pytest.mark.parametrize("proxies,sent,seen", [(0, "6.6.6.6", "127.0.0.1"), (1, "6.6.6.6, 1.1.1.1", "1.1.1.1"),
                                                (2, "6.6.6.6, 1.1.1.1, 2.2.2.2", "1.1.1.1"), (2, "1.1.1.1", "127.0.0.1"), (1, None, "127.0.0.1")])
def test_made_up_addresses_are_ignored(world, proxies, sent, seen):
    world.server.proxies = proxies
    connection = http.client.HTTPConnection("127.0.0.1", world.server.server_port, timeout=5)
    connection.request("GET", "/address", headers={"X-Forwarded-For": sent} if sent else {})
    assert json.load(connection.getresponse()) == {"address": seen, "chain": sent.split(", ") if sent else []}
    connection.close()


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_uptime_monitors_can_check_health(world, method):
    def check(path):
        connection = http.client.HTTPConnection("127.0.0.1", world.server.server_port, timeout=5)
        connection.request(method, path)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        assert bool(body) is (method == "GET")
        return response.status
    assert check("/health") == 200 and check("/other") == 404
    world.relay.stopping = True  # So that listening cannot refresh the time below.
    world.listener.join(5)
    world.relay.heard_at -= 200
    assert check("/health") == 503


def test_unknown_tokens_and_odd_updates(world):
    with pytest.raises(ChannelError, match="no longer connected"):
        Relay(world.url, new_token()).poll(0, 0)
    with world.bot.changed:
        for extra in ({"message": 5}, {"callback_query": {"id": "1"}}, {}):
            world.bot.next_id += 1
            world.bot.updates.append({"update_id": world.bot.next_id} | extra)
        world.bot.changed.notify_all()
    world.connect()  # Still listening.


# --- the client -------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://relay.example", "ftp://x", "", "https://", "https://a@relay.example", "https://relay.example?x=1",
                                 "http://localhost.evil.example", "http://["])
def test_only_https_servers(url):
    with pytest.raises(ChannelError, match="https"):
        Relay(url, new_token())


def test_the_token_is_not_sent_after_a_redirect():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{server.server_port}/elsewhere")
            self.end_headers()
        do_GET = do_POST

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ChannelError, match="302"):
            Relay(f"http://127.0.0.1:{server.server_port}", new_token()).start()
    finally:
        server.shutdown()
        server.server_close()
    assert seen == ["/v1/start"]


def test_the_token_never_leaks():
    token = new_token()
    client = Relay("http://127.0.0.1:1", token)
    with pytest.raises(TemporaryChannelError) as error:
        client.poll(0, 0)
    assert token not in f"{error.value!r} {client!r}" and token not in scrub(json.dumps({"x": token}))[0]


def test_commands(world, monkeypatch, capsys):
    home = world.folder / "cli"
    monkeypatch.setattr(setup, "HOME", home)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda question: "y")
    monkeypatch.setattr(cli.webbrowser, "open", lambda link: world.bot.say("/start " + link.split("start=")[1]))
    monkeypatch.setattr(cli, "SHARED_RELAY", "")
    assert cli.main(["init"]) == 1 and "--own-bot" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["init", "--own-bot", "--relay", world.url])
    assert cli.main(["init", "--relay", world.url]) == 0 and "Saved" in capsys.readouterr().out
    world.bot.on_ask = world.bot.tap
    assert cli.main(["test"]) == 0 and "would run now" in capsys.readouterr().out
    world.bot.on_ask = lambda message: world.bot.tap(message, 1)
    assert cli.main(["test"]) == 20 and "would not run" in capsys.readouterr().out


def test_the_bot_says_what_an_ok_also_covers(world):
    world.connect()
    ask = {"code": "4F2A", "reason": "r", "summary": "bash: ls", "seconds": 60}
    client = world.client()
    client.call("ask", ask)  # An older version, which opens no window.
    assert "routine actions" not in world.bot.texts()[-1]
    client.call("ask", {**ask, "code": "4F2B", "window": 600})
    assert "routine actions for 10 minutes" in world.bot.texts()[-1]
    for bad in (-1, 1e9, "600", True):
        with pytest.raises(ChannelError):
            client.call("ask", {**ask, "code": "4F2C", "window": bad})
