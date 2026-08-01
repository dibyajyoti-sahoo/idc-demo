"""Dependency analysis — stage 9, run before any task exists.

The blueprint declares which modules and features depend on which. This turns those
edges into the things a delivery manager actually needs:

  * **build order** — modules grouped into levels; everything in a level can start
    at the same time
  * **parallel tracks** — chains that never touch, so they can run on separate teams
  * **critical path** — the longest dependency chain, which is what the timeline is
    really bounded by
  * **blockers** — modules that gate the most downstream work, i.e. where a slip
    hurts most

Pure graph work over the blueprint. No LLM, no database, deterministic.
"""

import logging

log = logging.getLogger("dependencies")


def _norm(name: str) -> str:
    return (name or "").strip().lower()


def _levels(nodes: list[str], edges: list[tuple[str, str]]) -> tuple[list[list[str]], list[str]]:
    """Kahn layering. Returns (levels, nodes_in_cycles)."""
    idx = {_norm(n): n for n in nodes}
    indeg = {k: 0 for k in idx}
    children: dict[str, list[str]] = {k: [] for k in idx}
    for dep, node in edges:                      # dep must finish before node
        d, n = _norm(dep), _norm(node)
        if d in idx and n in idx and d != n:
            children[d].append(n)
            indeg[n] += 1

    levels, placed = [], set()
    frontier = sorted([k for k, v in indeg.items() if v == 0])
    while frontier:
        levels.append([idx[k] for k in frontier])
        placed.update(frontier)
        nxt = []
        for k in frontier:
            for c in children[k]:
                indeg[c] -= 1
                if indeg[c] == 0:
                    nxt.append(c)
        frontier = sorted(set(nxt))
    cycles = [idx[k] for k in idx if k not in placed]
    if cycles:
        log.warning("dependency cycle among: %s", ", ".join(cycles))
    return levels, cycles


def _longest_chain(nodes: list[str], edges: list[tuple[str, str]]) -> list[str]:
    """Longest path through the DAG — the critical path in module terms."""
    idx = {_norm(n): n for n in nodes}
    parents: dict[str, list[str]] = {k: [] for k in idx}
    for dep, node in edges:
        d, n = _norm(dep), _norm(node)
        if d in idx and n in idx and d != n:
            parents[n].append(d)

    best: dict[str, list[str]] = {}

    def walk(k: str, seen: frozenset) -> list[str]:
        if k in best:
            return best[k]
        if k in seen:                            # cycle guard
            return []
        longest: list[str] = []
        for pnode in parents[k]:
            cand = walk(pnode, seen | {k})
            if len(cand) > len(longest):
                longest = cand
        chain = longest + [k]
        best[k] = chain
        return chain

    out: list[str] = []
    for k in idx:
        c = walk(k, frozenset())
        if len(c) > len(out):
            out = c
    return [idx[k] for k in out]


def analyze(blueprint: dict) -> dict:
    """Turn the blueprint's declared edges into build order, tracks and risk."""
    modules = [m["name"] for m in (blueprint or {}).get("modules", [])]
    if not modules:
        return {"modules": [], "levels": [], "parallel_tracks": [],
                "critical_path": [], "cycles": [], "totals": {"modules": 0, "edges": 0}}

    edges = [(e.get("depends_on"), e.get("module"))
             for e in (blueprint.get("module_dependencies") or [])
             if e.get("module") and e.get("depends_on")]
    why = {(_norm(d), _norm(m)): (e.get("why") or "")
           for e in (blueprint.get("module_dependencies") or [])
           for d, m in [(e.get("depends_on"), e.get("module"))] if d and m}

    levels, cycles = _levels(modules, edges)
    critical = _longest_chain(modules, edges)

    # how much work hangs off each module — where a slip hurts most
    downstream: dict[str, set[str]] = {_norm(m): set() for m in modules}

    def collect(node: str, seen: set) -> set[str]:
        if node in seen:
            return set()
        out = set()
        for d, n in edges:
            if _norm(d) == node:
                out.add(_norm(n))
                out |= collect(_norm(n), seen | {node})
        return out

    for m in modules:
        downstream[_norm(m)] = collect(_norm(m), set())

    blockers = sorted(
        ({"module": m, "blocks": len(downstream[_norm(m)]),
          "blocks_modules": sorted(x for x in downstream[_norm(m)])}
         for m in modules if downstream[_norm(m)]),
        key=lambda b: -b["blocks"])[:5]

    # tracks = weakly-connected components, each one can go to a different team
    parent = {_norm(m): _norm(m) for m in modules}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for d, n in edges:
        d, n = _norm(d), _norm(n)
        if d in parent and n in parent:
            parent[find(d)] = find(n)
    groups: dict[str, list[str]] = {}
    for m in modules:
        groups.setdefault(find(_norm(m)), []).append(m)
    tracks = sorted(groups.values(), key=len, reverse=True)

    feature_edges = [{"feature": e.get("feature"), "depends_on": e.get("depends_on"),
                      "why": e.get("why", "")}
                     for e in (blueprint.get("feature_dependencies") or [])
                     if e.get("feature") and e.get("depends_on")]

    return {
        "modules": modules,
        "module_dependencies": [{"module": m, "depends_on": d, "why": why.get((_norm(d), _norm(m)), "")}
                                for d, m in edges],
        "feature_dependencies": feature_edges,
        "levels": [{"level": i + 1, "modules": lvl,
                    "can_run_in_parallel": len(lvl) > 1}
                   for i, lvl in enumerate(levels)],
        "parallel_tracks": [{"track": i + 1, "modules": g, "independent": len(tracks) > 1}
                            for i, g in enumerate(tracks)],
        "critical_path": critical,
        "top_blockers": blockers,
        "cycles": cycles,
        "totals": {"modules": len(modules), "edges": len(edges),
                   "levels": len(levels), "tracks": len(tracks),
                   "critical_path_length": len(critical),
                   "feature_edges": len(feature_edges)},
        "notes": ([f"Circular dependency between {', '.join(cycles)} — resolve before planning."]
                  if cycles else [])
                 + ([f"{len(tracks)} independent tracks — these can run on separate teams."]
                    if len(tracks) > 1 else [])
                 + ([f"Critical path is {len(critical)} modules deep: "
                     + " → ".join(critical)] if len(critical) > 1 else []),
    }
