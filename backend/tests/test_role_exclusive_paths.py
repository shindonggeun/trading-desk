"""#1227 the role-only paths of the backend deploy selector, checked against the code.

``scripts/jenkins/backend-deploy-targets.sh`` replaces only the roles whose merged PRs carry their
``backend-<role>`` label, and ``.github/labeler.yml`` gives a PR one role label only when every backend file it
changes is in that role's list below. A module in the wrong list would ship to one container while another
still runs the old copy - so a module is listed only when the code proves that only its role runs it, and this
test fails as soon as a new import (or a use outside the screens) would make that untrue. Anything not listed is
shared: every role is replaced, the safe default.

Every role starts the same ``desk.api:create_app``, so every module is *imported* everywhere. What differs is
what *runs*: only the api container gets requests (collector · analyst listen on 127.0.0.1 for their health
check alone - docker-compose-backend.yml), and each background job runs where ``desk.roles`` puts it.

- ``api`` (screens): a module that only ``desk.api`` (or another api-only module) imports, and that ``desk.api``
  touches only inside route handlers - or in a ``create_app`` helper reached only from them, or as a router
  passed to ``app.include_router``. Not ``/api/health``: every role answers it. Not code ``create_app`` runs
  itself (a store built at start-up), a middleware, or a job.
- ``collector`` / ``analyst``: the modules #965 started with, each reviewed by hand; the test pins who imports
  them, so a new importer has to be looked at again.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESK = ROOT / "backend" / "desk"

# role -> {module: the desk modules allowed to import it}. The one table: labeler.yml and the selector must
# list exactly these files (backend/desk/<module>.py), and backend-deploy-targets.test.sh checks the two agree.
ROLE_ONLY: dict[str, dict[str, frozenset[str]]] = {
    "api": {
        # #965 runs in the api's prewarm job (roles: prewarm -> api) and is read by GET /api/status
        "prewarm": frozenset({"api"}),
        # #1227 screens only (route handlers): checked by _screen_only below
        "chart_memos": frozenset({"api"}),
        "daily_resistance": frozenset({"api"}),
        "earnings_preview": frozenset({"api"}),
        "line_basis": frozenset({"api"}),
        "market_watchboard": frozenset({"api"}),
        "regime": frozenset({"api"}),
        "review": frozenset({"api"}),
    },
    "collector": {
        # #965 the nq_fast job (roles: nq_fast -> collector); nq_latency_audit is an offline audit CLI
        "nq_fast": frozenset({"api", "nq_latency_audit"}),
    },
    "analyst": {
        # #965 the StateDiffer of a run (runner), and runs execute in the analyst (desk.run_queue)
        "events": frozenset({"runner"}),
    },
}

# api-only modules checked by the screen rule (prewarm is a job, reviewed by hand like the other two roles)
SCREEN_ONLY = frozenset(ROLE_ONLY["api"]) - {"prewarm"}

_HTTP = {"get", "post", "put", "delete", "patch"}


def _module_name(path: Path) -> str:
    rel = path.relative_to(DESK).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _targets(node: ast.AST, package: list[str]) -> list[str]:
    """The desk modules an import statement may name, relative to ``desk`` (``from . import x``,
    ``from desk import x``, ``import desk.x``, ``from .x import y`` all count)."""
    if isinstance(node, ast.Import):
        return [a.name.removeprefix("desk.") for a in node.names if a.name.startswith("desk.")]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level:
        base = package[: len(package) - (node.level - 1)]
        full = ".".join([*base, *([node.module] if node.module else [])])
    else:
        full = node.module or ""
    if full == "desk":
        mod = ""
    elif full.startswith("desk."):
        mod = full[len("desk."):]
    else:
        return []
    return [mod, *(f"{mod}.{a.name}" if mod else a.name for a in node.names)]


def _importers() -> dict[str, set[str]]:
    """module -> the desk modules that import it anywhere (top level or inside a function), migrations aside."""
    modules = {_module_name(p): p for p in DESK.rglob("*.py") if "migrations" not in p.parts}
    by: dict[str, set[str]] = defaultdict(set)
    for name, path in modules.items():
        package = ["desk", *name.split(".")] if path.name == "__init__.py" else ["desk", *name.split(".")[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for target in _targets(node, package):
                if target in modules and target != name:
                    by[target].add(name)
    return by


def _route(fn: ast.AST) -> str | None:
    """The path of an ``@app.<method>(path)`` handler, else None."""
    for d in getattr(fn, "decorator_list", []):
        if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in _HTTP
                and isinstance(d.func.value, ast.Name) and d.func.value.id == "app"
                and d.args and isinstance(d.args[0], ast.Constant)):
            return d.args[0].value
    return None


_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _own_defs(scope: ast.AST) -> dict[str, list[ast.AST]]:
    """Functions defined directly in ``scope`` (not inside a nested function), by name."""
    out: dict[str, list[ast.AST]] = defaultdict(list)

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                out[child.name].append(child)
            if not isinstance(child, _FUNCS):
                walk(child)

    walk(scope)
    return out


def _screen_only(source: str | None = None, modules: frozenset[str] | None = None) -> dict[str, list[str]]:
    """For each SCREEN_ONLY module, where ``desk.api`` touches it outside the screens (empty = screens only).

    A screen is a route handler (not ``/api/health``) that nothing else in ``create_app`` calls by name, or a
    function defined there that only screens call - matched by the definition a name resolves to, so two
    helpers with the same name do not vouch for each other."""
    tree = ast.parse(source if source is not None else (DESK / "api.py").read_text(encoding="utf-8"))
    watched = SCREEN_ONLY if modules is None else modules
    outside: dict[str, list[str]] = {m: [] for m in watched}
    local: dict[str, str] = {}        # name in desk.api -> module
    top = {id(n) for n in tree.body}
    for node in ast.walk(tree):
        names = _targets(node, ["desk"])
        hit = [t for t in names if t in outside]
        if not hit:
            continue
        if id(node) not in top:
            for module in hit:   # an import inside a function hides its uses from the names below
                outside[module].append(f"api.py:{node.lineno} imported inside a function")
            continue
        if isinstance(node, ast.Import):
            for module in hit:   # ``import desk.x`` is used as ``desk.x``: not followed, so not allowed
                outside[module].append(f"api.py:{node.lineno} import desk.{module}")
            continue
        mod = names[0]
        for a in node.names:
            target = f"{mod}.{a.name}" if mod else a.name
            if target in outside:
                local[a.asname or a.name] = target
            elif mod in outside:
                local[a.asname or a.name] = mod
    create_app = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_app")

    # every Name use with its chain of enclosing functions (create_app first)
    uses: list[tuple[ast.Name, list[ast.AST], ast.AST]] = []

    def walk(node: ast.AST, chain: list[ast.AST]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Name):
                uses.append((child, chain, node))
            walk(child, [*chain, child] if isinstance(child, _FUNCS) else chain)

    walk(create_app, [create_app])
    defs = {id(f): _own_defs(f) for f in ast.walk(create_app) if isinstance(f, _FUNCS)}

    def own_names(scope: ast.AST) -> set[str]:
        # parameters and names assigned directly in ``scope``: they shadow a function of an outer scope
        args = scope.args
        out = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
        out |= {a.arg for a in (args.vararg, args.kwarg) if a is not None}
        stack = list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                out.add(node.id)
            if not isinstance(node, _FUNCS):
                stack.extend(ast.iter_child_nodes(node))
        return out

    shadows = {id(f): own_names(f) for f in ast.walk(create_app) if isinstance(f, _FUNCS)}

    def resolve(name: str, chain: list[ast.AST]) -> ast.AST | None:
        for scope in reversed(chain):
            found = defs.get(id(scope), {}).get(name)
            if found:
                return found[-1] if len(found) == 1 else None   # redefined in one scope: vouch for none
            if name in shadows.get(id(scope), ()):
                return None
        return None

    callers: dict[int, list[list[ast.AST]]] = defaultdict(list)
    for name, chain, _ in uses:
        if not isinstance(name.ctx, ast.Load):
            continue
        target = resolve(name.id, chain)
        if target is not None:
            callers[id(target)].append(chain)
    funcs = [f for f in ast.walk(create_app) if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
             and f is not create_app]

    def in_screen(chain: list[ast.AST], ok: set[int]) -> bool:
        return any(id(fn) in ok for fn in chain)

    # fixpoint: a route is a screen when no non-screen calls it; a helper when screens alone call it
    ok: set[int] = set()
    while True:
        more = set()
        for f in funcs:
            if id(f) in ok:
                continue
            path, calls = _route(f), callers[id(f)]
            if path == "/api/health" or (path is None and not calls):
                continue
            if all(in_screen(c, ok) for c in calls):
                more.add(id(f))
        if not more:
            break
        ok |= more

    def router(parent: ast.AST) -> bool:
        # app.include_router(<module>.create_router(...)): the router's routes are screens
        return (isinstance(parent, ast.Attribute) and parent.attr == "create_router"
                and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                        and c.func.attr == "include_router" and any(
                            isinstance(a, ast.Call) and a.func is parent for a in c.args)
                        for c in ast.walk(create_app)))

    for name, chain, parent in uses:
        module = local.get(name.id)
        if module in outside and not in_screen(chain, ok) and not router(parent):
            where = "/".join(getattr(f, "name", "lambda") for f in chain[1:]) or "create_app"
            outside[module].append(f"api.py:{name.lineno} {where}")
    # the same outside create_app (module level of desk.api runs in every role)
    for node in tree.body:
        if node is create_app or isinstance(node, ast.ImportFrom | ast.Import):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and local.get(sub.id) in outside:
                outside[local[sub.id]].append(f"api.py:{sub.lineno} module level")
    return outside


def _listed(text: str) -> set[str]:
    return set(re.findall(r"backend/desk/([A-Za-z0-9_]+)\.py", text))


def test_role_only_modules_are_imported_only_where_reviewed():
    by = _importers()
    for role, modules in ROLE_ONLY.items():
        for module, allowed in modules.items():
            assert (DESK / f"{module}.py").is_file(), f"{module}: listed for {role} but missing"
            extra = by[module] - allowed
            assert not extra, (f"{module} is deployed to {role} only (#1227), but {sorted(extra)} import it - "
                               "drop it from the role-only lists (labeler.yml, backend-deploy-targets.sh, ROLE_ONLY) "
                               "or show that the importer runs only in that role too")


def test_screen_only_modules_run_only_in_screens():
    for module, places in _screen_only().items():
        assert not places, (f"{module} is deployed to the api only (#1227), but desk.api uses it outside the "
                            f"screens: {places} - drop it from the role-only lists or keep the use in a route")


def test_role_only_modules_are_not_shared_between_roles():
    seen: dict[str, str] = {}
    for role, modules in ROLE_ONLY.items():
        for module in modules:
            assert module not in seen, f"{module} is listed for {seen[module]} and {role}"
            seen[module] = role


def test_labeler_and_selector_list_the_same_role_only_modules():
    labeler = (ROOT / ".github" / "labeler.yml").read_text(encoding="utf-8")
    selector = (ROOT / "scripts" / "jenkins" / "backend-deploy-targets.sh").read_text(encoding="utf-8")
    every = {m for modules in ROLE_ONLY.values() for m in modules}
    assert _listed(labeler) == every
    assert _listed(selector) == every
    for role, modules in ROLE_ONLY.items():
        block = re.search(rf"^backend-{role}:\n(.*?)(?=^\S|\Z)", labeler, re.DOTALL | re.MULTILINE)
        assert block, role
        own = block.group(1).split("all-globs-to-any-file")[0]
        assert _listed(own) == set(modules), role
        arms = re.findall(rf"^\s*(backend/desk/[A-Za-z0-9_]+\.py)\)\s*required\[{role}\]=1", selector, re.MULTILINE)
        assert _listed("\n".join(arms)) == set(modules), role
    # the shared globs leave out every role-only module, once
    shared = labeler.split("&shared-paths")[1].split("\n\n")[0]
    assert sorted(re.findall(r"'!backend/desk/([A-Za-z0-9_]+)\.py'", shared)) == sorted(every)


_FAKE_API = """
from . import market_watchboard
from desk import regime as rg

def create_app():
    @app.get("/api/a")
    def a():
        def work():
            return market_watchboard.read()
        return work()

    async def lifespan():
        def work():
            return rg.snapshot()
        work()
        a()
    return app
"""


def test_the_import_scan_sees_absolute_and_function_imports():
    # #1227 review: ``from desk import explain`` (reports, morning_brief) was missed once
    by = _importers()
    assert {"reports", "morning_brief"} <= by["explain"]


def test_the_screen_check_follows_definitions_not_names():
    out = _screen_only(_FAKE_API, frozenset({"market_watchboard", "regime"}))
    assert out["regime"], "a lifespan helper named like a screen helper is not a screen"
    assert out["market_watchboard"], "a route the lifespan calls is not a screen"


def test_role_only_modules_start_nothing_at_import():
    # every role imports them: only imports, functions, classes and plain assignments at the top, and no
    # start-up hooks a router would carry into the other roles' apps
    for role, modules in ROLE_ONLY.items():
        for module in modules:
            text = (DESK / f"{module}.py").read_text(encoding="utf-8")
            for node in ast.parse(text).body:
                plain = isinstance(node, ast.Import | ast.ImportFrom | ast.FunctionDef | ast.AsyncFunctionDef
                                   | ast.ClassDef | ast.Assign | ast.AnnAssign)
                doc = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                assert plain or doc, f"{module}.py:{node.lineno} runs at import in every role ({role} only)"
            assert not re.search(r"lifespan\s*=|add_event_handler|on_event\(", text), module
