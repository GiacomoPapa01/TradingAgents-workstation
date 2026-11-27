"""The bot has one path to the broker: DemoExecutor -> OrderDesk (docs/BOT_SPEC.md sections 3, 9.1, 14).

These tests read the source code (AST) of the bot package and of the quant modules the bot uses and
fail if anything can reach eToro or the network another way, could address a real account, or could
reach the order desk from outside ``DemoExecutor`` (direct calls, the private ``_desk``, reflection,
dynamic imports). The checker is itself tested against the bypass snippets of the security review.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "tradingagents" / "bot"
QUANT_FILES = [ROOT / "tradingagents" / "quant" / name for name in ("bb_rule.py", "bot_risk.py", "trade_sim.py")]
BOT_FILES = sorted(BOT_DIR.rglob("*.py"))
ALL_FILES = BOT_FILES + QUANT_FILES

FORBIDDEN_CALLS = {"create_order", "close_position", "cancel_order", "_call", "costs", "EtoroClient", "EtoroConfig"}
NETWORK_MODULES = {"requests", "httpx", "urllib", "urllib3", "socket", "http", "aiohttp", "websocket", "websockets"}
EXECUTOR = BOT_DIR / "executor.py"

# The desk's order methods: only DemoExecutor (in executor.py) may call them.
ORDER_METHODS = {"submit", "submit_close", "preview", "preview_close"}
# Reflection and dynamic code: nothing in the bot needs them, and each one defeats a name-based check.
REFLECTION_NAMES = {"getattr", "setattr", "delattr", "vars", "globals", "locals", "exec", "eval", "compile",
                    "__import__"}
REFLECTION_ATTRIBUTES = {"__dict__", "__globals__", "__builtins__", "__getattribute__", "__subclasses__"}
FORBIDDEN_IMPORT_ROOTS = {"importlib", "builtins", "runpy", "ctypes", "pickle", "marshal",
                          "operator", "inspect", "functools"}  # methodcaller / getmembers / partial reach anything
# Building an OrderDesk is the executor's job alone.
DESK_FACTORY_PREFIX = "desk_from"
FORBIDDEN_IMPORT_PREFIXES = ("tradingagents.dashboard", "tradingagents.broker.etoro")


def parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_modules(tree: ast.AST) -> list[str]:
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            names.append(base)
            names.extend(f"{base}.{alias.name}" for alias in node.names)
    return names


def called_names(tree: ast.AST) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                out.append(func.id)
            elif isinstance(func, ast.Attribute):
                out.append(func.attr)
    return out


def rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


def _walk(node: ast.AST, inside_executor: bool):
    """Every node with a flag: is it inside the ``DemoExecutor`` class body?"""
    yield node, inside_executor
    now = inside_executor or (isinstance(node, ast.ClassDef) and node.name == "DemoExecutor")
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, now)


def violations(tree: ast.AST, path: Path) -> list[str]:
    """Everything in ``tree`` (the source of ``path``) that could bypass the confirmation gate."""
    is_executor_file = path.name == "executor.py" and path.parent.name == "bot"
    holds_the_word = is_executor_file or (path.name == "config.py" and path.parent.name == "bot")
    found: list[str] = []
    for node, in_executor in _walk(tree, False):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Name) and node.id in REFLECTION_NAMES | FORBIDDEN_IMPORT_ROOTS:
            found.append(f"{line}: uses the name {node.id}")
        if isinstance(node, ast.Name) and node.id.startswith(DESK_FACTORY_PREFIX) and not is_executor_file:
            found.append(f"{line}: uses the desk factory {node.id} outside executor.py")
        if isinstance(node, ast.keyword):
            if node.arg == "typed" and not (isinstance(node.value, ast.Name) and node.value.id == "typed"):
                found.append(f"{node.value.lineno}: passes a typed= that is not the user's typed answer")
            if node.arg == "autoconfirm" and isinstance(node.value, ast.Constant) and node.value.value is True:
                found.append(f"{node.value.lineno}: forces autoconfirm=True")
        if isinstance(node, ast.Call) and not holds_the_word:
            for value in [*node.args, *(k.value for k in node.keywords)]:
                if isinstance(value, ast.Name) and value.id == "CONFIRM_WORD":
                    found.append(f"{value.lineno}: passes CONFIRM_WORD as an argument")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(DESK_FACTORY_PREFIX) and not is_executor_file:
                found.append(f"{line}: reaches the desk factory .{node.attr} outside executor.py")
            if node.attr in REFLECTION_ATTRIBUTES:
                found.append(f"{line}: reads .{node.attr}")
            if node.attr == "_desk" and not (is_executor_file and in_executor):
                found.append(f"{line}: reaches ._desk outside DemoExecutor")
            if node.attr in ("import_module", "__import__"):
                found.append(f"{line}: calls .{node.attr}")
            if node.attr == "client":
                found.append(f"{line}: reads .client")
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in ORDER_METHODS and not (is_executor_file and in_executor):
                found.append(f"{line}: calls {name}() outside DemoExecutor")
            if name in FORBIDDEN_CALLS:
                found.append(f"{line}: calls {name}()")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if isinstance(node, ast.ImportFrom):
                names += [f"{node.module or ''}.{alias.name}" for alias in node.names]
            if isinstance(node, ast.ImportFrom) and not is_executor_file:
                found += [f"{line}: imports the desk factory {a.name}" for a in node.names
                          if a.name.startswith(DESK_FACTORY_PREFIX)]
            for name in names:
                if name.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                    found.append(f"{line}: imports {name}")
                if name.startswith(FORBIDDEN_IMPORT_PREFIXES):
                    found.append(f"{line}: imports {name}")
                if name.split(".")[0] in NETWORK_MODULES:
                    found.append(f"{line}: imports {name}")
    return found


def check_source(source: str, filename: str = "tradingagents/bot/runner.py") -> list[str]:
    return violations(ast.parse(source), ROOT / filename)


@pytest.mark.unit
def test_the_scan_sees_the_expected_files():
    assert {p.name for p in BOT_FILES} >= {"__init__.py", "__main__.py", "config.py", "executor.py", "journal.py",
                                           "lock.py", "market_data.py", "proposals.py", "runner.py", "state.py"}
    assert all(p.exists() for p in QUANT_FILES)
    assert sorted(BOT_DIR.rglob("*.py")) == BOT_FILES  # recursive: a file in a subfolder is scanned too


@pytest.mark.unit
@pytest.mark.parametrize("path", BOT_FILES, ids=rel)
def test_no_bot_file_can_bypass_the_confirmation_gate(path):
    assert violations(parse(path), path) == []


# -- the reviewer's bypass snippets (probe_ast.py) and more variants must all be caught ----------


BYPASSES = {
    "direct submit on a desk held by the runner": "def f(desk, token):\n    desk.submit(token)\n",
    "direct submit_close": "def f(desk, token):\n    desk.submit_close(token)\n",
    "direct preview": "def f(desk, ticket):\n    return desk.preview(ticket)\n",
    "direct preview_close": "def f(desk):\n    return desk.preview_close(1)\n",
    "reaching past the executor": "def f(executor, token):\n    executor._desk.submit_close(token)\n",
    "private desk read": "def f(executor):\n    return executor._desk\n",
    "getattr to hide .client": 'def f(desk):\n    return getattr(desk, "cli" + "ent")\n',
    "getattr of the order method": 'def f(desk):\n    return getattr(desk, "sub" + "mit")\n',
    "setattr": 'def f(desk):\n    setattr(desk, "environment", "demo")\n',
    "vars": "def f(desk):\n    return vars(desk)\n",
    "__dict__": 'def f(desk):\n    return desk.__dict__["client"]\n',
    "an alias of getattr": "g = getattr\n",
    "importlib import": "import importlib\n",
    "importlib from-import": "from importlib import import_module\n",
    "dynamic import of the etoro client": 'import importlib\nimportlib.import_module("tradingagents.broker.etoro")\n',
    "__import__": 'def f():\n    return __import__("tradingagents.broker.etoro")\n',
    "exec": 'def f():\n    exec("1")\n',
    "eval": 'def f():\n    return eval("1")\n',
    "builtin compile": 'def f():\n    return compile("1", "x", "eval")\n',
    "dashboard import": "from tradingagents.dashboard.app import Workspace\n",
    "dashboard module import": "import tradingagents.dashboard\n",
    "etoro client import": "from tradingagents.broker.etoro import EtoroClient\n",
    "etoro module import": "import tradingagents.broker.etoro\n",
    "client attribute": "def f(desk):\n    return desk.client\n",
    "network import": "import requests\n",
    "create_order": "def f(client):\n    client.create_order({})\n",
    # the second review round (probe_ast2.py)
    "operator.methodcaller":
        'from operator import methodcaller\ndef f(d, tok):\n    methodcaller("sub" + "mit", tok)(d)\n',
    "operator module": "import operator\n",
    "inspect.getmembers to reach _desk":
        'import inspect\ndef f(ex):\n    return dict(inspect.getmembers(ex))["_" + "desk"]\n',
    "functools.partial": "from functools import partial\n",
    "desk factory re-exported by the executor":
        "from tradingagents.bot.executor import desk_from_environment as mk\ndef f():\n    return mk(None).positions()\n",
    "desk factory through the module":
        "from tradingagents.bot import executor as ex\ndef f():\n    return ex.desk_from_env(None)\n",
    "desk factory from the broker": "from tradingagents.broker.orders import desk_from_env\n",
    "hardcoded confirmation word":
        "from tradingagents.bot.config import CONFIRM_WORD\ndef f(executor, b):\n"
        "    executor.send(b.previews, typed=CONFIRM_WORD)\n",
    "a literal as the typed answer": 'def f(executor, b):\n    executor.send(b.previews, typed="CONFERMO")\n',
    "confirmation word as a positional argument":
        "from tradingagents.bot.config import CONFIRM_WORD\ndef f(executor, b):\n    executor.send(b.previews, CONFIRM_WORD)\n",
    "autoconfirm forced in the config":
        "from tradingagents.bot.config import BotConfig\ncfg = BotConfig(autoconfirm=True)\n",
}


@pytest.mark.unit
@pytest.mark.parametrize("source", list(BYPASSES.values()), ids=list(BYPASSES))
def test_every_bypass_snippet_is_caught_in_the_runner(source):
    assert check_source(source), f"not caught:\n{source}"


@pytest.mark.unit
def test_the_complete_probe_of_the_review_is_caught_line_by_line():
    evil = (
        "import importlib\n"
        "from tradingagents.dashboard.app import Workspace\n"
        "def bypass(desk, token, executor):\n"
        "    desk.submit(token)\n"
        "    executor._desk.submit_close(token)\n"
        '    getattr(desk, "cli" + "ent")\n'
        '    getattr(desk.__dict__["client"], "create_" + "order")({}, request_id="x")\n'
        '    importlib.import_module("tradingagents.broker.etoro")\n'
    )
    lines = {int(item.split(":")[0]) for item in check_source(evil)}
    assert {1, 2, 4, 5, 6, 7, 8} <= lines


@pytest.mark.unit
def test_order_calls_are_allowed_only_inside_demoexecutor_in_the_executor_file():
    inside = ("class DemoExecutor:\n    def _send(self, token):\n        return self._desk.submit(token)\n")
    assert check_source(inside, "tradingagents/bot/executor.py") == []
    outside_class = "def helper(desk, token):\n    return desk.submit(token)\n"
    assert check_source(outside_class, "tradingagents/bot/executor.py")
    other_class = "class Helper:\n    def go(self, desk, token):\n        return desk.submit(token)\n"
    assert check_source(other_class, "tradingagents/bot/executor.py")
    same_code_elsewhere = inside
    assert check_source(same_code_elsewhere, "tradingagents/bot/runner.py")
    assert check_source(same_code_elsewhere, "tradingagents/bot/sub/executor.py")


@pytest.mark.unit
def test_a_file_in_a_subfolder_of_the_bot_package_would_be_scanned(tmp_path):
    folder = tmp_path / "tradingagents" / "bot" / "sub"
    folder.mkdir(parents=True)
    (folder / "sneaky.py").write_text("def f(desk, t):\n    desk.submit(t)\n", encoding="utf-8")
    found = sorted((tmp_path / "tradingagents" / "bot").rglob("*.py"))
    assert [p.name for p in found] == ["sneaky.py"]
    assert violations(parse(found[0]), found[0])


# -- the original structural checks ---------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("path", ALL_FILES, ids=rel)
def test_no_call_to_the_order_endpoints_or_to_client_construction(path):
    found = sorted(set(called_names(parse(path))) & FORBIDDEN_CALLS)
    assert found == [], f"{rel(path)} calls {found}"


@pytest.mark.unit
@pytest.mark.parametrize("path", ALL_FILES, ids=rel)
def test_no_network_library_is_imported(path):
    roots = {name.split(".")[0] for name in imported_modules(parse(path))}
    assert roots & NETWORK_MODULES == set(), f"{rel(path)} imports {roots & NETWORK_MODULES}"


@pytest.mark.unit
@pytest.mark.parametrize("path", ALL_FILES, ids=rel)
def test_nothing_reaches_for_a_client_attribute(path):
    hits = [node.lineno for node in ast.walk(parse(path)) if isinstance(node, ast.Attribute) and node.attr == "client"]
    assert hits == [], f"{rel(path)} reads .client at lines {hits}"


@pytest.mark.unit
@pytest.mark.parametrize("path", ALL_FILES, ids=rel)
def test_no_string_real_is_compared_with_anything(path):
    """No ``== "real"``, ``in ("real", ...)`` or match on it: except the settlement check."""
    hits = []
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Compare):
            if any(isinstance(side, ast.Name) and side.id == "settlement" for side in [node.left, *node.comparators]):
                continue  # the one allowed use: the settlement check of the preview
            for side in [node.left, *node.comparators]:
                strings = [side] if isinstance(side, ast.Constant) else list(ast.walk(side))
                for item in strings:
                    if isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value.lower() == "real":
                        hits.append(node.lineno)
    assert hits == [], f"{rel(path)} compares with 'real' at lines {hits}"


@pytest.mark.unit
def test_the_word_real_appears_in_the_bot_package_only_as_the_settlement_check():
    for path in BOT_FILES:
        lines = [n.lineno for n in ast.walk(parse(path)) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and n.value.strip().lower() == "real"]
        if path == EXECUTOR:
            assert len(lines) == 1, "executor.py must use the word 'real' only for the settlement check"
            source = path.read_text(encoding="utf-8").splitlines()[lines[0] - 1]
            assert 'settlement != "real"' in source
        else:
            assert lines == [], f"{rel(path)} uses the string 'real' at lines {lines}"


@pytest.mark.unit
def test_only_the_executor_imports_the_broker():
    importers = []
    for path in BOT_FILES:
        mods = imported_modules(parse(path))
        if any(m == "tradingagents.broker" or m.startswith("tradingagents.broker.") for m in mods):
            importers.append(path.name)
    assert importers == ["executor.py"]


@pytest.mark.unit
def test_the_executor_imports_only_the_orders_module_of_the_broker():
    broker = [m for m in imported_modules(parse(EXECUTOR)) if m.startswith("tradingagents.broker")]
    assert {m for m in broker if m.count(".") == 2} == {"tradingagents.broker.orders"}


@pytest.mark.unit
@pytest.mark.parametrize("path", QUANT_FILES, ids=rel)
def test_the_quant_modules_do_not_know_the_broker(path):
    mods = imported_modules(parse(path))
    assert [m for m in mods if "broker" in m] == []
    assert [m for m in mods if m.startswith("tradingagents.bot")] == []


@pytest.mark.unit
def test_the_runner_never_holds_an_order_desk():
    """The desk is built inside DemoExecutor.from_env: the runner has no desk to call or to pass around."""
    tree = parse(BOT_DIR / "runner.py")
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attributes = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"OrderDesk", "desk_from_env", "desk_from_environment", "OrderTicket", "GuardError"}
    assert "desk" not in names and "_desk" not in attributes
    assert "from_env" in attributes
    executor = next(n for n in ast.walk(parse(EXECUTOR)) if isinstance(n, ast.ClassDef) and n.name == "DemoExecutor")
    methods = {n.name for n in executor.body if isinstance(n, ast.FunctionDef)}
    assert "from_env" in methods


@pytest.mark.unit
def test_the_runner_and_the_command_line_only_go_through_the_executor():
    for name in ("runner.py", "__main__.py", "state.py", "journal.py", "lock.py", "proposals.py", "market_data.py",
                 "config.py"):
        mods = imported_modules(parse(BOT_DIR / name))
        assert not any("broker" in m for m in mods), name


@pytest.mark.unit
def test_no_bot_file_reads_a_mode_switch_from_the_environment_or_the_arguments():
    for path in BOT_FILES:
        text = path.read_text(encoding="utf-8")
        for forbidden in ("ETORO_ALLOW_REAL_TRADING", "ETORO_ENV", "allow_real", "--real", "--reale"):
            assert forbidden not in text, f"{rel(path)} mentions {forbidden}"


@pytest.mark.unit
def test_the_executor_has_no_method_that_sends_an_arbitrary_body():
    tree = parse(EXECUTOR)
    executor = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "DemoExecutor")
    public = {n.name for n in executor.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")}
    assert public == {"positions", "preview_all", "describe", "send", "order_status", "from_env", "config",
                      "require_safe_order_cap", "autoconfirm_active", "etoro_eurusd"}
    for node in ast.walk(executor):
        if isinstance(node, ast.FunctionDef):
            args = {a.arg for a in node.args.args + node.args.kwonlyargs}
            assert not args & {"body", "payload", "order_body", "client"}, node.name
