import pytest

from quoravolt import Action, RulesError, decide, scrub, scrub_value
from quoravolt.cli import main
from quoravolt.rules import load_rules, parse_rules

SQL = [
    ("SELECT * FROM a WHERE x = 'DROP TABLE b'", "allow"),
    ("WITH x AS (SELECT 1) SELECT * FROM x", "allow"),
    ("SHOW TABLES", "allow"),
    ("-- DROP TABLE a\nSELECT 1", "allow"),
    ("INSERT INTO a VALUES (1)", "ask"),
    ("UPDATE a SET x = 1 WHERE id = 1", "ask"),
    ("DELETE FROM a WHERE id = $1", "ask"),
    ("ALTER TABLE a DROP COLUMN b", "ask"),
    ("DROP INDEX i", "ask"),
    ("GRANT ALL ON a TO b", "ask"),
    ("CALL wipe()", "ask"),
    ("EXPLAIN ANALYZE DELETE FROM a", "ask"),
    ("SELECT pg_read_file('/etc/passwd')", "ask"),
    ("SELECT * INTO b FROM a", "ask"),
    ("COPY a TO PROGRAM 'sh'", "ask"),
    ("not sql at all (", "ask"),
    ("drop table a", "block"),
    ("DROP TABLE IF EXISTS a CASCADE", "block"),
    ("DROP SCHEMA public CASCADE", "block"),
    ("DROP\n/* hi */\nTABLE a", "block"),
    ("/*!50000 DROP TABLE a */", "block"),
    ("SELECT 1; TRUNCATE TABLE a", "block"),
    ("DELETE FROM a", "block"),
    ("DELETE FROM a WHERE 1 = 1", "block"),
    ("DELETE FROM a WHERE TRUE", "block"),
    ("DELETE FROM a WHERE id = id", "block"),
    ("DELETE FROM a WHERE id = 1 OR 1 = 1", "block"),
    ("UPDATE a SET x = 1", "block"),
    ("WITH d AS (DELETE FROM a RETURNING *) SELECT * FROM d", "block"),
    (r"SELECT 'a\'; DROP TABLE x; --'", "block"),
]


@pytest.mark.parametrize("sql,outcome", SQL)
def test_sql(sql, outcome):
    decision = decide(Action("sql", sql))
    assert decision.outcome == outcome, decision


@pytest.mark.parametrize("kind,text,outcome", [
    ("read", "src/app.py", "allow"), ("read", ".env.example", "allow"), ("read", ".env", "block"),
    ("read", r"C:\app\.ENV", "block"), ("read", "/x/../home/me/.ssh/id_rsa", "block"), ("read", "a/.env::$DATA", "block"),
    ("write", "src/app.py", "allow"), ("write", "/home/me/.claude/settings.json", "block"),
    ("write", "/home/me/.claude/x/../settings.json", "block"), ("write", "/home/me/.quoravolt/rules.toml", "block"),
    ("web", "https://github.com/a/b", "allow"), ("web", "https://github.com.evil.example/", "ask"),
    ("web", "https://evil.example/", "ask"), ("web", "https://github.com\\@evil.example/", "ask"),
    ("web", "https://evil.example/?q=aGVsbG8gd29ybGQgdGhpcyBpcyBhIHNlY3JldA9x", "block"),
    ("web", "https://github.com/?e=sam%40company.com", "block"),
    ("nonsense", "x", "block"),
])
def test_places(kind, text, outcome):
    decision = decide(Action(kind, text))
    assert decision.outcome == outcome, decision


def test_redaction_marker_is_never_written_back():
    assert decide(Action("write", "a.py", {"content": "key = '[REDACTED:token]'"})).outcome == "block"


@pytest.mark.parametrize("name,args,outcome", [
    ("mcp__db__list_tables", {}, "allow"), ("getCustomer", {"id": 1}, "allow"),
    ("get_and_delete", {}, "ask"), ("mystery", {}, "ask"), ("create_refund", {"amount": 5}, "ask"),
    ("execute_sql", {"query": "SELECT 1"}, "allow"), ("execute_sql", {"query": "DROP TABLE a"}, "block"),
    ("run", {"steps": [{"command": "rm -rf /"}]}, "block"), ("read_file", {"path": "/app/.env"}, "block"),
    ("fetch", {"url": "https://evil.example"}, "ask"),
])
def test_tools(name, args, outcome):
    decision = decide(Action("tool", name, args))
    assert decision.outcome == outcome, decision


REFUNDS = parse_rules('[[tool]]\nmatch = "*refund*"\namount_field = "amount"\nask_above = 200\nblock_above = 5000')


@pytest.mark.parametrize("amount,outcome", [
    (200, "allow"), ("$150.00", "allow"), (200.01, "ask"), (1200, "ask"), ("1,200", "ask"), (5001, "block"), ("9,00,000", "block"),
    (None, "ask"), (-5, "ask"), (float("nan"), "ask"), (float("inf"), "ask"), (True, "ask"), ("lots", "ask"), ([1], "ask"),
])
def test_amounts(amount, outcome):
    assert decide(Action("tool", "create_refund", {"amount": amount}), REFUNDS).outcome == outcome


def test_outcomes_can_be_changed_but_not_the_guard():
    rules = parse_rules('[outcomes]\n"sql.*" = "ask"\n"sql.drop" = "allow"')
    assert decide(Action("sql", "DROP TABLE a"), rules).outcome == "allow"
    assert decide(Action("sql", "DELETE FROM a"), rules).outcome == "ask"
    with pytest.raises(RulesError):
        parse_rules('[outcomes]\n"guard.tamper" = "allow"')


@pytest.mark.parametrize("text", [
    "nope", "[outcome]", '[outcomes]\n"sql.dorp" = "ask"', '[outcomes]\n"sql.drop" = "maybe"', '[sql]\ndialect = "postgras"',
    '[[tool]]\noutcome = "ask"', '[[tool]]\nmatch = "x"\nask_above = 5', '[[tool]]\nmatch = "x"\namount_field = "a"',
    '[[tool]]\nmatch = "x"\namount_field = "a"\nask_above = -1', '[web]\nallow_domains = "x.com"', '[web]\nallow_domains = ["*"]',
    "tool = 5", "outcomes = 5", "[[tool]]\nmatch = 'x'\noutcome = ['ask']", "tool = [5]",
])
def test_mistakes_in_rules_are_errors(text):
    with pytest.raises(RulesError):
        parse_rules(text)


def test_example_rules_load():
    rules = load_rules("quoravolt.example.toml")
    assert rules.domain_allowed("a.example.com") and not rules.domain_allowed("badexample.com")


def test_errors_inside_the_engine_block():
    assert decide(Action("bash", None)).rules == ("guard.error",)


# Built from pieces so secret scanners do not flag this file.
FAKE = ["sk-" + "a1B2" * 8, "ghp_" + "a1B2" * 9, "AKIA" + "ABCD" * 4, "xoxb-" + "123456-" * 3 + "abc",
        "123456789:AA" + "b1C2" * 8 + "x", "eyJ" + "a" * 12 + ".eyJ" + "b" * 12 + "." + "c" * 12,
        "-----BEGIN RSA " + "PRIVATE KEY-----\nabc\n-----END RSA " + "PRIVATE KEY-----"]


@pytest.mark.parametrize("secret", FAKE)
def test_secrets_are_removed(secret):
    text, found = scrub(f"before {secret} after")
    assert text.startswith("before [REDACTED:") and text.endswith("] after") and sum(found.values()) == 1


@pytest.mark.parametrize("text,gone", [
    ("DB_PASSWORD=hunter2hunter2", "hunter2"), ('{"client_secret": "abcd1234efgh"}', "abcd1234"),
    ("postgres://me:s3cretpw@db/shop", "s3cretpw"), ("Authorization: Bearer abc123def456ghi789", "abc123"),
])
def test_named_secrets_are_removed(text, gone):
    assert gone not in scrub(text)[0]


@pytest.mark.parametrize("text", [
    "token = get_token()", "password = request.form['password']", "const apiKey = process.env.API_KEY",
    'API_KEY="$OTHER"', "API_KEY=your_key_here", "max_tokens: 1600", "commit 9fceb02d0ae598e95dc970b74767f19372d61af8",
    "def test(token: str) -> None:", "mail sam@company.com or call",
])
def test_ordinary_code_is_left_alone(text):
    assert scrub(text) == (text, {})


def test_scrubbing_twice_changes_nothing_more():
    once = scrub("DB_PASSWORD=hunter2hunter2\npostgres://me:s3cretpw@db")[0]
    assert scrub(once)[0] == once


def test_personal_data_and_nested_values():
    text = scrub("sam@company.com 4242 4242 4242 4242 1234 5678 9012 3456", personal=True)[0]
    assert text == "[REDACTED:email] [REDACTED:card] 1234 5678 9012 3456"
    assert scrub_value({"a": [1, FAKE[0]]}) == {"a": [1, "[REDACTED:token]"]}


def test_command_line(capsys):
    assert main(["check", "ls"]) == 0
    assert main(["check", "rm -rf src"]) == 10
    assert main(["check", "DROP TABLE a", "--kind", "sql", "--json"]) == 20
    assert '"sql.drop"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["check", "ls", "--rules", "missing.toml"])
