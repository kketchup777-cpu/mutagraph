"""Legitimate-change controls: would the guard rules fire on valid new data?

The equivalent controls in :mod:`mutagraph.generate` add an orphan scratch node and
rewrite a cosmetic property. Those are good at catching a rule that fails on noise,
but they say nothing about the failure mode that actually bites adopters: a mined
rule that encodes the *snapshot* ("Clause always has exactly 5 members", "Machine
INSPECTED_BY degree is 2..3") and therefore fires the first time a real employee is
trained, a real inspection is filed, or a new machine is wired in correctly.

This module applies a handful of *valid* growth edits and counts how many aug-
mented checks change their result. A check that fires here is not necessarily wrong
— an inventory floor is meant to notice a whole category disappearing — but it is a
rule a human must review before turning it on, so the number belongs in the report
rather than in a footnote.

Edits are deliberately small, plausible and domain-shaped. They are written per
domain, because "a valid new record" means something specific in each: a plant's
trained employee is not an archive's granted permission.

Two honesty rules for this module:

* An edit must be *valid*. If a growth edit made the clean suite fire, that would mean
  the edit itself is bad data, and the whole measurement would be meaningless — so
  each edit asserts the original suite stays silent on it.
* The result reports *which* checks fired, not only how many, so a reader can see that
  the offenders are the count and degree families rather than taking a number on trust.
"""

from __future__ import annotations

import os
import shutil
import tempfile

__all__ = ["GrowthResult", "growth_edits", "run_growth_control"]

#: The families whose rules encode "what the graph looked like today" and so can fire
#: on valid growth. Measured, not assumed: `path` is included because a mined two-hop
#: witness ("every belief that cites a source derived from a consulted doc") is just as
#: snapshot-bound as a degree -- the agent-memory run proved it by firing on a new
#: belief with a perfectly good citation -- and `role-value` pins which roles an
#: employee may hold on a given procedure, which real staffing changes. A family that
#: fires and is *not* on this list means the attribution is wrong, so the test asserts
#: membership.
SNAPSHOT_FAMILIES = (
    "degree",
    "edge-floor",
    "label-floor",
    "profile",
    "path",
    "role-value",
)


class GrowthResult(dict):
    """A plain dict with attribute access, so callers can read it either way."""

    def __getattr__(self, name):  # pragma: no cover - tiny convenience
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _plant_edits(conn) -> list[tuple[str, str]]:
    """Valid growth edits for the lockout/tagout plant.

    Each returns ``(description, cypher)``. They run inside one transaction on a
    clone, in order, and are rolled back together: the point is the *accumulated*
    state a plant would legitimately reach, not five separate single edits.
    """
    return [
        (
            "new employee, trained on the new-hire procedure",
            """
            MATCH (p:Procedure)
            WITH p ORDER BY p.uid LIMIT 1
            CREATE (e:Employee {uid: 'GROWTH-E1', name: 'growth hire',
                                role: 'technician', email: 'growth.hire@example.com'})
            CREATE (e)-[:TRAINED_ON {rid: 'GROWTH-R1', date: date('2026-06-01')}]->(p)
            """,
        ),
        (
            "the same employee assigned to a machine, as real assignment looks",
            """
            MATCH (e:Employee {uid: 'GROWTH-E1'}), (m:Machine)
            WITH e, m ORDER BY m.uid LIMIT 1
            CREATE (e)-[:ASSIGNED_TO {rid: 'GROWTH-R2'}]->(m)
            """,
        ),
        (
            "a second affected employee, as 1910.147(c)(9) requires to be recorded",
            """
            MATCH (e:Employee {uid: 'GROWTH-E1'}), (m:Machine)
            WITH e, m ORDER BY m.uid LIMIT 1
            CREATE (e)-[:AFFECTED_BY {rid: 'GROWTH-R3'}]->(m)
            """,
        ),
        (
            "a completed inspection, by an authorized inspector who did not do the work",
            """
            // Pick the (procedure, authorized employee) pair that has not performed
            // work on that procedure: G4 requires the inspector to be independent, so
            // any other pair would make this invalid data rather than valid growth.
            MATCH (p:Procedure), (e:Employee {role: 'authorized'})
            WHERE NOT EXISTS { (e)-[:PERFORMED]->(:WorkOrder)-[:USES]->(p) }
            WITH p, e ORDER BY p.uid, e.uid LIMIT 1
            CREATE (i:Inspection {uid: 'GROWTH-I1', date: date('2026-06-02')})
            CREATE (i)-[:OF {rid: 'GROWTH-R4'}]->(p)
            CREATE (e)-[:INSPECTED {rid: 'GROWTH-R5'}]->(i)
            """,
        ),
        (
            # A brand-new machine with *its own* procedure, so the edit does not
            # change what any existing work order must account for. Reusing an
            # existing procedure would make G6 report every work order that uses it
            # -- which is G6 being right, but it would look like a false alarm from
            # the new rules and could not be attributed to either.
            "a new fully wired machine with its own procedure and isolation device",
            """
            CREATE (p:Procedure {uid: 'GROWTH-P1', title: 'growth lockout',
                                 revised: date('2026-05-01')})
            CREATE (m:Machine {uid: 'GROWTH-M1', name: 'growth press',
                               cordAndPlug: false})
            CREATE (s:EnergySource {uid: 'GROWTH-S1', kind: 'hydraulic',
                                    magnitude: 120})
            CREATE (d:IsolationDevice {uid: 'GROWTH-D1', tag: 'growth-lockout'})
            CREATE (m)-[:HAS_SOURCE {rid: 'GROWTH-R6'}]->(s)
            CREATE (s)-[:ISOLATED_BY {rid: 'GROWTH-R7'}]->(d)
            CREATE (p)-[:ISOLATES {rid: 'GROWTH-R9'}]->(d)
            CREATE (p)-[:COVERS {rid: 'GROWTH-R8'}]->(m)
            WITH p, m
            MATCH (c:Clause)
            WITH p, m, c ORDER BY c.uid LIMIT 1
            CREATE (p)-[:IMPLEMENTS {rid: 'GROWTH-R12'}]->(c)
            WITH p, m
            // G3 requires every procedure to have been inspected within the year,
            // so a new procedure arrives with its inspection. Without it the
            // scenario is an incomplete policy, not valid growth.
            CREATE (i:Inspection {uid: 'GROWTH-I2', date: date('2026-05-02')})
            CREATE (i)-[:OF {rid: 'GROWTH-R13'}]->(p)
            WITH p, m, i
            MATCH (e:Employee {role: 'authorized'})
            WHERE NOT EXISTS { (e)-[:PERFORMED]->(:WorkOrder)-[:USES]->(p) }
            WITH p, m, i, e ORDER BY e.uid LIMIT 1
            CREATE (e)-[:INSPECTED {rid: 'GROWTH-R14'}]->(i)
            """,
        ),
    ]


def _agent_memory_edits(conn) -> list[tuple[str, str]]:
    """Valid growth edits for the agent-memory archive."""
    return [
        (
            "a new belief recorded with a real cited source",
            """
            MATCH (s:Source)
            WITH s ORDER BY s.uid LIMIT 1
            CREATE (b:Belief {uid: 'GROWTH-B1', text: 'growth belief',
                              confidence: 0.7})
            CREATE (b)-[:CITES {rid: 'GROWTH-R1'}]->(s)
            """,
        ),
        (
            "a new agent granted the catalogue tool",
            """
            MATCH (t:Tool)
            WITH t ORDER BY t.uid LIMIT 1
            CREATE (a:Agent {uid: 'GROWTH-A1', name: 'growth agent'})
            CREATE (a)-[:GRANTED {rid: 'GROWTH-R2', active: true}]->(t)
            """,
        ),
        (
            "a second tool granted to the same agent, because the task needs both",
            """
            MATCH (a:Agent {uid: 'GROWTH-A1'})
            MATCH (t:Tool)
            WHERE NOT EXISTS { (a)-[:GRANTED]->(t) }
            WITH a, t ORDER BY t.uid DESC LIMIT 1
            CREATE (a)-[:GRANTED {rid: 'GROWTH-R3', active: true}]->(t)
            """,
        ),
    ]


def growth_edits(domain: str):
    """Return the growth edits for a known domain, or none."""
    builder = {"loto": _plant_edits, "agent_memory": _agent_memory_edits}.get(domain)
    return list(builder(None)) if builder else []


def run_growth_control(
    store_path: str,
    checks_path: str,
    domain: str,
    *,
    workdir: str | None = None,
    verbose: bool = False,
) -> dict:
    """Apply each valid growth edit to its own clone; count augmented checks that fire.

    Each scenario gets a fresh clone on purpose. Applying all the edits to one clone
    makes them interact -- a new machine with a new isolation device also changes what
    an existing work-order rule has to account for -- and the resulting number could
    not be attributed to either rule family. One scenario, one claim.

    Returns::

        {"domain": ..., "scenarios": N, "checks": M, "false_alarms": X,
         "fired": [{"check", "families", "scenario"}], "snapshot_families": [...],
         "valid": true}

    Raises :class:`RuntimeError` if an edit makes an *original* check fire: that means
    the edit is bad data, so counting it as a false alarm would be dishonest.
    """
    from .classify import load_checks, run_check, run_suite
    from .store import clone_store

    suite = load_checks(checks_path)
    edits = growth_edits(domain)
    if not edits:
        return GrowthResult(
            domain=domain,
            scenarios=0,
            checks=len(suite),
            false_alarms=0,
            fired=[],
            snapshot_families=[],
            applied=[],
            valid=True,
            note="no growth edits are defined for this domain",
        )

    tmp = workdir or tempfile.mkdtemp(prefix="mutagraph-growth-")
    created_tmp = workdir is None
    original_ids = {check.id for check in suite if not check.id.startswith("S-")}
    fired: dict[str, dict] = {}
    applied: list[str] = []
    try:
        import relate

        for index, (description, cypher) in enumerate(edits):
            applied.append(description)
            clone = os.path.join(tmp, f"growth-{index}.rl")
            clone_store(store_path, clone)
            conn = relate.connect(clone)
            try:
                clean = run_suite(conn, suite)
                conn.autocommit = False
                try:
                    conn.execute(cypher)
                    for check in suite:
                        after = run_check(conn, check, suite.params)
                        # Compare *gained rows*, not strict equality: a check that
                        # already reports something on the clean graph keeps those
                        # rows, and only the ones the new data added are new. Strict
                        # equality would call a correctly-silent rule a failure just
                        # because of a pre-existing unrelated row.
                        gained = [row for row in after if row not in clean.get(check.id, [])]
                        if not gained:
                            continue
                        if check.id in original_ids:
                            raise RuntimeError(
                                f"growth scenario {description!r} made the original "
                                f"check {check.id!r} report {gained[:3]}; the edit is "
                                "not valid growth"
                            )
                        fired.setdefault(check.id, {"scenario": description})
                finally:
                    conn.rollback()
                    conn.autocommit = True
            finally:
                conn.close()
            os.remove(clone)
    finally:
        if created_tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    fired_rows = []
    for check_id, info in sorted(fired.items()):
        family = _family_of(_clause_of(suite, check_id))
        fired_rows.append(
            {"check": check_id, "families": [family] if family else [], "scenario": info["scenario"]}
        )
    return GrowthResult(
        domain=domain,
        scenarios=len(edits),
        checks=len(suite),
        false_alarms=len(fired_rows),
        fired=fired_rows,
        snapshot_families=sorted(
            {family for row in fired_rows for family in row["families"] if family}
        ),
        applied=applied,
        valid=True,
    )


def _family_of(clause: str | None) -> str:
    """``observed:edge-floor`` -> ``edge-floor``; anything else is not a family."""
    if not clause or not clause.startswith("observed:"):
        return ""
    return clause[len("observed:") :]


def _clause_of(suite, check_id: str) -> str | None:
    for check in suite:
        if check.id == check_id:
            return check.clause
    return None


