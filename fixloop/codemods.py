"""Known breaking changes and the mechanical edit that adapts code to them.

This is the seed of the knowledge base: the code changes a reviewer would
otherwise write by hand after a security upgrade breaks the build. Each rule
is applied only when the upgrade actually crosses the version that broke the
API, or the failure output carries the rule's exact error signature.

Import moves keep the old local name (`from markupsafe import Markup`, or
`from jinja2 import pass_context as contextfunction`), so the rest of the
file keeps working unchanged and the diff stays one line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import versions
from .guards import editable
from .manifests import SKIP_DIRS, norm_py
from .models import Ecosystem


@dataclass
class ImportMove:
    module: str
    name: str
    new_module: str
    new_name: str


@dataclass
class Rewrite:
    pattern: str
    repl: str
    flags: int = 0


@dataclass
class Codemod:
    id: str
    package: str                 # distribution name, or "python" for interpreter changes
    breaks_at: str | None        # first version where the old API is gone
    signature: str               # regex over failure output that this rule explains
    why: str
    reference: str
    moves: list[ImportMove] = field(default_factory=list)
    rewrites: list[Rewrite] = field(default_factory=list)


def _m(module, names: dict[str, tuple[str, str]]) -> list[ImportMove]:
    return [ImportMove(module, n, nm, nn) for n, (nm, nn) in names.items()]


CODEMODS: list[Codemod] = [
    Codemod("werkzeug3-urls", "werkzeug", "3.0.0",
            r"cannot import name '(url_quote|url_quote_plus|url_unquote|url_unquote_plus|url_encode|url_parse|url_join)' from 'werkzeug\.urls'",
            "Werkzeug 3.0 removed its URL helpers in favour of urllib.parse.",
            "https://werkzeug.palletsprojects.com/en/stable/changes/#version-3-0-0",
            moves=_m("werkzeug.urls", {
                "url_quote": ("urllib.parse", "quote"), "url_quote_plus": ("urllib.parse", "quote_plus"),
                "url_unquote": ("urllib.parse", "unquote"), "url_unquote_plus": ("urllib.parse", "unquote_plus"),
                "url_encode": ("urllib.parse", "urlencode"), "url_parse": ("urllib.parse", "urlsplit"),
                "url_join": ("urllib.parse", "urljoin")})),
    Codemod("werkzeug1-toplevel", "werkzeug", "1.0.0",
            r"cannot import name '(secure_filename|generate_password_hash|check_password_hash|cached_property|import_string|redirect|escape)' from 'werkzeug'",
            "Werkzeug 1.0 removed the top-level re-exports; import from the defining module.",
            "https://werkzeug.palletsprojects.com/en/stable/changes/#version-1-0-0",
            moves=_m("werkzeug", {
                "secure_filename": ("werkzeug.utils", "secure_filename"),
                "generate_password_hash": ("werkzeug.security", "generate_password_hash"),
                "check_password_hash": ("werkzeug.security", "check_password_hash"),
                "cached_property": ("werkzeug.utils", "cached_property"),
                "import_string": ("werkzeug.utils", "import_string"),
                "redirect": ("werkzeug.utils", "redirect")})),
    Codemod("werkzeug1-contrib", "werkzeug", "1.0.0",
            r"No module named 'werkzeug\.contrib",
            "Werkzeug 1.0 removed werkzeug.contrib; ProxyFix moved to werkzeug.middleware.proxy_fix.",
            "https://werkzeug.palletsprojects.com/en/stable/changes/#version-1-0-0",
            moves=_m("werkzeug.contrib.fixers", {"ProxyFix": ("werkzeug.middleware.proxy_fix", "ProxyFix")})),
    Codemod("flask3-markup", "flask", "3.0.0",
            r"cannot import name '(Markup|escape)' from 'flask'",
            "Flask 3.0 stopped re-exporting Markup and escape; they live in markupsafe.",
            "https://flask.palletsprojects.com/en/stable/changes/#version-3-0-0",
            moves=_m("flask", {"Markup": ("markupsafe", "Markup"), "escape": ("markupsafe", "escape")})),
    Codemod("jinja31-removed", "jinja2", "3.1.0",
            r"cannot import name '(Markup|escape|contextfunction|contextfilter|evalcontextfunction|evalcontextfilter|environmentfunction|environmentfilter)' from 'jinja2'",
            "Jinja 3.1 removed Markup/escape (use markupsafe) and the context decorators (use pass_*).",
            "https://jinja.palletsprojects.com/en/stable/changes/#version-3-1-0",
            moves=_m("jinja2", {
                "Markup": ("markupsafe", "Markup"), "escape": ("markupsafe", "escape"),
                "contextfunction": ("jinja2", "pass_context"), "contextfilter": ("jinja2", "pass_context"),
                "evalcontextfunction": ("jinja2", "pass_eval_context"),
                "evalcontextfilter": ("jinja2", "pass_eval_context"),
                "environmentfunction": ("jinja2", "pass_environment"),
                "environmentfilter": ("jinja2", "pass_environment")})),
    Codemod("markupsafe21-soft-unicode", "markupsafe", "2.1.0",
            r"cannot import name 'soft_unicode' from 'markupsafe'",
            "MarkupSafe 2.1 removed soft_unicode; soft_str is the same function.",
            "https://markupsafe.palletsprojects.com/en/stable/changes/#version-2-1-0",
            moves=_m("markupsafe", {"soft_unicode": ("markupsafe", "soft_str")})),
    Codemod("itsdangerous21-json", "itsdangerous", "2.1.0",
            r"cannot import name 'json' from 'itsdangerous'",
            "itsdangerous 2.1 removed its json shim; use the standard library.",
            "https://itsdangerous.palletsprojects.com/en/stable/changes/#version-2-1-0",
            rewrites=[Rewrite(r"^(\s*)from itsdangerous import json\s*$", r"\1import json", re.M)]),
    Codemod("pyyaml6-load", "pyyaml", "6.0",
            r"load(_all)?\(\) missing 1 required positional argument: 'Loader'",
            "PyYAML 6 requires an explicit Loader. safe_load is the secure equivalent for data files "
            "(it refuses arbitrary Python objects, which is also the CVE-2017-18342 / CVE-2020-14343 fix).",
            "https://github.com/yaml/pyyaml/blob/main/CHANGES",
            rewrites=[Rewrite(r"\byaml\.load\(\s*([^(),]+?)\s*\)", r"yaml.safe_load(\1)"),
                      Rewrite(r"\byaml\.load_all\(\s*([^(),]+?)\s*\)", r"yaml.safe_load_all(\1)")]),
    Codemod("urllib3-2-allowed-methods", "urllib3", "2.0.0",
            r"unexpected keyword argument 'method_whitelist'|has no attribute 'DEFAULT_METHOD_WHITELIST'",
            "urllib3 2.0 removed Retry(method_whitelist=...) in favour of allowed_methods.",
            "https://urllib3.readthedocs.io/en/stable/v2-migration-guide.html",
            rewrites=[Rewrite(r"\bmethod_whitelist\s*=", "allowed_methods="),
                      Rewrite(r"\bDEFAULT_METHOD_WHITELIST\b", "DEFAULT_ALLOWED_METHODS")]),
    Codemod("pyjwt2-encode-str", "pyjwt", "2.0.0",
            r"'str' object has no attribute 'decode'",
            "PyJWT 2.0 jwt.encode returns str, so the old .decode('utf-8') fails.",
            "https://pyjwt.readthedocs.io/en/stable/changelog.html#v2-0-0",
            rewrites=[Rewrite(r"(jwt\.encode\((?:[^()]|\([^()]*\))*\))\.decode\(\s*['\"]utf-?8['\"]\s*\)", r"\1")]),
    Codemod("numpy124-aliases", "numpy", "1.24.0",
            r"module 'numpy' has no attribute '(float|int|bool|object|str|complex|long|unicode)'",
            "NumPy 1.24 removed the deprecated aliases of builtin types.",
            "https://numpy.org/doc/stable/release/1.24.0-notes.html",
            rewrites=[Rewrite(rf"\b(?:np|numpy)\.{a}(?![\w])", b) for a, b in
                      [("float", "float"), ("int", "int"), ("bool", "bool"), ("object", "object"),
                       ("str", "str"), ("complex", "complex")]]),
    Codemod("numpy2-aliases", "numpy", "2.0.0",
            r"module 'numpy' has no attribute '(float_|complex_|NaN|NAN|Inf|Infinity|infty|PINF|NINF|unicode_|string_|product|cumproduct|alltrue|sometrue)'",
            "NumPy 2.0 removed aliases from the main namespace.",
            "https://numpy.org/devdocs/numpy_2_0_migration_guide.html",
            rewrites=[Rewrite(rf"\b(np|numpy)\.{a}(?![\w])", rf"\1.{b}") for a, b in
                      [("float_", "float64"), ("complex_", "complex128"), ("NaN", "nan"), ("NAN", "nan"),
                       ("Inf", "inf"), ("Infinity", "inf"), ("infty", "inf"), ("PINF", "inf"),
                       ("unicode_", "str_"), ("string_", "bytes_"), ("product", "prod"),
                       ("cumproduct", "cumprod"), ("alltrue", "all"), ("sometrue", "any")]]
            + [Rewrite(r"\b(np|numpy)\.NINF(?![\w])", r"-\1.inf")]),
    Codemod("django4-removed", "django", "4.0",
            r"cannot import name '(url|ugettext|ugettext_lazy|ungettext|force_text|smart_text)' from 'django",
            "Django 4.0 removed the Python-2 era aliases.",
            "https://docs.djangoproject.com/en/stable/releases/4.0/#features-removed-in-4-0",
            moves=_m("django.conf.urls", {"url": ("django.urls", "re_path")})
            + _m("django.utils.translation", {"ugettext": ("django.utils.translation", "gettext"),
                                              "ugettext_lazy": ("django.utils.translation", "gettext_lazy"),
                                              "ungettext": ("django.utils.translation", "ngettext")})
            + _m("django.utils.encoding", {"force_text": ("django.utils.encoding", "force_str"),
                                           "smart_text": ("django.utils.encoding", "smart_str")})),
    Codemod("py310-collections-abc", "python", None,
            r"cannot import name '(Mapping|MutableMapping|Sequence|MutableSequence|Iterable|Callable|Set|MutableSet|Hashable|Iterator|Generator|Container|Sized)' from 'collections'",
            "Python 3.10 removed the ABC aliases from collections; they live in collections.abc.",
            "https://docs.python.org/3/whatsnew/3.10.html#removed",
            moves=_m("collections", {n: ("collections.abc", n) for n in
                     ["Mapping", "MutableMapping", "Sequence", "MutableSequence", "Iterable", "Callable",
                      "Set", "MutableSet", "Hashable", "Iterator", "Generator", "Container", "Sized"]})),
]

_FROM = re.compile(r"^(?P<ind>[ \t]*)from[ \t]+(?P<mod>[\w.]+)[ \t]+import[ \t]+"
                   r"(?:\((?P<paren>[^)]*)\)|(?P<plain>[^\n#;]+?(?:\\\n[^\n#;]+?)*))[ \t]*(?P<cmt>#[^\n]*)?$", re.M)


def _apply_moves(text: str, moves: list[ImportMove]) -> str:
    by_mod: dict[str, dict[str, ImportMove]] = {}
    for mv in moves:
        by_mod.setdefault(mv.module, {})[mv.name] = mv

    def fix(m: re.Match) -> str:
        table = by_mod.get(m["mod"])
        if not table:
            return m[0]
        raw = (m["paren"] or m["plain"] or "").replace("\\\n", " ")
        items = [x.strip() for x in raw.replace("\n", " ").split(",") if x.strip()]
        keep, moved = [], []
        for it in items:
            name, _, alias = it.partition(" as ")
            name, alias = name.strip(), alias.strip()
            mv = table.get(name)
            if mv is None:
                keep.append(it)
                continue
            local = alias or name
            moved.append((mv.new_module, mv.new_name if mv.new_name == local else f"{mv.new_name} as {local}"))
        if not moved:
            return m[0]
        ind = m["ind"]
        lines = []
        if keep:
            lines.append(f"{ind}from {m['mod']} import {', '.join(keep)}")
        grouped: dict[str, list[str]] = {}
        for mod, it in moved:
            grouped.setdefault(mod, []).append(it)
        for mod, its in grouped.items():
            lines.append(f"{ind}from {mod} import {', '.join(its)}")
        if m["cmt"]:
            lines[0] += "  " + m["cmt"].rstrip("\r")
        cr = "\r" if m[0].endswith("\r") else ""   # keep CRLF files CRLF
        return (cr + "\n").join(lines) + cr

    return _FROM.sub(fix, text)


def apply_codemod(text: str, cm: Codemod) -> str:
    out = _apply_moves(text, cm.moves) if cm.moves else text
    for rw in cm.rewrites:
        out = re.sub(rw.pattern, rw.repl, out, flags=rw.flags)
    return out


def relevant(upgrades: dict[str, tuple[str, str]], failure_text: str) -> list[tuple[Codemod, str]]:
    """Codemods that explain this failure. `upgrades` maps normalised package
    name -> (old, new). Returns (codemod, reason)."""
    out = []
    for cm in CODEMODS:
        sig = re.search(cm.signature, failure_text or "")
        crossed = False
        up = upgrades.get(norm_py(cm.package))
        if up and cm.breaks_at:
            old, new = up
            crossed = (versions.compare(old, cm.breaks_at, Ecosystem.PYPI) < 0
                       <= versions.compare(new, cm.breaks_at, Ecosystem.PYPI))
        if sig and (crossed or cm.package == "python" or up is None):
            out.append((cm, f"failure matches '{sig.group(0)[:80]}'"
                        + (f" and {cm.package} crossed {cm.breaks_at}" if crossed else "")))
        elif crossed and not failure_text:
            out.append((cm, f"{cm.package} {up[0]} -> {up[1]} crosses {cm.breaks_at}"))
    return out


def apply_to_repo(root: Path, mods: list[Codemod]) -> dict[str, list[str]]:
    """Apply codemods to every editable Python source file. Returns
    {codemod_id: [files changed]}."""
    changed: dict[str, list[str]] = {}
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if set(p.relative_to(root).parts[:-1]) & SKIP_DIRS or not editable(rel):
            continue
        raw = p.read_bytes().decode("utf-8", errors="replace")
        text = raw
        for cm in mods:
            new = apply_codemod(text, cm)
            if new != text:
                changed.setdefault(cm.id, []).append(rel)
                text = new
        if text != raw:
            p.write_text(text, encoding="utf-8", newline="")
    return changed
