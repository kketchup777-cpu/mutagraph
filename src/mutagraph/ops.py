"""The eight mutation operators (docs/spec.md §5.3).

Each operator is a *(compute touches, then mutate)* pair. Touches are always
derived from the store as it stands **before** the mutation, so deleting a node
can still report the relationship types it used to carry.

The footprint vocabulary is fixed:

===================================  ==========================================
``L:Label``                          a node label
``R:TYPE``                           a relationship type
``P:Label.prop``                     a node property on the primary label
``RP:TYPE.prop``                     a relationship property
===================================  ==========================================

Every function returns a *sorted* list of footprint keys, exactly the keys the
ledger indexes and the coverage query joins on.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

__all__ = [
    "OPERATORS",
    "OPS",
    "SpecError",
    "apply_mutation",
    "describe_target",
    "footprint_of",
    "graph_index",
    "primary_label",
    "validate_spec",
]

_REL_TYPE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VTYPES = {"date", "bool", "plain"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: ``op`` name -> required fields, for validation and for the docs table.
OPS: dict[str, tuple[str, ...]] = {
    "DEL_REL": ("rid",),
    "REDIRECT_REL": ("rid", "side", "to_uid"),
    "SET_PROP": ("uid", "key", "vtype", "value"),
    "SET_REL_PROP": ("rid", "key", "vtype", "value"),
    "ADD_REL": ("type", "from_uid", "to_uid", "rid"),
    "DEL_NODE": ("uid",),
    "EQ_ADD_NODE": ("uid", "label", "text"),
    "EQ_SET_COSMETIC": ("uid", "key", "value"),
}

#: Operators whose id must start with ``EQ_`` because the change is semantically
#: invisible to a correct suite. Used by :mod:`mutagraph.classify`.
EQUIVALENT_OPS = frozenset({"EQ_ADD_NODE", "EQ_SET_COSMETIC"})


class SpecError(ValueError):
    """A mutant spec is malformed or cannot be applied to this store."""


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def _need(spec: dict, field: str, types: tuple[type, ...], what: str) -> Any:
    if field not in spec:
        raise SpecError(f"missing field {field!r} ({what})")
    value = spec[field]
    if not isinstance(value, types) or isinstance(value, bool) and bool not in types:
        raise SpecError(f"field {field!r} must be {what}, got {type(value).__name__}")
    return value


def validate_spec(spec: dict) -> dict:
    """Validate one mutant spec and return it normalised (dates left as text).

    Raises :class:`SpecError` with a message naming the field. Nothing here
    touches a database, so the CLI can validate a whole spec file first.
    """
    if not isinstance(spec, dict):
        raise SpecError(f"spec must be an object, got {type(spec).__name__}")
    op = _need(spec, "op", (str,), "a string")
    if op not in OPS:
        raise SpecError(f"unknown op {op!r}; expected one of {sorted(OPS)}")
    mid = _need(spec, "id", (str,), "a string")
    if not mid:
        raise SpecError("id must be non-empty")
    for field in OPS[op]:
        _need(spec, field, (str,) if field not in ("value",) else (str, bool, int, float), field)

    if op == "REDIRECT_REL":
        if spec["side"] not in ("start", "end"):
            raise SpecError("REDIRECT_REL.side must be 'start' or 'end'")
        to_uid = spec["to_uid"]
        if not isinstance(to_uid, str) or not to_uid:
            raise SpecError("REDIRECT_REL.to_uid must be a non-empty string")
    if op in ("SET_PROP", "SET_REL_PROP"):
        vtype = spec["vtype"]
        if vtype not in _VTYPES:
            raise SpecError(f"{op}.vtype must be one of {sorted(_VTYPES)}, got {vtype!r}")
        _coerce(spec["value"], vtype)
        _need(spec, "key", (str,), "a string")
    if op == "ADD_REL":
        if not _REL_TYPE_RE.match(spec["type"]):
            raise SpecError(f"ADD_REL.type is not a valid relationship type: {spec['type']!r}")
        props = spec.get("props", {})
        if not isinstance(props, dict):
            raise SpecError("ADD_REL.props must be an object")
        ptypes = spec.get("prop_types", {})
        if not isinstance(ptypes, dict):
            raise SpecError("ADD_REL.prop_types must be an object")
        for key, kind in ptypes.items():
            if kind not in ("date", "plain"):
                raise SpecError(f"ADD_REL.prop_types[{key!r}] must be 'date' or 'plain'")
            if key not in props:
                raise SpecError(f"ADD_REL.prop_types has {key!r} but props does not")
        for key, value in props.items():
            kind = ptypes.get(key, "plain")
            _coerce(value, "date" if kind == "date" else "plain")
    if op == "EQ_ADD_NODE":
        if not _REL_TYPE_RE.match(spec["label"]):
            raise SpecError(f"EQ_ADD_NODE.label is not a valid label: {spec['label']!r}")
    return spec


def _coerce(value: Any, vtype: str) -> Any:
    """Turn a JSON value into what relate will store, per ``vtype``."""
    if vtype == "date":
        if isinstance(value, _dt.date):
            return value
        if not isinstance(value, str) or not _DATE_RE.match(value):
            raise SpecError(f"vtype 'date' needs an ISO yyyy-mm-dd string, got {value!r}")
        try:
            return _dt.date.fromisoformat(value)
        except ValueError as exc:  # pragma: no cover - regex already narrows this
            raise SpecError(f"invalid date {value!r}: {exc}") from exc
    if vtype == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise SpecError(f"vtype 'bool' needs true/false, got {value!r}")
    if isinstance(value, (dict, list)):
        raise SpecError(f"vtype 'plain' needs a scalar, got {type(value).__name__}")
    return value


# ---------------------------------------------------------------------------
# store introspection
# ---------------------------------------------------------------------------


def primary_label(labels: list[str]) -> str:
    """The first label is the primary label (§5.1)."""
    return labels[0] if labels else ""


def _node(conn, uid: str) -> dict:
    row = conn.execute(
        "MATCH (n {uid: $uid}) RETURN labels(n) AS labels, properties(n) AS props",
        {"uid": uid},
    ).fetchone()
    if row is None:
        raise SpecError(f"no node with uid {uid!r}")
    return {"uid": uid, "labels": list(row["labels"] or []), "props": dict(row["props"] or {})}


def _rel(conn, rid: str) -> dict:
    row = conn.execute(
        "MATCH (a)-[r {rid: $rid}]->(b) "
        "RETURN type(r) AS type, properties(r) AS props, a.uid AS start, b.uid AS end",
        {"rid": rid},
    ).fetchone()
    if row is None:
        raise SpecError(f"no relationship with rid {rid!r}")
    return {
        "rid": rid,
        "type": row["type"],
        "props": dict(row["props"] or {}),
        "start": row["start"],
        "end": row["end"],
    }


def graph_index(conn) -> dict:
    """A read-only snapshot of the graph, used by the generator.

    Shapes::

        {"nodes": [{"uid", "labels", "props"}, ...],
         "rels":  [{"rid", "type", "props", "start", "end"}, ...],
         "by_uid": {uid: node}, "by_rid": {rid: rel}}
    """
    nodes = [
        {"uid": r["uid"], "labels": list(r["labels"] or []), "props": dict(r["props"] or {})}
        for r in conn.execute(
            "MATCH (n) RETURN n.uid AS uid, labels(n) AS labels, properties(n) AS props"
        ).fetchall()
    ]
    nodes.sort(key=lambda n: str(n["uid"]))
    rels = [
        {
            "rid": r["rid"],
            "type": r["type"],
            "props": dict(r["props"] or {}),
            "start": r["start"],
            "end": r["end"],
        }
        for r in conn.execute(
            "MATCH (a)-[r]->(b) RETURN r.rid AS rid, type(r) AS type, "
            "properties(r) AS props, a.uid AS start, b.uid AS end"
        ).fetchall()
    ]
    rels.sort(key=lambda r: str(r["rid"]))
    return {
        "nodes": nodes,
        "rels": rels,
        "by_uid": {n["uid"]: n for n in nodes},
        "by_rid": {r["rid"]: r for r in rels},
    }


def footprint_of(index: dict, spec: dict) -> list[str]:
    """Touches for ``spec`` computed from an index (no database round-trip).

    Used by the generator to avoid emitting a mutant it already knows is a
    no-op, and by tests. ``apply_mutation`` computes the same thing against the
    live connection.
    """
    op = spec["op"]
    if op == "DEL_REL":
        return [f"R:{index['by_rid'][spec['rid']]['type']}"]
    if op == "REDIRECT_REL":
        return [f"R:{index['by_rid'][spec['rid']]['type']}"]
    if op == "SET_PROP":
        node = index["by_uid"][spec["uid"]]
        return [f"P:{primary_label(node['labels'])}.{spec['key']}"]
    if op == "SET_REL_PROP":
        return [f"RP:{index['by_rid'][spec['rid']]['type']}.{spec['key']}"]
    if op == "ADD_REL":
        return [f"R:{spec['type']}"]
    if op == "DEL_NODE":
        node = index["by_uid"][spec["uid"]]
        keys = {f"L:{label}" for label in node["labels"]}
        for rel in index["rels"]:
            if spec["uid"] in (rel["start"], rel["end"]):
                keys.add(f"R:{rel['type']}")
        return sorted(keys)
    if op == "EQ_ADD_NODE":
        return [f"L:{spec['label']}"]
    if op == "EQ_SET_COSMETIC":
        node = index["by_uid"][spec["uid"]]
        return [f"P:{primary_label(node['labels'])}.{spec['key']}"]
    raise SpecError(f"unknown op {op!r}")


def describe_target(index: dict, spec: dict) -> str:
    """A human path for the element a spec corrupts, resolved from the index.

    Computed from the clean graph so it still reads correctly for deletions,
    and so ``mutagraph explain`` can name the element without the store.
    """
    op = spec["op"]
    if op in ("DEL_REL", "REDIRECT_REL", "SET_REL_PROP"):
        rel = index["by_rid"].get(spec["rid"])
        if not rel:
            return f"relationship {spec['rid']} (not in clean graph)"
        start, end = rel["start"], rel["end"]
        props = {k: v for k, v in rel["props"].items() if k != "rid"}
        detail = ""
        if op == "SET_REL_PROP":
            detail = f" .{spec['key']} {props.get(spec['key'])!r} -> {spec['value']!r}"
        elif op == "REDIRECT_REL":
            moved = start if spec["side"] == "start" else end
            detail = f" {spec['side']} {moved} -> {spec['to_uid']}"
            if spec["side"] == "start":
                start = spec["to_uid"]
            else:
                end = spec["to_uid"]
        return f"({start})-[:{rel['type']} {{rid: {rel['rid']}}}]->({end}){detail}"
    if op in ("SET_PROP", "EQ_SET_COSMETIC"):
        node = index["by_uid"].get(spec["uid"])
        if not node:
            return f"node {spec['uid']} (not in clean graph)"
        label = primary_label(node["labels"])
        if op == "SET_PROP":
            return (
                f"(:{label} {{uid: {spec['uid']}}}) .{spec['key']} "
                f"{node['props'].get(spec['key'])!r} -> {spec['value']!r}"
            )
        return f"(:{label} {{uid: {spec['uid']}}}) .{spec['key']} = {spec['value']!r} (cosmetic)"
    if op == "DEL_NODE":
        node = index["by_uid"].get(spec["uid"])
        if not node:
            return f"node {spec['uid']} (not in clean graph)"
        labels = ":".join(node["labels"])
        incident = [
            f"{r['type']}({'->' if r['start'] == spec['uid'] else '<-'}"
            f"{r['end'] if r['start'] == spec['uid'] else r['start']})"
            for r in index["rels"]
            if spec["uid"] in (r["start"], r["end"])
        ]
        tail = f" detaching {len(incident)} edge(s): {', '.join(incident[:6])}"
        if len(incident) > 6:
            tail += f", +{len(incident) - 6} more"
        return f"(:{labels} {{uid: {spec['uid']}}}){tail}"
    if op == "ADD_REL":
        return (
            f"({spec['from_uid']})-[:{spec['type']} {{rid: {spec['rid']}}}]->"
            f"({spec['to_uid']}) (new edge)"
        )
    if op == "EQ_ADD_NODE":
        return f"(:{spec['label']} {{uid: {spec['uid']}}}) (new, unread label)"
    return spec.get("op", "?")


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------


def _op_del_rel(conn, spec) -> list[str]:
    rel = _rel(conn, spec["rid"])
    conn.execute("MATCH ()-[r {rid: $rid}]->() DELETE r", {"rid": rel["rid"]})
    return [f"R:{rel['type']}"]


def _op_redirect_rel(conn, spec) -> list[str]:
    rel = _rel(conn, spec["rid"])
    target = _node(conn, spec["to_uid"])
    # "Same primary label": the endpoint being moved keeps its label, so the
    # relationship still connects the same kind of thing. Redirecting an
    # ISOLATES edge from one IsolationDevice to another is realistic; pointing
    # it at a Machine would just be a schema violation.
    old_uid = rel["start"] if spec["side"] == "start" else rel["end"]
    old_label = primary_label(_node(conn, old_uid)["labels"])
    new_label = primary_label(target["labels"])
    if old_label != new_label:
        raise SpecError(
            f"REDIRECT_REL {spec['rid']} {spec['side']}: {spec['to_uid']} has primary label "
            f"{new_label!r} but the endpoint it replaces ({old_uid}) is {old_label!r}"
        )
    new_endpoints = {
        "start": (target["uid"], rel["end"]),
        "end": (rel["start"], target["uid"]),
    }[spec["side"]]
    rel_type = rel["type"]
    if not _REL_TYPE_RE.match(rel_type):  # pragma: no cover - store-sourced
        raise SpecError(f"relationship type {rel_type!r} is not a plain identifier")
    props = dict(rel["props"])
    conn.execute("MATCH ()-[r {rid: $rid}]->() DELETE r", {"rid": rel["rid"]})
    conn.execute(
        f"MATCH (a {{uid: $start}}), (b {{uid: $end}}) "
        f"CREATE (a)-[r:`{rel_type}`]->(b) SET r = $props",
        {"start": new_endpoints[0], "end": new_endpoints[1], "props": props},
    )
    return [f"R:{rel_type}"]


def _op_set_prop(conn, spec) -> list[str]:
    node = _node(conn, spec["uid"])
    key = spec["key"]
    value = _coerce(spec["value"], spec["vtype"])
    conn.execute(
        "MATCH (n {uid: $uid}) SET n[$key] = $value",
        {"uid": node["uid"], "key": key, "value": value},
    )
    return [f"P:{primary_label(node['labels'])}.{key}"]


def _op_set_rel_prop(conn, spec) -> list[str]:
    rel = _rel(conn, spec["rid"])
    key = spec["key"]
    value = _coerce(spec["value"], spec["vtype"])
    conn.execute(
        "MATCH ()-[r {rid: $rid}]->() SET r[$key] = $value",
        {"rid": rel["rid"], "key": key, "value": value},
    )
    return [f"RP:{rel['type']}.{key}"]


def _op_add_rel(conn, spec) -> list[str]:
    start = _node(conn, spec["from_uid"])
    end = _node(conn, spec["to_uid"])
    rel_type = spec["type"]
    if not _REL_TYPE_RE.match(rel_type):
        raise SpecError(f"ADD_REL.type is not a valid relationship type: {rel_type!r}")
    props = dict(spec.get("props") or {})
    ptypes = dict(spec.get("prop_types") or {})
    encoded = {
        key: _coerce(value, "date" if ptypes.get(key) == "date" else "plain")
        for key, value in props.items()
    }
    # A rid is a property in this store layout, so it arrives with props.
    encoded["rid"] = spec["rid"]
    conn.execute(
        f"MATCH (a {{uid: $start}}), (b {{uid: $end}}) "
        f"CREATE (a)-[r:`{rel_type}`]->(b) SET r = $props",
        {"start": start["uid"], "end": end["uid"], "props": encoded},
    )
    return [f"R:{rel_type}"]


def _op_del_node(conn, spec) -> list[str]:
    node = _node(conn, spec["uid"])
    incident = [
        row["type"]
        for row in conn.execute(
            "MATCH (n {uid: $uid})-[r]-() RETURN DISTINCT type(r) AS type",
            {"uid": node["uid"]},
        ).fetchall()
    ]
    touches = sorted({f"L:{label}" for label in node["labels"]} | {f"R:{t}" for t in incident})
    conn.execute("MATCH (n {uid: $uid}) DETACH DELETE n", {"uid": node["uid"]})
    return touches


def _op_eq_add_node(conn, spec) -> list[str]:
    label = spec["label"]
    if not _REL_TYPE_RE.match(label):
        raise SpecError(f"EQ_ADD_NODE.label is not a valid label: {label!r}")
    conn.execute(
        f"CREATE (n:`{label}` {{uid: $uid, text: $text}})",
        {"uid": spec["uid"], "text": spec["text"]},
    )
    return [f"L:{label}"]


def _op_eq_set_cosmetic(conn, spec) -> list[str]:
    node = _node(conn, spec["uid"])
    conn.execute(
        "MATCH (n {uid: $uid}) SET n[$key] = $value",
        {"uid": node["uid"], "key": spec["key"], "value": spec["value"]},
    )
    return [f"P:{primary_label(node['labels'])}.{spec['key']}"]


OPERATORS = {
    "DEL_REL": _op_del_rel,
    "REDIRECT_REL": _op_redirect_rel,
    "SET_PROP": _op_set_prop,
    "SET_REL_PROP": _op_set_rel_prop,
    "ADD_REL": _op_add_rel,
    "DEL_NODE": _op_del_node,
    "EQ_ADD_NODE": _op_eq_add_node,
    "EQ_SET_COSMETIC": _op_eq_set_cosmetic,
}


def apply_mutation(conn, spec: dict) -> list[str]:
    """Apply ``spec`` inside the caller's transaction; return sorted touches.

    The caller owns the transaction. Mutagraph always wraps this in
    ``autocommit = False`` … ``rollback()``, so a mutant never survives.
    """
    validate_spec(spec)
    return sorted(OPERATORS[spec["op"]](conn, spec))
