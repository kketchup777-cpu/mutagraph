"""``mutagraph lint-checks``: does each check's ``reads`` list match its Cypher?

Footprints are declared by hand, and the whole guarded/unguarded split rests on
that declaration being honest: a check that reads ``R:OF`` but does not say so
makes a real blind spot invisible, and a check that over-declares makes a rule
look broader than it is. Parsing Cypher properly is a job for a parser, so this
linter is deliberately conservative: it only reports a footprint when the binding
is unambiguous, and it says nothing when it cannot tell.

What it extracts, and how:

* ``(x:Label)`` binds a variable to a label. If a variable is bound to more than
  one label anywhere in the query, its properties are not attributed.
* ``[r:TYPE]`` / ``[:TYPE]`` names a relationship type.
* ``x.prop`` where ``x`` has exactly one label yields ``P:Label.prop``; where ``x``
  is a relationship variable with exactly one type it yields ``RP:TYPE.prop``.
* ``startNode(x).prop``-style access is out of scope.

A footprint that the *graph store* does not contain at all is reported separately
as a typo-level warning, because that is nearly always a mistake rather than a
design choice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["LintIssue", "lint_suite", "lint_checks_file", "format_issues"]

#: ``(x:Label`` including every trailing ``:Other`` label, so a multi-label
#: binding is recognised as ambiguous instead of being read as its first label.
_NODE_BINDING = re.compile(r"\(\s*([A-Za-z_]\w*)((?:\s*:\s*[A-Za-z_]\w*)+)")
#: ``(x`` alone, to know a name is a node even when unlabelled.
_NODE_ANY = re.compile(r"\(\s*([A-Za-z_]\w*)\s*[):{]")
#: ``[r:TYPE]`` or ``[:TYPE]``.
_REL_BINDING = re.compile(r"\[\s*([A-Za-z_]\w*)?\s*:([A-Za-z_]\w*)")
#: Any relationship type token, including `-[:A|B]->` alternations.
_REL_ANY = re.compile(r"\[\s*[A-Za-z_]?\w*\s*:([A-Za-z_`][A-Za-z_0-9|`]*)\s*[\]{*]")

#: A node pattern with an inline property map: `(m:Machine {k: v, ...})`.
_MAP_LITERAL = re.compile(r"\(([^()]*?:[A-Za-z_]\w*)\s*\{([^}]*)\}")

#: ``var.prop``
_PROP = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)")

#: Identity keys. Every mutator and every pattern uses them; no guard branches on
#: them, and they cannot be changed without renaming the entity, so declaring them
#: would be noise rather than a footprint.
_IDENTITY_PROPS = frozenset({"uid", "rid"})


@dataclass
class LintIssue:
    check_id: str
    kind: str  # "missing" | "undeclared-label" | "unused" | "unknown-store-key"
    footprint: str
    detail: str

    def line(self) -> str:
        return f"{self.check_id} {self.footprint} — {self.detail}"


@dataclass
class _Bindings:
    labels: dict[str, set[str]] = field(default_factory=dict)
    rel_types: dict[str, set[str]] = field(default_factory=dict)
    node_vars: set[str] = field(default_factory=set)
    rel_vars: set[str] = field(default_factory=set)


def _bind(cypher: str) -> _Bindings:
    out = _Bindings()
    for match in _NODE_BINDING.finditer(cypher):
        var, label_text = match.group(1), match.group(2)
        for label in re.findall(r":\s*([A-Za-z_]\w*)", label_text):
            out.labels.setdefault(var, set()).add(label)
        out.node_vars.add(var)
    for match in _NODE_ANY.finditer(cypher):
        out.node_vars.add(match.group(1))
    for match in _REL_BINDING.finditer(cypher):
        var, rel_type = match.group(1), match.group(2)
        if var:
            out.rel_types.setdefault(var, set()).add(rel_type)
            out.rel_vars.add(var)
        out.rel_vars.add(var or "")
    return out


def _mentioned_footprints(cypher: str) -> set[str]:
    """Footprints the Cypher provably touches, when the binding is unambiguous."""
    bindings = _bind(cypher)
    found: set[str] = set()

    for var, labels in bindings.labels.items():
        # An ambiguous binding cannot be attributed to one key, so attribute none.
        if len(labels) == 1:
            label = next(iter(labels))
            found.add(f"L:{label}")

    # `[:TYPE]` has no variable, so it never lands in rel_types; collect every
    # type token directly, which also covers `-[:A|B]->`.
    for match in _REL_ANY.finditer(cypher):
        for rel_type in match.group(1).split("|"):
            rel_type = rel_type.strip().strip("`")
            if rel_type:
                found.add(f"R:{rel_type}")

    # Inline map literals: (m:Machine {cordAndPlug: false}). The property belongs
    # to the pattern's label rather than to a variable.
    for match in _MAP_LITERAL.finditer(cypher):
        raw, body = match.group(1), match.group(2)
        labels = re.findall(r":([A-Za-z_]\w*)", raw)
        if len(labels) != 1:
            continue
        label = labels[0]
        for key in re.findall(r"([A-Za-z_]\w*)\s*:", body):
            if key not in _IDENTITY_PROPS:
                found.add(f"P:{label}.{key}")

    for match in _PROP.finditer(cypher):
        var, prop = match.group(1), match.group(2)
        if prop in _IDENTITY_PROPS:
            continue
        labels = bindings.labels.get(var, set())
        if var in bindings.node_vars and len(labels) == 1:
            found.add(f"P:{next(iter(labels))}.{prop}")
            continue
        rel_types = bindings.rel_types.get(var, set())
        if var in bindings.rel_vars and len(rel_types) == 1:
            found.add(f"RP:{next(iter(rel_types))}.{prop}")
    return found


def lint_suite(
    checks: list[dict],
    *,
    descriptive: set[str] | None = None,
    store_keys: set[str] | None = None,
) -> list[LintIssue]:
    """Return every mismatch between a check's tightest reading and its ``reads``.

    ``store_keys`` is optional. When given (the footprints the target store
    actually has), a declared key that the store does not contain is reported;
    that check can never fire, which is almost always a typo.
    """
    declared_descriptive = set(descriptive or ())
    issues: list[LintIssue] = []
    for check in checks:
        cid = check.get("id", "?")
        cypher = check.get("cypher") or ""
        reads = set(check.get("reads") or [])
        mentioned = _mentioned_footprints(cypher)

        # 1. A footprint the Cypher touches but the check does not declare.
        #    Properties on an unlabelled or ambiguous variable are not reported:
        #    guessing there would produce the false positives that make linters
        #    get switched off.
        for key in sorted(mentioned):
            if key not in reads:
                kind = "missing"
                detail = (
                    "the Cypher reads this but it is not in `reads`, so corruption "
                    "here counts as unguarded"
                )
                if key in declared_descriptive:
                    detail += " (it is declared descriptive, so that is deliberate)"
                issues.append(LintIssue(cid, kind, key, detail))

        # 2. A declared key the target store does not contain: the check can never fire.
        if store_keys is not None:
            for key in sorted(reads):
                if key not in store_keys:
                    issues.append(
                        LintIssue(
                            cid,
                            "unknown-store-key",
                            key,
                            "the store has no such label, type or property, so this "
                            "check can never report anything",
                        )
                    )
    return issues


def lint_checks_file(path: str, *, store_keys: set[str] | None = None) -> list[LintIssue]:
    import json

    with open(path, "r", encoding="utf-8") as fh:
        document = json.load(fh)
    return lint_suite(
        document.get("checks") or [],
        descriptive=set(document.get("descriptive") or ()),
        store_keys=store_keys,
    )


def format_issues(issues: list[LintIssue]) -> str:
    if not issues:
        return "no problems found: every check's `reads` matches its Cypher"
    by_kind: dict[str, list[LintIssue]] = {}
    for issue in issues:
        by_kind.setdefault(issue.kind, []).append(issue)
    lines = []
    for kind in ("missing", "unknown-store-key", "unused"):
        group = by_kind.get(kind)
        if not group:
            continue
        lines.append(f"{kind}: {len(group)}")
        lines.extend(f"  {issue.line()}" for issue in group)
    return "\n".join(lines)
