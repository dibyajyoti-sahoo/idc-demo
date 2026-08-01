"""Leadership selection — steps 6, 7, 8, 9 and 15 of the planning sequence.

    6.  Business Analyst / Product Manager   (only when requirements are still soft)
    7.  Delivery Manager / Engineering Manager
    8.  Project Manager
    9.  Solution Architect / Technical Lead
    15. Team Leads, one per discipline the blueprint actually needs

Nobody is picked at random. Every candidate is scored on the priority order the
business asked for:

    1 skills / technology match     6 current workload
    2 role / designation fit        7 leave schedule
    3 domain experience             8 performance history
    4 similar past projects         9 project continuity (worked together before)
    5 current availability         10 manual preference — honoured unless it conflicts

Read-only. Returns recommendations with the reasoning attached; only the Project
Manager is persisted, and only when the proposal is approved.
"""

import logging
import re

from . import designations as roles
from .db import q

log = logging.getLogger("leadership")

# how much each signal is worth — mirrors the stated priority order
W = {
    "skill_match":     0.24,
    "role_fit":        0.20,
    "domain":          0.14,
    "similar_projects": 0.12,
    "availability":    0.10,
    "workload":        0.08,
    "performance":     0.07,
    "continuity":      0.05,
}
LEAVE_PENALTY = 0.35        # booked leave inside the first sprint
OVERLOAD_PENALTY = 0.30     # already past the focus cap

# ---- who may hold each leadership post, most preferred first ----
POSTS = {
    "business_analyst": {
        "title": "Business Analyst",
        "designations": ["Business Analyst", "System Analyst", "Product Manager",
                         "UX Researcher"],
        "disciplines": ["requirements", "analysis"],
        "responsibilities": ["Clarify requirements", "Prioritise features",
                             "Define scope", "Finalise acceptance criteria"],
    },
    "delivery_manager": {
        "title": "Delivery Manager",
        "designations": ["Delivery Manager", "Project Manager", "Release Manager",
                         "Product Manager"],
        "disciplines": ["management", "planning", "release"],
        "responsibilities": ["Check resource availability", "Review the delivery timeline",
                             "Approve staffing", "Recommend the Project Manager"],
    },
    "project_manager": {
        "title": "Project Manager",
        "designations": ["Project Manager", "Scrum Master", "Delivery Manager",
                         "Product Manager"],
        "disciplines": ["management", "planning"],
        "responsibilities": ["Own execution", "Run the sprint cadence",
                             "Manage risks and the client relationship"],
    },
    "solution_architect": {
        "title": "Solution Architect",
        "designations": ["Solution Architect", "Technical Architect", "Software Architect"],
        "disciplines": ["architecture"],
        "responsibilities": ["Design the architecture", "Define the modules",
                             "Review technical feasibility", "Estimate technical effort"],
    },
}


# ============================== data ==============================
def _pool() -> dict[int, dict]:
    """Every active person with live capacity and project counts."""
    return {r["employee_id"]: r for r in q("""
        SELECT e.employee_id, e.name, e.designation, e.department,
               COALESCE(e.experience_years, 0)::float AS experience_years,
               100 - COALESCE(SUM(a.allocation_pct) FILTER (
                     WHERE a.current_status = 'Active'
                       AND a.delete_status = FALSE), 0) AS free_pct,
               COUNT(DISTINCT a.project_id) FILTER (
                     WHERE a.current_status = 'Active'
                       AND a.delete_status = FALSE) AS active_projects
        FROM employee e
        LEFT JOIN assignment a ON a.employee_id = e.employee_id
        WHERE e.status = 'Active' AND e.delete_status = FALSE
        GROUP BY e.employee_id""")}


def _on_leave(days: int = 14) -> set[int]:
    return {r["employee_id"] for r in q("""
        SELECT DISTINCT employee_id FROM leave_holiday
        WHERE from_date <= CURRENT_DATE + %s AND to_date >= CURRENT_DATE""", (days,))}


def _skills() -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for r in q("""SELECT es.employee_id, lower(s.name) AS skill
                  FROM employee_skill es JOIN skill s USING (skill_id)"""):
        out.setdefault(r["employee_id"], set()).add(r["skill"])
    return out


def _client_history(client_id: int | None) -> set[int]:
    """People who have already delivered for this client — domain/relationship equity."""
    if not client_id:
        return set()
    return {r["employee_id"] for r in q("""
        SELECT DISTINCT a.employee_id FROM assignment a
        JOIN project p ON p.project_id = a.project_id
        WHERE p.client_id = %s AND p.delete_status = FALSE
        UNION
        SELECT project_manager_id FROM project
        WHERE client_id = %s AND project_manager_id IS NOT NULL
          AND delete_status = FALSE""", (client_id, client_id)) if r["employee_id"]}


def _delivery_record() -> dict[int, dict]:
    """Projects each person has managed, and how many landed on time."""
    out: dict[int, dict] = {}
    for r in q("""SELECT project_manager_id AS employee_id,
                         count(*) AS managed,
                         count(*) FILTER (WHERE status = 'Completed'
                               AND (actual_end_date IS NULL OR actual_end_date <= end_date))
                           AS on_time
                  FROM project
                  WHERE project_manager_id IS NOT NULL AND delete_status = FALSE
                  GROUP BY project_manager_id"""):
        out[r["employee_id"]] = {"managed": int(r["managed"]), "on_time": int(r["on_time"])}
    return out


def _contributor_record() -> dict[int, int]:
    """How many delivered projects each person has contributed to."""
    return {r["employee_id"]: int(r["n"]) for r in q("""
        SELECT a.employee_id, count(DISTINCT a.project_id) AS n
        FROM assignment a JOIN project p ON p.project_id = a.project_id
        WHERE p.delete_status = FALSE GROUP BY a.employee_id""")}


def _velocity() -> dict[int, float]:
    out = {}
    for r in q("SELECT employee_id, avg_estimate_accuracy FROM employee_velocity"):
        if r["avg_estimate_accuracy"] is not None:
            out[r["employee_id"]] = float(r["avg_estimate_accuracy"]) / 100.0
    return out


def _worked_together(employee_ids: list[int]) -> dict[int, int]:
    """How many shared past projects each person has with the slate so far."""
    if not employee_ids:
        return {}
    return {r["employee_id"]: int(r["shared"]) for r in q("""
        SELECT a2.employee_id, count(DISTINCT a2.project_id) AS shared
        FROM assignment a1 JOIN assignment a2 ON a1.project_id = a2.project_id
        WHERE a1.employee_id = ANY(%s) AND a2.employee_id <> ALL(%s)
        GROUP BY a2.employee_id""", (employee_ids, employee_ids))}


# ============================== scoring ==============================
def _stack_terms(tech_stack: dict | None) -> set[str]:
    """Flatten the blueprint tech stack into lowercase match terms."""
    terms: set[str] = set()
    for key, vals in (tech_stack or {}).items():
        if key in ("rationale", "assumed") or not isinstance(vals, list):
            continue
        for v in vals:
            for part in re.split(r"[\s/,()]+", str(v).lower()):
                if len(part) > 2:
                    terms.add(part)
    return terms


def _score(c: dict, post: dict, ctx: dict) -> dict | None:
    """Score one candidate for one post. Returns None when hard-excluded."""
    designation = c.get("designation") or ""
    preferred = post["designations"]

    # 2. role / designation fit — an exact post match beats a discipline match
    if designation in preferred:
        role_fit = 1.0 - (preferred.index(designation) * 0.12)
    else:
        role_fit = roles.fit(designation, post["disciplines"])
        if role_fit < 0.45:
            return None                      # wrong kind of person for this post

    # 1. skills / technology
    mine = ctx["skills"].get(c["employee_id"], set())
    terms = ctx["stack_terms"]
    hits = sorted({t for t in terms if any(t in s for s in mine)})
    skill_match = min(1.0, len(hits) / 4.0) if terms else 0.5

    # 3. domain experience — worked for this client before
    domain = 1.0 if c["employee_id"] in ctx["client_people"] else 0.0

    # 4. similar past projects
    rec = ctx["delivery"].get(c["employee_id"], {})
    managed, on_time = rec.get("managed", 0), rec.get("on_time", 0)
    contributed = ctx["contributed"].get(c["employee_id"], 0)
    similar = min(1.0, (managed * 0.25) + (contributed * 0.08))

    # 5-6. availability and workload
    free = int(c["free_pct"])
    availability = max(0.0, min(1.0, free / 100.0))
    workload = max(0.0, 1.0 - (c["active_projects"] / 3.0))

    # 8. performance history
    accuracy = ctx["velocity"].get(c["employee_id"])
    delivery_rate = (on_time / managed) if managed else None
    performance = (0.5 * (accuracy if accuracy is not None else 0.5)
                   + 0.5 * (delivery_rate if delivery_rate is not None else 0.5))

    # 9. continuity with the people already on the slate
    shared = ctx["together"].get(c["employee_id"], 0)
    continuity = min(1.0, shared / 3.0)

    score = (W["skill_match"] * skill_match + W["role_fit"] * role_fit
             + W["domain"] * domain + W["similar_projects"] * similar
             + W["availability"] * availability + W["workload"] * workload
             + W["performance"] * performance + W["continuity"] * continuity)

    # 7. leave, and the focus cap — penalties, not exclusions, for leadership posts
    warnings = []
    if c["employee_id"] in ctx["on_leave"]:
        score -= LEAVE_PENALTY
        warnings.append("has leave booked in the next two weeks")
    if c["active_projects"] >= 3:
        score -= OVERLOAD_PENALTY
        warnings.append(f"already on {c['active_projects']} active projects")
    if free < 20:
        warnings.append(f"only {free}% capacity free")

    # seniority nudge — leadership posts want experience
    score += min(0.06, float(c["experience_years"]) / 250.0)

    why = []
    if designation in preferred:
        why.append(f"{designation} is a direct fit for {post['title']}")
    else:
        why.append(roles.explain(designation, post["disciplines"]))
    if hits:
        why.append("knows " + ", ".join(hits[:4]))
    if domain:
        why.append("has delivered for this client before")
    if managed:
        why.append(f"managed {managed} project(s), {on_time} on time")
    elif contributed:
        why.append(f"contributed to {contributed} project(s)")
    why.append(f"{free}% free, {c['active_projects']} active project(s)")
    if shared:
        why.append(f"worked with the proposed team on {shared} past project(s)")

    return {
        "employee_id": c["employee_id"], "name": c["name"],
        "designation": designation, "department": c["department"],
        "experience_years": c["experience_years"],
        "free_pct": free, "active_projects": c["active_projects"],
        "score": round(score, 4),
        "why": "; ".join(why),
        "warnings": warnings,
        "score_breakdown": {
            "skill_match": round(skill_match, 3), "role_fit": round(role_fit, 3),
            "domain_experience": round(domain, 3), "similar_projects": round(similar, 3),
            "availability": round(availability, 3), "workload": round(workload, 3),
            "performance": round(performance, 3), "continuity": round(continuity, 3),
        },
        "matched_skills": hits[:8],
    }


def _rank(post_key: str, ctx: dict) -> list[dict]:
    """Every eligible candidate for one post, best first.

    Anyone already 100% allocated is held back so the AI's choice matches the list
    the user sees in the dropdown. They are only offered if literally nobody else
    can hold the post, and then they carry the warning.
    """
    post = POSTS[post_key]
    ranked = [s for s in (_score(c, post, ctx) for c in ctx["pool"].values()) if s]
    ranked.sort(key=lambda r: -r["score"])
    free = [s for s in ranked if s["free_pct"] > 0]
    return free or ranked


def _resolve(post_keys: list[str], ctx: dict, taken: set[int]) -> dict[str, dict]:
    """Fill several posts at once without one post stealing another's best person.

    Posts are filled in order of REGRET — how much worse the post gets if it loses
    its top candidate. A Delivery Manager slot with two near-equal options waits;
    a Project Manager slot whose best is far ahead of the field goes first. Without
    this the greedy order lets the Delivery Manager post absorb the strongest
    Project Manager and the PM post ends up with whoever is left.
    """
    ranked = {k: _rank(k, ctx) for k in post_keys}
    out: dict[str, dict] = {}
    pending = list(post_keys)

    while pending:
        best_key, best_rank, best_list = None, None, None
        for k in pending:
            avail = [c for c in ranked[k] if c["employee_id"] not in taken]
            if not avail:
                continue
            regret = (avail[0]["score"] - avail[1]["score"]) if len(avail) > 1 \
                else avail[0]["score"]
            # ties happen when two posts share a candidate pool — break them by whose
            # top candidate scores higher, so a Project Manager lands on the PM post
            # rather than being absorbed as Delivery Manager
            rank = (round(regret, 4), avail[0]["score"])
            if best_rank is None or rank > best_rank:
                best_key, best_rank, best_list = k, rank, avail
        best_regret = best_rank[0] if best_rank else -1.0
        if best_key is None:            # nothing left that anyone can fill
            for k in pending:
                post = POSTS[k]
                out[k] = {"post": k, "title": post["title"], "required": True,
                          "responsibilities": post["responsibilities"],
                          "eligible_designations": post["designations"],
                          "selected": None, "alternatives": [], "candidates_considered": 0,
                          "note": f"nobody active and unassigned is suitable for {post['title']}"}
            break

        post = POSTS[best_key]
        sel = best_list[0]
        sel["source"] = "ai-recommended"
        out[best_key] = {
            "post": best_key, "title": post["title"], "required": True,
            "responsibilities": post["responsibilities"],
            "eligible_designations": post["designations"],
            "selected": sel, "alternatives": best_list[1:3],
            "candidates_considered": len(best_list),
            "selection_margin": round(best_regret, 4), "note": None,
        }
        taken.add(sel["employee_id"])
        pending.remove(best_key)
        # continuity is relative to who is already on the slate, so re-derive it
        ctx["together"] = _worked_together(sorted(taken))
        for k in pending:
            ranked[k] = _rank(k, ctx)
    return out


# ============================== team leads ==============================
LEAD_HINT = re.compile(r"lead|architect|manager|principal|senior|staff", re.I)

# disciplines are lowercase keys; these are what a human should read
DISC_LABEL = {
    "frontend": "Frontend", "backend": "Backend", "mobile": "Mobile", "design": "Design",
    "qa": "QA", "automation": "Test Automation", "performance": "Performance",
    "devops": "DevOps", "cloud": "Cloud", "release": "Release", "security": "Security",
    "data": "Data", "ml": "ML", "ai": "AI", "monitoring": "Monitoring",
    "documentation": "Documentation", "support": "Support", "research": "Research",
}


def lead_title(discipline: str) -> str:
    return f"{DISC_LABEL.get(discipline, discipline.replace('_', ' ').title())} Lead"


def _team_leads(ctx: dict, required_roles: list[dict], exclude: set[int]) -> list[dict]:
    """One lead per discipline the blueprint needs at least two people for."""
    by_disc: dict[str, list[dict]] = {}
    for r in required_roles or []:
        for d in roles.disciplines_for(r["designation"]):
            if d in ("management", "planning", "requirements", "analysis", "architecture"):
                continue        # covered by the posts above
            by_disc.setdefault(d, []).append(r)

    leads = []
    for disc, needs in sorted(by_disc.items(),
                              key=lambda kv: -sum(n["headcount"] for n in kv[1])):
        headcount = sum(n["headcount"] for n in needs)
        if headcount < 2:
            continue            # a single contributor does not need a lead
        ranked = []
        for c in ctx["pool"].values():
            if c["employee_id"] in exclude:
                continue
            fit = roles.fit(c.get("designation"), [disc])
            if fit < 0.6:
                continue
            seniority = min(1.0, float(c["experience_years"]) / 12.0)
            titled = 1.0 if LEAD_HINT.search(c.get("designation") or "") else 0.0
            mine = ctx["skills"].get(c["employee_id"], set())
            hits = sorted({t for t in ctx["stack_terms"] if any(t in s for s in mine)})
            skill = min(1.0, len(hits) / 3.0) if ctx["stack_terms"] else 0.5
            shared = ctx["together"].get(c["employee_id"], 0)
            score = (0.30 * seniority + 0.20 * titled + 0.22 * skill + 0.15 * fit
                     + 0.08 * max(0.0, min(1.0, int(c["free_pct"]) / 100.0))
                     + 0.05 * min(1.0, shared / 3.0))
            if c["employee_id"] in ctx["on_leave"]:
                score -= 0.2
            ranked.append({
                "employee_id": c["employee_id"], "name": c["name"],
                "designation": c["designation"], "free_pct": int(c["free_pct"]),
                "experience_years": c["experience_years"], "score": round(score, 4),
                "matched_skills": hits[:6],
                "why": (f"{c['experience_years']:.0f} yrs in {disc}"
                        + (f", knows {', '.join(hits[:3])}" if hits else "")
                        + f", {int(c['free_pct'])}% free"),
            })
        ranked.sort(key=lambda r: -r["score"])
        if ranked:
            leads.append({
                "discipline": disc,
                "title": lead_title(disc),
                "leads_headcount": headcount,
                "covers": [n["designation"] for n in needs],
                "selected": ranked[0],
                "alternatives": ranked[1:3],
            })
            exclude.add(ranked[0]["employee_id"])
    return leads


# ============================== entry point ==============================
def build_slate(blueprint: dict | None = None, client_id: int | None = None,
                preferred_pm_id: int | None = None, intake_confidence: int = 100,
                has_documents: bool = False) -> dict:
    """Recommend the whole leadership team for a project. Writes nothing."""
    bp = blueprint or {}
    complexity = bp.get("complexity", "Medium")
    required_roles = bp.get("required_roles", [])

    ctx = {
        "pool": _pool(),
        "on_leave": _on_leave(),
        "skills": _skills(),
        "stack_terms": _stack_terms(bp.get("tech_stack")),
        "client_people": _client_history(client_id),
        "delivery": _delivery_record(),
        "contributed": _contributor_record(),
        "velocity": _velocity(),
        "together": {},
    }

    # ---- which posts does this project actually need? ----
    needs_ba = (intake_confidence < 70 or not has_documents
                or complexity in ("Large", "Enterprise"))
    needs_dm = complexity in ("Large", "Enterprise")
    needs_arch = complexity != "Small"
    plan = [("business_analyst", needs_ba), ("delivery_manager", needs_dm),
            ("project_manager", True), ("solution_architect", needs_arch)]

    posts, chosen = {}, set()
    for key, needed in plan:
        if not needed:
            posts[key] = {"post": key, "title": POSTS[key]["title"], "selected": None,
                          "required": False,
                          "note": f"not required for a {complexity} project"}

    # step 8 — a manually chosen PM is honoured, and locked in before anything else
    # so no other post can take them; conflicts are surfaced, never silently applied
    if preferred_pm_id:
        c = ctx["pool"].get(preferred_pm_id)
        if c:
            s = _score(c, POSTS["project_manager"], ctx) or {
                "employee_id": c["employee_id"], "name": c["name"],
                "designation": c["designation"], "department": c["department"],
                "experience_years": c["experience_years"], "free_pct": int(c["free_pct"]),
                "active_projects": c["active_projects"], "score": 0.0,
                "why": f"{c['designation']} — chosen by you", "warnings": [],
                "score_breakdown": {}, "matched_skills": []}
            s["source"] = "user-selected"
            warn = list(s.get("warnings") or [])
            if roles.fit(c.get("designation"), POSTS["project_manager"]["disciplines"]) < 0.45:
                warn.append(f"conflict: {c['designation']} does not normally run projects")
            s["warnings"] = list(dict.fromkeys(warn))
            posts["project_manager"] = {
                "post": "project_manager", "title": "Project Manager", "required": True,
                "responsibilities": POSTS["project_manager"]["responsibilities"],
                "eligible_designations": POSTS["project_manager"]["designations"],
                "selected": s, "alternatives": [],
                "note": "selected by you — the AI score is shown for reference only"}
            chosen.add(c["employee_id"])
            ctx["together"] = _worked_together(sorted(chosen))
        else:
            log.warning("preferred PM %s is not active — falling back to AI selection",
                        preferred_pm_id)

    # everything still open is resolved together, by regret
    todo = [k for k, needed in plan if needed and k not in posts]
    posts.update(_resolve(todo, ctx, chosen))

    leads = _team_leads(ctx, required_roles, chosen)

    filled = [p for p in posts.values() if p.get("selected")]
    return {
        "complexity": complexity,
        "posts": posts,
        "team_leads": leads,
        "summary": {
            "posts_required": sum(1 for p in posts.values() if p.get("required")),
            "posts_filled": len(filled),
            "unfilled": [p["title"] for p in posts.values()
                         if p.get("required") and not p.get("selected")],
            "team_leads": len(leads),
            "leadership_headcount": len(filled) + len(leads),
        },
        "policy": {"weights": W, "leave_penalty": LEAVE_PENALTY,
                   "overload_penalty": OVERLOAD_PENALTY,
                   "priority_order": ["skills/technology", "role fit", "domain experience",
                                      "similar past projects", "availability", "workload",
                                      "leave schedule", "performance history",
                                      "team continuity", "manual preference"]},
    }
