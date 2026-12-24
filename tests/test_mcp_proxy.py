import io
import json
import subprocess
import sys
import time

import pytest
from chat import make_gate

from quoravolt import cli, mcp_proxy, setup
from quoravolt.mcp_proxy import Proxy
from quoravolt.rules import parse_rules

SECRET = "ghp_" + "a1B2" * 9  # Made up.


class Pipe(io.BytesIO):
    def lines(self):
        return [json.loads(line) for line in self.getvalue().splitlines()]


def wait_for(check):
    end = time.monotonic() + 10
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


class Setup:
    def __init__(self, folder, word="ok", **options):
        self.gate, self.server, self.client = make_gate(folder, word, **options), Pipe(), Pipe()
        self.proxy = Proxy(self.gate, "shop", self.server, self.client)

    def send(self, message):
        self.proxy.from_client(message if isinstance(message, bytes) else json.dumps(message).encode())

    def call(self, tool, args=None, id=1, **params):
        self.send({"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": {"name": tool, "arguments": args or {}, **params}})

    def status(self):
        return self.gate.queue.get(self.gate.messenger.asked[-1].id).status


@pytest.fixture
def shop(tmp_path):
    return Setup(tmp_path)


def test_safe_calls_and_other_messages_pass(shop):
    shop.send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    shop.call("get_order", {"id": 7})
    shop.send({"jsonrpc": "2.0", "id": 2, "result": {}})
    assert [m.get("method") for m in shop.server.lines()] == ["initialize", "tools/call", None]
    assert shop.server.lines()[1]["params"]["arguments"] == {"id": 7}
    assert not shop.client.lines()


def test_blocked_calls_never_reach_the_server(shop):
    shop.call("run_query", {"sql": "DROP TABLE users"}, id="a")
    shop.send({"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "file:///app/%2Eenv"}})
    first, second = shop.client.lines()
    assert first["id"] == "a" and first["result"]["isError"] and "sql.drop" in first["result"]["content"][0]["text"]
    assert second["id"] == 2 and "files.secret" in second["error"]["message"]
    assert not shop.server.lines()


def test_an_approved_call_is_forwarded_once(shop):
    shop.call("create_refund", {"amount": 1200})
    wait_for(shop.server.lines)
    assert "mcp__shop__create_refund" in shop.gate.messenger.asked[0].summary and shop.status() == "running"
    shop.proxy.from_server(b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}\n')
    assert shop.status() == "succeeded" and len(shop.server.lines()) == 1 and len(shop.client.lines()) == 1


@pytest.mark.parametrize("answer", [{"error": {"code": 1, "message": "x"}}, {"result": {"isError": True, "content": []}}])
def test_a_failed_call_is_recorded_as_uncertain(shop, answer):
    shop.call("create_refund")
    wait_for(shop.server.lines)
    shop.proxy.from_server(json.dumps({"jsonrpc": "2.0", "id": 1, **answer}).encode())
    assert shop.status() == "uncertain"


def test_a_refused_call_is_explained(tmp_path):
    shop = Setup(tmp_path, "no")
    shop.call("create_refund")
    wait_for(shop.client.lines)
    assert "said no" in shop.client.lines()[0]["result"]["content"][0]["text"] and not shop.server.lines()


def test_no_answer_is_refused(tmp_path):
    shop = Setup(tmp_path, "", seconds=0.2)
    shop.call("create_refund")
    wait_for(shop.client.lines)
    assert "in time" in shop.client.lines()[0]["result"]["content"][0]["text"] and not shop.server.lines()


def test_other_calls_continue_while_one_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "PROGRESS_SECONDS", 0.02)
    shop = Setup(tmp_path, "")
    shop.call("create_refund", id=1, _meta={"progressToken": "p"})
    shop.gate.messenger.seen.wait(5)
    shop.call("get_order", id=2)
    assert [m["id"] for m in shop.server.lines()] == [2]
    wait_for(lambda: len(shop.client.lines()) > 1)
    steps = [m["params"]["progress"] for m in shop.client.lines()]
    assert shop.client.lines()[0]["params"]["progressToken"] == "p" and steps == sorted(set(steps)) and steps[-1] < 1
    shop.call("create_refund", id=1)  # The same id again, while the first still waits.
    assert "already in use" in json.dumps(shop.client.lines()[-1])


def test_a_cancelled_call_never_runs(tmp_path):
    shop = Setup(tmp_path, "")
    shop.call("create_refund")
    shop.gate.messenger.seen.wait(5)
    shop.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    request = shop.gate.messenger.asked[0]
    assert "expired" in shop.gate.queue.reply(f"ok {request.code}", user="me", conversation="chat").message
    wait_for(lambda: not shop.proxy.waiting)
    assert not shop.server.lines() and not shop.client.lines()
    shop.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}})
    assert shop.server.lines()[0]["params"]["requestId"] == 99  # Not ours, so the server hears it.


def test_a_disconnect_stops_waiting_calls(tmp_path):
    shop = Setup(tmp_path, "")
    shop.call("create_refund")
    shop.gate.messenger.seen.wait(5)
    shop.proxy.close()
    wait_for(lambda: not shop.proxy.waiting)
    assert shop.status() == "expired" and not shop.server.lines()


def test_messages_cannot_be_read_two_ways(shop):
    shop.send(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"drop","name":"get_order","arguments":{}}}')
    assert shop.server.getvalue().count(b"name") == 1 and b"get_order" in shop.server.getvalue()


@pytest.mark.parametrize("line", [
    b"not json", b'[{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_x"}}]', b'{"id":1,"x":NaN}', b'{"id":1,"x":1e999}',
    b'{"id":1,"method":"tools/call"}', b'{"id":1,"method":"tools/call","params":{"name":5}}', b"[" * 100_000,
    b'{"id":1,"method":"tools/call","params":{"name":"get_x","arguments":[]}}', b'{"method":"tools/call","params":{"name":"get_x"}}',
    b'{"id":null,"method":"tools/call","params":{"name":"get_x"}}', b'{"id":1,"method":"resources/read","params":{}}',
])
def test_unreadable_messages_are_refused(shop, line):
    shop.send(line)
    assert not shop.server.lines() and len(shop.client.lines()) == 1


def test_secrets_are_removed_from_results(shop):
    shop.proxy.from_server(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
        "content": [{"type": "text", "text": SECRET}, {"type": "image", "data": SECRET}], "nextCursor": SECRET}}).encode())
    shop.proxy.from_server(json.dumps({"id": 2, "error": {"code": 1, "message": SECRET}}).encode())
    first, second = shop.client.lines()
    assert first["result"]["content"][0]["text"] == "[REDACTED:token]"
    assert first["result"]["content"][1]["data"] == first["result"]["nextCursor"] == SECRET
    assert second["error"]["message"] == "[REDACTED:token]"
    untouched = b'{"id":3, "result":{"content":[ ]}}\r\n'
    shop.proxy.from_server(untouched)
    assert shop.client.getvalue().endswith(untouched.strip() + b"\n")


def test_limits_use_the_name_given_to_the_server(tmp_path):
    rules = parse_rules('[[tool]]\nmatch = "mcp__shop__*refund"\namount_field = "amount"\nask_above = 200\nblock_above = 5000')
    shop = Setup(tmp_path, rules=rules)
    shop.call("create_refund", {"amount": 50}, id=1)
    shop.call("create_refund", {"amount": 9000}, id=2)
    assert [m["id"] for m in shop.server.lines()] == [1] and [m["id"] for m in shop.client.lines()] == [2]
    assert not shop.gate.messenger.asked


SERVER = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "quit": sys.exit(3)
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": "ran " + m["params"]["name"] + " \\u00e9"}]}}), flush=True)
"""


@pytest.fixture
def program(tmp_path, monkeypatch):
    """The real command as a separate process, with a home folder of its own."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    setup.save_config(tmp_path / ".quoravolt", {"channel": "telegram", "token": "123456789:" + "AAfake-" * 5,
                                                "approver": "telegram:1", "conversation": "telegram:1"})
    (tmp_path / "server.py").write_text(SERVER)
    process = subprocess.Popen([sys.executable, "-m", "quoravolt", "mcp", "--name", "shop", "--", sys.executable, str(tmp_path / "server.py")],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with process:  # Closes the pipes, including any a test has closed already.
        yield process
        process.kill()


def ask(process, tool, **args):
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode() + b"\n")
    process.stdin.flush()
    return json.loads(process.stdout.readline())["result"]


def test_the_real_program(program):
    assert ask(program, "get_order")["content"][0]["text"] == "ran get_order é"
    assert "sql.drop" in ask(program, "run", sql="DROP TABLE x")["content"][0]["text"]
    program.stdin.close()
    assert program.wait(10) == 0


def test_it_ends_when_the_server_ends(program):
    program.stdin.write(b'{"method":"quit"}\n')
    program.stdin.flush()
    assert program.wait(10) == 3


def test_it_does_not_start_without_a_chat_connection(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup, "HOME", tmp_path)
    assert cli.main(["mcp", "--name", "x", "--", sys.executable]) == 1
    assert "not connected" in capsys.readouterr().err
