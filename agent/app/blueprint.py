"""Project blueprint — steps 3, 4, 5, 10 and 11 of the planning sequence.

Before any task is written, the planner must understand the SHAPE of the project:

    3.  how complex is it?          Small · Medium · Large · Enterprise
    4.  what technology is needed?  frontend, backend, database, cloud, auth, devops, AI
    5.  which roles are required?   derived from the features, not from who is free
    10. what are the modules?
    11. what features live in each module?

Roles are named here but NOBODY is picked — staffing happens later, in
`leadership.py` (managers) and `assignment.py` (individual contributors). Any
designation named here that the catalog does not have is created, so master data
stays complete.

Read-only apart from that designation top-up.
"""

import logging

from pydantic import BaseModel, Field

from . import designations as roles
from .config import OPENAI_MODEL

log = logging.getLogger("blueprint")

BANDS = ("Small", "Medium", "Large", "Enterprise")


# ============================== LLM shapes ==============================
class TechStack(BaseModel):
    frontend: list[str] = Field(default_factory=list)
    backend: list[str] = Field(default_factory=list)
    database: list[str] = Field(default_factory=list)
    cloud: list[str] = Field(default_factory=list)
    authentication: list[str] = Field(default_factory=list)
    devops: list[str] = Field(default_factory=list)
    ai: list[str] = Field(default_factory=list)
    integrations: list[str] = Field(default_factory=list,
                                    description="third-party services this must talk to")
    rationale: str = Field(default="", description="one or two lines on why this stack")
    assumed: list[str] = Field(default_factory=list,
                               description="choices you assumed because the brief was silent — "
                                           "these need user confirmation")


PROJECT_TYPES = [
    "Web Application", "Mobile Application", "AI Platform", "SaaS Product",
    "Internal Tool", "Enterprise Platform", "Data Platform", "API / Integration",
    "E-commerce", "Migration / Modernisation",
]


class Component(BaseModel):
    name: str = Field(description="e.g. Web Client, API Gateway, Auth Service, Vector Store")
    kind: str = Field(default="service",
                      description="client | service | datastore | queue | external | job | model")
    responsibility: str = ""
    technology: str = Field(default="", description="what it is built with")
    talks_to: list[str] = Field(default_factory=list,
                                description="names of other components it calls")


class Architecture(BaseModel):
    style: str = Field(default="",
                       description="e.g. modular monolith, microservices, event-driven, serverless")
    style_rationale: str = ""
    components: list[Component] = Field(description="5-12 components covering the whole system")
    data_flow: list[str] = Field(default_factory=list,
                                 description="the main request/data paths, in order")
    ai_workflow: list[str] = Field(default_factory=list,
                                   description="the AI/ML pipeline steps, if any")
    external_integrations: list[str] = Field(default_factory=list)
    deployment: str = Field(default="", description="how and where this is deployed")
    environments: list[str] = Field(default_factory=list,
                                    description="e.g. dev, staging, production")
    non_functional: list[str] = Field(default_factory=list,
                                      description="performance, security, availability targets")


class ModuleDep(BaseModel):
    module: str = Field(description="the module that is blocked")
    depends_on: str = Field(description="the module that must be delivered first")
    why: str = ""


class FeatureDep(BaseModel):
    feature: str
    depends_on: str
    why: str = ""


class FeatureSpec(BaseModel):
    name: str
    description: str = ""
    priority: str = Field(default="Medium", description="High | Medium | Low")
    complexity: str = Field(default="Medium", description="Easy | Medium | Hard")
    required_roles: list[str] = Field(
        default_factory=list,
        description="designations this feature needs, e.g. Backend Developer, QA Engineer, "
                    "UI/UX Designer, Security Engineer, Data Engineer, DevOps Engineer")


class ModuleSpec(BaseModel):
    name: str = Field(description="e.g. Authentication, Dashboard, Billing, Admin Panel")
    purpose: str = Field(default="", description="one line on what this module is for")
    components: list[str] = Field(
        default_factory=list,
        description="architecture components this module is delivered in")
    features: list[FeatureSpec] = Field(description="2-8 features in this module")


class RoleNeed(BaseModel):
    designation: str
    headcount: int = Field(default=1, ge=1, le=20)
    why: str = ""


class Blueprint(BaseModel):
    # ---- the field order IS the reasoning order: the model fills classification
    # first, then architecture, and only then derives modules from the components ----
    project_type: str = Field(description="one of: " + " | ".join(PROJECT_TYPES))
    project_type_rationale: str = Field(default="", description="one line on why")
    secondary_types: list[str] = Field(
        default_factory=list, description="other types that also apply, if any")
    complexity: str = Field(description="Small | Medium | Large | Enterprise")
    complexity_drivers: list[str] = Field(
        default_factory=list, description="3-6 concrete reasons for that rating")
    has_ai_components: bool = False
    has_payments: bool = False
    is_multi_tenant: bool = False
    high_security: bool = Field(
        default=False, description="true when compliance, PII, PCI, HIPAA or SOC2 is in play")
    high_scalability: bool = Field(
        default=False, description="true when the brief demands high load or global scale")
    tech_stack: TechStack
    architecture: Architecture = Field(
        description="the solution architecture — settle this BEFORE listing modules")
    modules: list[ModuleSpec] = Field(
        description="3-9 modules DERIVED from the architecture components above")
    module_dependencies: list[ModuleDep] = Field(
        default_factory=list,
        description="which modules must be delivered before which others")
    feature_dependencies: list[FeatureDep] = Field(
        default_factory=list, description="cross-feature ordering that matters")
    required_roles: list[RoleNeed] = Field(
        description="every designation the delivery needs, with headcount")
    recommended_team_size: int = Field(default=5, ge=1, le=100)
    open_questions: list[str] = Field(
        default_factory=list, description="technology or scope choices the user should confirm")


SYSTEM = """You are a solution architect producing the technical blueprint for a software
project, BEFORE any tasks or people are decided.

Work in this order and do not jump ahead — each step constrains the next:

    classify the project → judge complexity → choose the stack →
    design the architecture → derive modules from the components →
    features inside modules → dependencies between them → the roles needed

Your output drives the rest of the plan, so be concrete and honest:

- project_type: pick the single best fit from the list. This changes everything
  downstream — a Mobile Application needs app-store release work and device QA, a
  Data Platform needs pipelines and lineage, an AI Platform needs evaluation and
  guardrails, an Enterprise Platform needs SSO, audit and role management.
- complexity: judge it on modules, features, integrations, AI, security, multi-tenancy
  and scale — not on how long the brief is. Small = one team, a few weeks.
  Enterprise = multiple squads, compliance, heavy integration, long horizon.
- architecture: settle this BEFORE modules. Name the real components (clients,
  services, datastores, queues, jobs, models, external systems), say what each is
  responsible for and what it talks to, then the main data flows, the AI pipeline if
  there is one, the external integrations, and how it deploys. Modules that do not
  map to a component are a sign the architecture is incomplete — fix the architecture.
- modules: each one names the architecture `components` it is delivered in.
- module_dependencies / feature_dependencies: only real ordering constraints —
  "Billing depends on Authentication" is real, "Reporting depends on Dashboard"
  usually is not. These drive the build order, milestones and sprints, so getting
  them wrong serialises work that could have run in parallel. Never create a cycle.
- tech_stack: name real technologies. If the brief did not state a choice, pick a
  sensible default AND list it in `assumed` so the user can confirm it.
- modules: logical groupings a delivery team would actually organise around
  (Authentication, Dashboard, Notifications, Reporting, Billing, Settings, Admin Panel...).
- features: what a user can do. Each feature names the designations required to build it —
  a payment feature needs Backend Developer + QA Engineer + Security Engineer, a dashboard
  needs Frontend Developer + UI/UX Designer, reporting needs Data Engineer.
- required_roles: roll the feature roles up into the team you need, with headcount.
  Do NOT name individual people — you do not know who is available.
- open_questions: only genuine decisions that change the architecture.

Use the exact designation names from this catalog wherever one fits:
""" + ", ".join(sorted(roles.DESIGNATIONS)) + """
If the project genuinely needs a role that is not in that list, name it plainly
(e.g. "Salesforce Developer") — it will be added to the catalog."""


def _llm(temp: float = 0.2):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=OPENAI_MODEL, temperature=temp)


# ======================= deterministic complexity =======================
def score_complexity(bp: "Blueprint") -> dict:
    """Cross-check the LLM's rating with a rule-based score.

    The LLM is good at reading intent but drifts on scale, so the structural
    signals get the final say when the two disagree by more than one band.
    """
    n_modules = len(bp.modules)
    n_features = sum(len(m.features) for m in bp.modules)
    n_integrations = len(bp.tech_stack.integrations)
    team = bp.recommended_team_size

    points = 0
    signals: list[str] = []

    def add(n: int, label: str):
        nonlocal points
        points += n
        if n:
            signals.append(label)

    add(0 if n_modules <= 3 else 1 if n_modules <= 5 else 2 if n_modules <= 8 else 3,
        f"{n_modules} modules")
    add(0 if n_features <= 8 else 1 if n_features <= 18 else 2 if n_features <= 35 else 3,
        f"{n_features} features")
    add(0 if team <= 4 else 1 if team <= 8 else 2 if team <= 15 else 3,
        f"team of ~{team}")
    add(0 if n_integrations <= 1 else 1 if n_integrations <= 3 else 2,
        f"{n_integrations} third-party integrations")
    add(2 if bp.has_ai_components else 0, "AI/ML components")
    add(2 if bp.high_security else 0, "security or compliance requirements")
    add(2 if bp.is_multi_tenant else 0, "multi-tenancy")
    add(1 if bp.high_scalability else 0, "high scalability target")
    add(1 if bp.has_payments else 0, "payment processing")

    band = ("Small" if points <= 3 else "Medium" if points <= 7
            else "Large" if points <= 12 else "Enterprise")
    return {"computed": band, "points": points, "signals": signals,
            "counts": {"modules": n_modules, "features": n_features,
                       "integrations": n_integrations, "team_size": team}}


def _reconcile(stated: str, computed: dict) -> tuple[str, str]:
    """Return (final_band, note)."""
    stated = stated if stated in BANDS else computed["computed"]
    si, ci = BANDS.index(stated), BANDS.index(computed["computed"])
    if si == ci:
        return stated, f"{stated} — structural signals agree ({computed['points']} pts)"
    if abs(si - ci) == 1:
        return stated, (f"{stated} — close call, structural signals suggested "
                        f"{computed['computed']} ({computed['points']} pts)")
    return computed["computed"], (
        f"{computed['computed']} — overriding the stated '{stated}': "
        f"{computed['points']} structural points from {', '.join(computed['signals'][:4])}")


# ============================== entry point ==============================
def analyze(brief: str, answers: dict | None = None, documents: str = "",
            username: str = "system", tracker=None) -> dict:
    """Stages 4, 5, 6, 7, 8, 9 — classification through dependency analysis.

    One structured call, but the schema field order forces the model to classify,
    then architect, then derive modules from the components it just named, rather
    than inventing modules and back-filling an architecture around them.
    """
    parts = [f"PROJECT BRIEF:\n{brief}"]
    if answers:
        parts.append("REQUIREMENTS GATHERED:\n"
                     + "\n".join(f"- {k}: {v}" for k, v in answers.items() if v))
    if documents:
        parts.append("REQUIREMENT DOCUMENTS — treat as authoritative:\n" + documents[:18000])

    cfg = {"run_name": "project-blueprint", "tags": ["blueprint"],
           "metadata": {"langfuse_user_id": username}}
    if tracker is not None:
        cfg["callbacks"] = [tracker]
    bp: Blueprint = _llm().with_structured_output(Blueprint).invoke(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}],
        config=cfg)

    computed = score_complexity(bp)
    band, note = _reconcile(bp.complexity, computed)

    # ---- roll features up into the role plan, and keep the catalog complete ----
    from_features: dict[str, int] = {}
    for m in bp.modules:
        for f in m.features:
            for r in f.required_roles:
                from_features[r] = from_features.get(r, 0) + 1

    role_plan = []
    seen = set()
    for r in bp.required_roles:
        seen.add(r.designation)
        role_plan.append({"designation": r.designation, "headcount": r.headcount,
                          "why": r.why, "feature_count": from_features.get(r.designation, 0)})
    # roles a feature asked for but the roll-up forgot
    for name, count in from_features.items():
        if name not in seen:
            role_plan.append({"designation": name, "headcount": 1,
                              "why": f"required by {count} feature(s)", "feature_count": count})
    role_plan.sort(key=lambda r: (-r["feature_count"], r["designation"]))

    created = []
    try:
        from . import master
        created = master.ensure_designations([r["designation"] for r in role_plan],
                                             username)["created"]
    except Exception:
        log.warning("could not top up the designation catalog", exc_info=True)

    modules = [{"name": m.name, "purpose": m.purpose, "components": m.components,
                "features": [{**f.model_dump(),
                              "module": m.name,
                              "disciplines": roles.classify_task(f.name, f.description)}
                             for f in m.features]}
               for m in bp.modules]

    # ---- stage 9: turn the declared edges into build order and parallel tracks ----
    arch = bp.architecture.model_dump()
    known = {c["name"].strip().lower() for c in arch.get("components", [])}
    orphans = [m["name"] for m in modules
               if m["components"] and not any(c.strip().lower() in known for c in m["components"])]
    unmapped = [m["name"] for m in modules if not m["components"]]

    from . import dependencies as deps
    graph = deps.analyze({"modules": modules,
                          "module_dependencies": [d.model_dump() for d in bp.module_dependencies],
                          "feature_dependencies": [d.model_dump() for d in bp.feature_dependencies]})

    return {
        "project_type": bp.project_type,
        "project_type_rationale": bp.project_type_rationale,
        "secondary_types": bp.secondary_types,
        "architecture": {**arch,
                         "modules_without_component": unmapped,
                         "modules_off_architecture": orphans},
        "dependency_analysis": graph,
        "complexity": band,
        "complexity_note": note,
        "complexity_stated_by_model": bp.complexity,
        "complexity_signals": computed,
        "complexity_drivers": bp.complexity_drivers,
        "flags": {"ai": bp.has_ai_components, "payments": bp.has_payments,
                  "multi_tenant": bp.is_multi_tenant, "high_security": bp.high_security,
                  "high_scalability": bp.high_scalability},
        "tech_stack": bp.tech_stack.model_dump(),
        "modules": modules,
        "required_roles": role_plan,
        "recommended_team_size": bp.recommended_team_size,
        "open_questions": bp.open_questions,
        "designations_created": created,
        "totals": {"modules": len(modules),
                   "features": sum(len(m["features"]) for m in modules),
                   "roles": len(role_plan),
                   "headcount": sum(r["headcount"] for r in role_plan),
                   "components": len(arch.get("components", [])),
                   "integrations": len(arch.get("external_integrations", [])),
                   "module_dependencies": graph["totals"]["edges"],
                   "parallel_tracks": graph["totals"]["tracks"]},
    }


def outline(bp: dict, limit: int = 60) -> str:
    """Compact architecture + module/feature text, fed to the task planner.

    The planner sees the components and the build order, so tasks land on the right
    part of the system and dependencies match the module graph.
    """
    if not bp or not bp.get("modules"):
        return ""
    lines: list[str] = []

    if bp.get("project_type"):
        lines.append(f"PROJECT TYPE: {bp['project_type']} — {bp.get('project_type_rationale', '')}")

    arch = bp.get("architecture") or {}
    if arch.get("components"):
        lines.append(f"ARCHITECTURE ({arch.get('style') or 'unspecified style'}):")
        for c in arch["components"][:14]:
            talks = ", ".join(c.get("talks_to") or [])
            lines.append(f"  · {c['name']} [{c.get('kind', 'service')}] "
                         f"{c.get('technology', '')} — {c.get('responsibility', '')}"
                         + (f" → {talks}" if talks else ""))
        if arch.get("data_flow"):
            lines.append("  data flow: " + " → ".join(arch["data_flow"][:8]))
        if arch.get("ai_workflow"):
            lines.append("  AI flow: " + " → ".join(arch["ai_workflow"][:8]))
        if arch.get("deployment"):
            lines.append(f"  deployment: {arch['deployment']}")

    dep = bp.get("dependency_analysis") or {}
    if dep.get("levels"):
        lines.append("BUILD ORDER (tasks must respect this):")
        for lvl in dep["levels"]:
            lines.append(f"  level {lvl['level']}: " + ", ".join(lvl["modules"]))
    if dep.get("critical_path") and len(dep["critical_path"]) > 1:
        lines.append("  critical path: " + " → ".join(dep["critical_path"]))

    n = 0
    lines.append("MODULES & FEATURES:")
    for m in bp["modules"]:
        comp = ", ".join(m.get("components") or [])
        lines.append(f"MODULE: {m['name']} — {m.get('purpose', '')}"
                     + (f"  (built in: {comp})" if comp else ""))
        for f in m["features"]:
            if n >= limit:
                break
            rr = ", ".join(f.get("required_roles") or []) or "unspecified"
            lines.append(f"  · {f['name']} [{f.get('priority', 'Medium')}] — needs {rr}")
            n += 1
    return "\n".join(lines)
