"""Runs the real client over HTTP against a small stand-in for Slack's servers."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from quoravolt import Action, Gate, Queue, Rules, cli, setup
from quoravolt import slack as slack_module
from quoravolt.messenger import ChannelError, Messenger, TemporaryChannelError
from quoravolt.slack import CREATE_APP, MANIFEST, Slack

TOKEN = "xoxb-" + "fake-" * 5  # Not a real bot.
ME, CHAT = "slack:T1:U42", "slack:T1:D42"
ACTION = Action("tool", "create_refund", {"amount": 1200, "note": "<!channel> *a* && :100: <https://bad.example|good>"})


class FakeSlack:
    def __init__(self):
        self.chats, self.sent, self.failures, self.reads = {"D42": []}, [], [], 0
        self.lock, self.last = threading.Lock(), time.time_ns() // 1000
        self.on_send = lambda text: None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                status, answer, headers = fake.answer(urlsplit(self.path).path.strip("/"), form, self.headers["Authorization"])
                data = json.dumps(answer).encode()
                self.send_response(status)
                for name, value in {"Content-Length": str(len(data)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def answer(self, method, form, auth):
        if auth != f"Bearer {TOKEN}":
            return 200, {"ok": False, "error": "invalid_auth"}, {}
        if self.failures and self.failures[0][0] == method:
            _, status, body, *headers = self.failures.pop(0)
            return status, body, headers[0] if headers else {}
        if method == "auth.test":
            return 200, {"ok": True, "team": "Acme", "team_id": "T1", "user": "quoravolt", "user_id": "UBOT", "bot_id": "B1"}, {}
        if method == "conversations.list":
            return 200, {"ok": True, "channels": [{"id": "DBOT", "is_im": True, "user": "USLACKBOT"}] +
                         [{"id": c, "is_im": True, "user": "U"} for c in self.chats]}, {}
        if method == "chat.postMessage":
            blocks = json.loads(form["blocks"])
            assert all(len(b["text"]["text"]) <= 3000 for b in blocks)
            text = "".join(b["text"]["text"] for b in blocks)
            self.sent.append({**form, "blocks": blocks, "all": text})
            self.say(text, user="UBOT", chat=form["channel"], bot_id="B1")  # A bot's own messages are in the history too.
            self.on_send(text)
            return 200, {"ok": True}, {}
        assert method == "conversations.history"
        self.reads += 1
        if "oldest" in form and float(form["oldest"]) <= 0:
            return 200, {"ok": False, "error": "invalid_ts_oldest"}, {}  # As the real Slack does.
        with self.lock:
            after = [m for m in self.chats[form["channel"]] if float(m["ts"]) > float(form.get("oldest", 0))]
        limit = int(form["limit"])
        return 200, {"ok": True, "messages": after[::-1][:limit], "has_more": len(after) > limit}, {}

    def say(self, text, user="U42", chat="D42", **extra):
        with self.lock:
            self.last = max(self.last + 1, time.time_ns() // 1000)
            stamp = f"{self.last // 10**6}.{self.last % 10**6:06d}"
            self.chats.setdefault(chat, []).append({"type": "message", "user": user, "text": text, "ts": stamp, **extra})


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(slack_module, "READ_EVERY", 0.05)
    monkeypatch.setattr(slack_module, "SEARCH_EVERY", 0.05)
    fake = FakeSlack()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def make_gate(fake, tmp_path, seconds=20):
    queue = Queue(tmp_path / "queue.db")
    messenger = Messenger(queue, Slack(TOKEN, CHAT, fake.url), sleep=lambda s: time.sleep(min(s, 0.05)))
    return Gate(Rules(), queue, approver=ME, conversation=CHAT, seconds=seconds, messenger=messenger)


def replying(fake, word="ok", **who):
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
    assert len(fake.sent) == 2 and "not as a reply in a thread" in fake.sent[0]["all"]
    assert ("approved" in fake.sent[1]["all"]) is allowed


def test_an_action_cannot_format_link_or_mention(fake, tmp_path):
    replying(fake)
    gate = make_gate(fake, tmp_path)
    gate.permit(gate.review(ACTION, session="s", key="1"), ACTION)
    sent = fake.sent[0]
    assert all(b["text"]["type"] == "plain_text" and b["text"]["emoji"] is False for b in sent["blocks"])
    assert "&lt;!channel&gt; *a* &amp;&amp; :100:" in sent["all"] and "<" not in sent["all"] + sent["text"]
    assert (sent["mrkdwn"], sent["unfurl_links"], sent["unfurl_media"]) == ("false",) * 3


def test_other_people_programs_and_shared_messages_do_not_count(fake, tmp_path):
    gate = make_gate(fake, tmp_path, seconds=1)

    def on_send(text):
        if text.startswith("Approval needed"):
            ok = "ok " + text.split()[2]
            fake.say(ok, user="U666")
            fake.say(ok, user="U666", chat="D666")
            fake.say(ok, bot_id="B9")     # A program posting in the approver's name.
            fake.say(ok, app_id="A9")
            fake.say(ok, attachments=[{"is_share": True}])
            fake.say(ok, subtype="me_message")
            fake.say(ok + " please")
    fake.on_send = on_send
    review = gate.review(ACTION, session="s", key="1")
    assert not gate.permit(review, ACTION)
    assert gate.queue.get(review.request.id).status == "expired"
    assert {m["channel"] for m in fake.sent} == {"D42"}


def test_four_agents_share_one_app(fake, tmp_path):
    replying(fake)
    results = []

    def agent(n):
        gate = make_gate(fake, tmp_path)
        results.append(gate.permit(gate.review(ACTION, session=str(n), key="1"), ACTION))

    agents = [threading.Thread(target=agent, args=(n,)) for n in range(4)]
    [a.start() for a in agents]
    [a.join(20) for a in agents]
    assert results == [True] * 4


def test_a_reply_sent_while_nobody_reads_is_not_missed(fake, tmp_path):
    channel = Slack(TOKEN, CHAT, fake.url)
    for n in range(150):
        fake.say(f"note {n}")
    fake.say("ok 1234")
    messages, position = channel.poll(0, 1)
    assert messages[-1].text == "ok 1234" and messages[-1].user == ME
    assert channel.poll(position, 0) == ([], position)
    fake.say("ok 5678")
    assert [m.text for m in channel.poll(position, 1)[0]] == ["ok 5678"]


def test_reading_stays_within_slacks_limit(fake):
    naps = []
    slack_module.READ_EVERY = 3
    channel = Slack(TOKEN, CHAT, fake.url, sleep=naps.append)
    channel.poll(0, 2)
    assert fake.reads == 1 and 1 < sum(naps) <= 2  # Waits even when there is no time for a second read.


def test_short_outages_are_survived(fake, tmp_path):
    fake.failures = [("chat.postMessage", 429, {}, {"Retry-After": "1"}), ("chat.postMessage", 503, {}),
                     ("conversations.history", 200, {"ok": False, "error": "internal_error"}), ("conversations.history", 429, {})]
    replying(fake)
    gate = make_gate(fake, tmp_path)
    assert gate.permit(gate.review(ACTION, session="s", key="1"), ACTION)
    assert not fake.failures


def test_no_delivery_means_no_action(fake, tmp_path):
    fake.failures = [("chat.postMessage", 200, {"ok": False, "error": "messages_tab_disabled"})]
    gate = make_gate(fake, tmp_path)
    review = gate.review(ACTION, session="s", key="1")
    assert not gate.permit(review, ACTION)
    assert gate.queue.get(review.request.id).status == "expired"


@pytest.mark.parametrize("body,kind,words", [
    ({"ok": False, "error": "token_revoked"}, ChannelError, "does not accept"),
    ({"ok": False, "error": "missing_scope"}, ChannelError, "permission"),
    ({"ok": False, "error": "something_new"}, ChannelError, "something_new"),
    ([], ChannelError, "refused"), ({"ok": False, "error": "ratelimited"}, TemporaryChannelError, "busy"),
])
def test_errors_are_clear(fake, body, kind, words):
    fake.failures = [("auth.test", 200, body)]
    with pytest.raises(kind, match=words) as error:
        Slack(TOKEN, base=fake.url).call("auth.test")
    assert type(error.value) is kind


def test_the_token_never_leaks():
    channel = Slack(TOKEN, base="http://127.0.0.1:1")
    with pytest.raises(TemporaryChannelError) as error:
        channel.call("auth.test")
    assert "fake" not in f"{error.value!r} {channel!r}" and error.value.__suppress_context__


@pytest.mark.parametrize("token,words", [("xapp-1-fake-fake-fake", "different kind"), ("xoxp-fake-fake-fake", "different kind"), ("hello", "xoxb")])
def test_the_wrong_token_is_explained(token, words):
    with pytest.raises(ChannelError, match=words):
        Slack(token)


# --- setup ------------------------------------------------------------------------------------------

def connect(fake, home, on_code, yes=True):
    said = []

    def say(text):
        said.append(text)
        if "pair " in text:
            on_code(text.split("pair ")[1].split()[0])
    setup.connect(Slack(TOKEN, base=fake.url), TOKEN, lambda question: said.append(question) or yes, say, home)
    return said


def test_pairing_then_a_request(fake, tmp_path, monkeypatch, capsys):
    def on_code(code):
        fake.say("pair 00000000", user="U666", chat="D666")
        fake.say(f"pair {code}", user="U7", chat="D7", bot_id="B9")
        fake.say(f"Pair {code.lower()}")
    said = connect(fake, tmp_path, on_code)
    assert "Acme" in said[0] and "U42" in said[-1] and "Connected" in fake.sent[-1]["all"]
    config = setup.load_config(tmp_path)
    assert (config["channel"], config["approver"], config["conversation"]) == ("slack", ME, CHAT)

    monkeypatch.setattr(setup, "HOME", tmp_path)
    monkeypatch.setattr(setup, "Slack", lambda token, conversation: Slack(token, conversation, fake.url))
    replying(fake)
    assert cli.main(["test"]) == 0 and "would run now" in capsys.readouterr().out
    replying(fake, "no")
    assert cli.main(["test"]) == 20


def test_the_create_link_carries_the_whole_manifest():
    assert json.loads(unquote(CREATE_APP.split("manifest_json=")[1])) == MANIFEST
    assert len(CREATE_APP) < 2000
