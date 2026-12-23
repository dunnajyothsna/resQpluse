"""Constraint-Based Greedy Resource Allocation, Explainability & What-If Simulation Engine.

Implements:
    1. Weighted 5-factor urgency sorting (highest urgency score first)
    2. Strict constraint-based filtering (type compatibility, availability, remaining capacity)
    3. Haversine straight-line distance & estimated travel time ranking
    4. Explainable selection + explicit reasons why alternatives were NOT selected
    5. Dynamic recalculation when conditions change (never auto-cancels active deployments)
    6. Pure in-memory What-If Simulation comparing Previous vs Revised allocations side by side
"""

import json
import uuid
from typing import Dict, List, Optional, Tuple

from database import db
from distance import estimate_travel_minutes, haversine_km
from models import Allocation, AllocationHistory, Incident, Resource
from severity import calculate_urgency

ALLOCATABLE_INCIDENT_STATUSES = {
    "Reported",
    "Under Assessment",
    "Awaiting Allocation",
    "Allocation Recommended",
}


def _make_alloc_code() -> str:
    return f"ALC-{uuid.uuid4().hex[:6].upper()}"


def filter_compatible_resources(
    incident: Incident,
    resources: List[Resource],
    reserved_capacity_map: Dict[int, int],
) -> Tuple[List[Dict], List[Dict], List[str]]:
    """Filter resources by compatibility, availability, and remaining capacity.

    A resource is never over-allocated or assigned to multiple incidents simultaneously
    unless its remaining capacity explicitly covers the new requirement.

    Returns (suitable_sorted, rejected_with_reasons, summary_failure_reasons).
    """
    required_types = set(incident.get_required_types())
    required_cap = int(incident.required_capacity or 1)

    compatible_count = 0
    available_count = 0
    capacity_ok_count = 0
    candidates: List[Dict] = []
    rejected: List[Dict] = []

    for res in resources:
        if not res.is_active:
            continue

        dist = haversine_km(incident.latitude, incident.longitude, res.latitude, res.longitude)
        eta_min = estimate_travel_minutes(dist, res.resource_type)
        already_used = int(reserved_capacity_map.get(res.id, int(res.used_capacity or 0)))
        remaining_cap = max(0, int(res.capacity) - already_used)

        if required_types and res.resource_type not in required_types:
            # Keep top few incompatible nearby items concise
            rejected.append(
                {
                    "resourceId": res.resource_code,
                    "resourceName": res.name,
                    "resourceType": res.resource_type,
                    "distanceKm": dist,
                    "capacity": res.capacity,
                    "remainingCapacity": remaining_cap,
                    "availabilityStatus": res.availability_status,
                    "reason": f"Incompatible type ({res.resource_type}; requires {', '.join(required_types)}).",
                }
            )
            continue
        compatible_count += 1

        if res.availability_status != "Available":
            rejected.append(
                {
                    "resourceId": res.resource_code,
                    "resourceName": res.name,
                    "resourceType": res.resource_type,
                    "distanceKm": dist,
                    "capacity": res.capacity,
                    "remainingCapacity": remaining_cap,
                    "availabilityStatus": res.availability_status,
                    "reason": f"Currently {res.availability_status}"
                    + (f" on {res.current_incident_code}." if res.current_incident_code else "."),
                }
            )
            continue
        available_count += 1

        if remaining_cap < required_cap:
            rejected.append(
                {
                    "resourceId": res.resource_code,
                    "resourceName": res.name,
                    "resourceType": res.resource_type,
                    "distanceKm": dist,
                    "capacity": res.capacity,
                    "remainingCapacity": remaining_cap,
                    "availabilityStatus": res.availability_status,
                    "reason": (
                        f"Insufficient remaining capacity ({remaining_cap} left < {required_cap} required)."
                    ),
                }
            )
            continue
        capacity_ok_count += 1

        candidates.append(
            {
                "resource": res,
                "resourceId": res.resource_code,
                "resourceName": res.name,
                "resourceType": res.resource_type,
                "capacity": res.capacity,
                "remainingCapacity": remaining_cap,
                "availabilityStatus": res.availability_status,
                "distanceKm": dist,
                "estimatedTravelMin": eta_min,
                "distanceLabel": "Straight-line distance (Haversine)",
            }
        )

    candidates.sort(key=lambda c: (c["distanceKm"], -c["remainingCapacity"], c["resourceId"]))

    # Also add runner-up suitable units to rejected list with explicit "farther distance" reason
    if len(candidates) > 1:
        best_dist = candidates[0]["distanceKm"]
        for alt in candidates[1:]:
            rejected.insert(
                0,
                {
                    "resourceId": alt["resourceId"],
                    "resourceName": alt["resourceName"],
                    "resourceType": alt["resourceType"],
                    "distanceKm": alt["distanceKm"],
                    "capacity": alt["capacity"],
                    "remainingCapacity": alt["remainingCapacity"],
                    "availabilityStatus": alt["availabilityStatus"],
                    "reason": (
                        f"Suitable but farther away ({alt['distanceKm']} km vs {best_dist} km nearest unit)."
                    ),
                },
            )

    reasons: List[str] = []
    if compatible_count == 0:
        types_str = ", ".join(required_types) or "specified type"
        reasons.append(f"No registered active resources match required type ({types_str}).")
    elif available_count == 0:
        reasons.append(
            f"All {compatible_count} compatible resource(s) are currently allocated, busy, or unavailable."
        )
    elif capacity_ok_count == 0:
        reasons.append(
            f"{available_count} available compatible resource(s) lack sufficient remaining capacity ({required_cap})."
        )

    # Sort rejected list to surface compatible rejections first, capped concisely
    rejected.sort(
        key=lambda x: (
            0 if "Suitable but farther" in x["reason"] or "Insufficient" in x["reason"] or "Currently" in x["reason"] else 1,
            x["distanceKm"],
        )
    )
    return candidates, rejected[:8], reasons


def build_explanation(incident: Incident, chosen: Dict, alternatives_count: int) -> str:
    alt_text = (
        f" {alternatives_count} suitable backup alternative(s) remain available."
        if alternatives_count > 0
        else " No other suitable available alternatives remain."
    )
    return (
        f"{chosen['resourceName']} ({chosen['resourceId']}) is recommended for {incident.incident_code} "
        f"(urgency {round(incident.urgency_score, 1)}/100, {incident.priority}) because it is available, "
        f"matches {chosen['resourceType']}, has sufficient remaining capacity ({chosen['remainingCapacity']} >= {incident.required_capacity}), "
        f"and is the nearest suitable unit at {chosen['distanceKm']} km straight-line distance (~{chosen['estimatedTravelMin']} min est.).{alt_text}"
    )


def _serialize_alternatives(candidates: List[Dict]) -> str:
    slim = [
        {
            "resourceId": c["resourceId"],
            "resourceName": c["resourceName"],
            "resourceType": c["resourceType"],
            "capacity": c["capacity"],
            "remainingCapacity": c["remainingCapacity"],
            "availabilityStatus": c["availabilityStatus"],
            "distanceKm": c["distanceKm"],
            "estimatedTravelMin": c["estimatedTravelMin"],
            "distanceLabel": c["distanceLabel"],
        }
        for c in candidates[1:5]
    ]
    return json.dumps(slim)


def _build_reserved_capacity_map(resources: List[Resource]) -> Dict[int, int]:
    """Track already-committed capacity from active assignments so resources never over-allocate."""
    reserved: Dict[int, int] = {}
    for res in resources:
        if res.used_capacity:
            reserved[res.id] = int(res.used_capacity)
    active_allocs = Allocation.query.filter_by(is_active_assignment=True).all()
    for alloc in active_allocs:
        if alloc.resource_id is not None and alloc.incident:
            needed = int(alloc.incident.required_capacity or 1)
            # Only lock if resource already marks allocated/busy
            reserved[alloc.resource_id] = max(reserved.get(alloc.resource_id, 0), needed)
    return reserved


def run_greedy_allocation(
    incident_ids: Optional[List[str]] = None,
    actor_id: Optional[int] = None,
) -> List[Allocation]:
    """Run constraint-based greedy allocation and persist Pending recommendations for human approval."""
    query = Incident.query.filter(Incident.status.in_(ALLOCATABLE_INCIDENT_STATUSES))
    if incident_ids:
        query = Incident.query.filter(Incident.incident_code.in_(incident_ids))

    incidents = query.order_by(Incident.urgency_score.desc(), Incident.reported_at.asc()).all()
    resources = Resource.query.filter_by(is_active=True).all()
    reserved_cap = _build_reserved_capacity_map(resources)

    created_allocations: List[Allocation] = []

    for inc in incidents:
        if any(a.is_active_assignment for a in inc.allocations):
            continue

        for stale in Allocation.query.filter_by(
            incident_id=inc.id, status="Pending", allocation_type="Recommendation"
        ).all():
            stale.status = "Superseded"

        candidates, rejected, failure_reasons = filter_compatible_resources(inc, resources, reserved_cap)

        if candidates:
            chosen = candidates[0]
            res_obj: Resource = chosen["resource"]
            # Reserve full capacity if single-incident allocation OR increment by required capacity
            reserved_cap[res_obj.id] = reserved_cap.get(res_obj.id, 0) + int(inc.required_capacity or 1)
            # Mark used up in this planning pass if remaining capacity can't hold another
            explanation = build_explanation(inc, chosen, len(candidates) - 1)

            alloc = Allocation(
                allocation_code=_make_alloc_code(),
                incident_id=inc.id,
                resource_id=res_obj.id,
                allocation_type="Recommendation",
                status="Pending",
                distance_km=chosen["distanceKm"],
                estimated_travel_min=chosen["estimatedTravelMin"],
                distance_label="Straight-line distance (Haversine)",
                incident_urgency_score=inc.urgency_score,
                incident_priority=inc.priority,
                explanation=explanation,
                alternatives_json=_serialize_alternatives(candidates),
                rejected_alternatives_json=json.dumps(rejected),
                is_active_assignment=False,
            )
            inc.status = "Allocation Recommended"
        else:
            unalloc_reason = " ".join(failure_reasons) or "No compatible available resource found."
            alloc = Allocation(
                allocation_code=_make_alloc_code(),
                incident_id=inc.id,
                resource_id=None,
                allocation_type="Recommendation",
                status="Unallocated",
                distance_km=None,
                estimated_travel_min=None,
                distance_label="Straight-line distance (Haversine)",
                incident_urgency_score=inc.urgency_score,
                incident_priority=inc.priority,
                explanation=f"Unallocated: {unalloc_reason}",
                alternatives_json="[]",
                rejected_alternatives_json=json.dumps(rejected),
                is_active_assignment=False,
            )
            inc.status = "Awaiting Allocation"

        db.session.add(alloc)
        db.session.flush()
        db.session.add(
            AllocationHistory(
                allocation_id=alloc.id,
                incident_code=inc.incident_code,
                resource_code=alloc.resource.resource_code if alloc.resource else None,
                action="RECOMMENDED" if alloc.resource else "UNALLOCATED",
                actor_id=actor_id,
                reason=alloc.explanation,
            )
        )
        created_allocations.append(alloc)

    db.session.commit()
    return created_allocations


def generate_dynamic_reallocation(
    trigger_reason: str,
    actor_id: Optional[int] = None,
) -> Dict:
    """Recalculate recommendations when conditions change without auto-cancelling active deployments."""
    pending_before = {
        a.incident_id: a for a in Allocation.query.filter_by(status="Pending").all()
    }
    resources = Resource.query.filter_by(is_active=True).all()
    active_assignments = Allocation.query.filter_by(is_active_assignment=True).all()
    reserved_cap = _build_reserved_capacity_map(resources)

    open_incidents = (
        Incident.query.filter(Incident.status.in_(ALLOCATABLE_INCIDENT_STATUSES))
        .order_by(Incident.urgency_score.desc(), Incident.reported_at.asc())
        .all()
    )

    changes: List[Dict] = []
    created: List[Allocation] = []

    for inc in open_incidents:
        prev_alloc = pending_before.get(inc.id)
        prev_res_code = (
            prev_alloc.resource.resource_code if (prev_alloc and prev_alloc.resource) else None
        )

        candidates, rejected, failure_reasons = filter_compatible_resources(
            inc, resources, reserved_cap
        )
        new_res = candidates[0]["resource"] if candidates else None
        new_res_code = new_res.resource_code if new_res else None

        if prev_alloc:
            prev_alloc.status = "Superseded"

        if new_res:
            chosen = candidates[0]
            reserved_cap[new_res.id] = reserved_cap.get(new_res.id, 0) + int(inc.required_capacity or 1)
            explanation = build_explanation(inc, chosen, len(candidates) - 1)
            alloc_status = "Pending"
            dist_km = chosen["distanceKm"]
            eta_min = chosen["estimatedTravelMin"]
            alts_json = _serialize_alternatives(candidates)
        else:
            explanation = f"Unallocated: {' '.join(failure_reasons) or 'No suitable resource available.'}"
            alloc_status = "Unallocated"
            dist_km = None
            eta_min = None
            alts_json = "[]"

        is_shift = prev_res_code != new_res_code
        alloc_type = "Reallocation" if is_shift else "Recommendation"
        realloc_note = (
            f"Trigger: {trigger_reason}. Changed from {prev_res_code or 'Unallocated'} "
            f"to {new_res_code or 'Unallocated'}."
            if is_shift
            else f"Trigger: {trigger_reason}. Previous recommendation retained."
        )

        new_alloc = Allocation(
            allocation_code=_make_alloc_code(),
            incident_id=inc.id,
            resource_id=new_res.id if new_res else None,
            allocation_type=alloc_type,
            status=alloc_status,
            distance_km=dist_km,
            estimated_travel_min=eta_min,
            distance_label="Straight-line distance (Haversine)",
            incident_urgency_score=inc.urgency_score,
            incident_priority=inc.priority,
            explanation=explanation,
            alternatives_json=alts_json,
            rejected_alternatives_json=json.dumps(rejected),
            previous_resource_code=prev_res_code,
            reallocation_reason=realloc_note,
            is_active_assignment=False,
        )
        inc.status = "Allocation Recommended" if new_res else "Awaiting Allocation"
        db.session.add(new_alloc)
        db.session.flush()
        db.session.add(
            AllocationHistory(
                allocation_id=new_alloc.id,
                incident_code=inc.incident_code,
                resource_code=new_res_code,
                action="REALLOCATED" if is_shift else "RECOMMENDED",
                actor_id=actor_id,
                reason=realloc_note,
            )
        )
        created.append(new_alloc)
        changes.append(
            {
                "incidentId": inc.incident_code,
                "incidentTitle": inc.title,
                "priority": inc.priority,
                "urgencyScore": round(inc.urgency_score, 1),
                "previousResourceId": prev_res_code,
                "updatedResourceId": new_res_code,
                "changed": is_shift,
                "reason": realloc_note,
                "allocationId": new_alloc.allocation_code,
            }
        )

    advisories: List[Dict] = []
    unallocated_critical = [
        inc
        for inc in open_incidents
        if inc.priority == "Critical"
        and not any(c["incidentId"] == inc.incident_code and c["updatedResourceId"] for c in changes)
    ]
    for crit_inc in unallocated_critical:
        req_types = set(crit_inc.get_required_types())
        for act in active_assignments:
            res = act.resource
            act_inc = act.incident
            if not res or not act_inc:
                continue
            if req_types and res.resource_type not in req_types:
                continue
            if res.capacity < crit_inc.required_capacity:
                continue
            if crit_inc.urgency_score - act_inc.urgency_score >= 15:
                dist = haversine_km(crit_inc.latitude, crit_inc.longitude, res.latitude, res.longitude)
                advisories.append(
                    {
                        "incomingIncidentId": crit_inc.incident_code,
                        "incomingPriority": crit_inc.priority,
                        "incomingUrgency": round(crit_inc.urgency_score, 1),
                        "currentIncidentId": act_inc.incident_code,
                        "currentPriority": act_inc.priority,
                        "currentUrgency": round(act_inc.urgency_score, 1),
                        "resourceId": res.resource_code,
                        "resourceName": res.name,
                        "distanceToIncomingKm": dist,
                        "urgencyGain": round(crit_inc.urgency_score - act_inc.urgency_score, 1),
                        "note": (
                            "Advisory only: active deployment is NOT automatically cancelled. "
                            "Authorized human review required to redirect this unit."
                        ),
                    }
                )

    db.session.commit()
    return {
        "triggerReason": trigger_reason,
        "updatedCount": len(created),
        "changes": changes,
        "advisories": advisories,
        "allocations": [a.to_dict() for a in created],
    }


# ---------------------------------------------------------------------------
# Pure In-Memory What-If Simulation (NEVER mutates SQLite)
# ---------------------------------------------------------------------------
def _simulate_plan(
    sim_incidents: List[Dict],
    sim_resources: List[Dict],
    weights: Dict[str, float],
) -> Dict[str, Dict]:
    """Run greedy allocation purely on cloned dictionaries and return map keyed by incidentId."""
    for inc in sim_incidents:
        score = calculate_urgency(
            severity_level=inc["severityLevel"],
            people_affected=int(inc["peopleAffected"]),
            time_sensitivity=inc["timeSensitivity"],
            risk_level=inc["riskLevel"],
            vulnerability_level=inc.get("vulnerabilityLevel", "Moderate"),
            weights=weights,
        )
        inc["urgencyScore"] = score["urgencyScore"]
        inc["priority"] = score["priority"]

    ordered = sorted(sim_incidents, key=lambda x: (-x["urgencyScore"], x["id"]))
    remaining_cap = {
        r["id"]: (0 if r["availabilityStatus"] != "Available" else max(0, int(r["capacity"]) - int(r.get("usedCapacity", 0))))
        for r in sim_resources
    }
    plan: Dict[str, Dict] = {}

    for inc in ordered:
        req_types = set(inc.get("requiredResourceTypes") or [])
        req_cap = int(inc.get("requiredCapacity", 1))
        candidates = []
        for r in sim_resources:
            if not r.get("isActive", True):
                continue
            if req_types and r["resourceType"] not in req_types:
                continue
            if r["availabilityStatus"] != "Available":
                continue
            if remaining_cap[r["id"]] < req_cap:
                continue
            dist = haversine_km(inc["latitude"], inc["longitude"], r["latitude"], r["longitude"])
            candidates.append((dist, -remaining_cap[r["id"]], r))

        candidates.sort(key=lambda t: (t[0], t[1], t[2]["id"]))
        if candidates:
            dist, _, chosen = candidates[0]
            remaining_cap[chosen["id"]] -= req_cap
            plan[inc["id"]] = {
                "incidentId": inc["id"],
                "title": inc["title"],
                "urgencyScore": inc["urgencyScore"],
                "priority": inc["priority"],
                "resourceId": chosen["id"],
                "resourceName": chosen["name"],
                "resourceType": chosen["resourceType"],
                "distanceKm": dist,
                "estimatedTravelMin": estimate_travel_minutes(dist, chosen["resourceType"]),
                "status": "Recommended",
                "reason": (
                    f"Nearest suitable available {chosen['resourceType']} "
                    f"({dist} km, capacity {chosen['capacity']})."
                ),
            }
        else:
            plan[inc["id"]] = {
                "incidentId": inc["id"],
                "title": inc["title"],
                "urgencyScore": inc["urgencyScore"],
                "priority": inc["priority"],
                "resourceId": None,
                "resourceName": None,
                "resourceType": None,
                "distanceKm": None,
                "estimatedTravelMin": None,
                "status": "Unallocated",
                "reason": "No available compatible resource with sufficient remaining capacity.",
            }
    return plan


def run_what_if_simulation(scenario: Dict, active_weights: Dict[str, float]) -> Dict:
    """Compare baseline allocation vs revised hypothetical scenario without altering DB."""
    db_incidents = (
        Incident.query.filter(Incident.status != "Resolved")
        .order_by(Incident.urgency_score.desc())
        .all()
    )
    db_resources = Resource.query.filter_by(is_active=True).all()

    def clone_inc(i: Incident) -> Dict:
        return {
            "id": i.incident_code,
            "title": i.title,
            "incidentType": i.incident_type,
            "latitude": float(i.latitude),
            "longitude": float(i.longitude),
            "peopleAffected": int(i.people_affected),
            "severityLevel": i.severity_level,
            "timeSensitivity": i.time_sensitivity,
            "riskLevel": i.risk_level,
            "vulnerabilityLevel": i.vulnerability_level or "Moderate",
            "requiredResourceTypes": i.get_required_types(),
            "requiredCapacity": int(i.required_capacity),
        }

    def clone_res(r: Resource) -> Dict:
        return {
            "id": r.resource_code,
            "name": r.name,
            "resourceType": r.resource_type,
            "latitude": float(r.latitude),
            "longitude": float(r.longitude),
            "capacity": int(r.capacity),
            "usedCapacity": int(r.used_capacity or 0),
            "availabilityStatus": r.availability_status,
            "isActive": bool(r.is_active),
        }

    base_incs = [clone_inc(i) for i in db_incidents]
    base_ress = [clone_res(r) for r in db_resources]
    sim_incs = [dict(x) for x in base_incs]
    sim_ress = [dict(x) for x in base_ress]

    applied_changes: List[str] = []

    # 1. Optional resource status overrides
    for ov in scenario.get("unavailableResourceIds") or []:
        for r in sim_ress:
            if r["id"] == ov:
                r["availabilityStatus"] = "Unavailable"
                applied_changes.append(f"Marked {r['name']} ({r['id']}) as Unavailable.")

    # 2. Optional capacity overrides: [{ resourceId, capacity }]
    for cap_ov in scenario.get("capacityOverrides") or []:
        rid = cap_ov.get("resourceId")
        new_cap = int(cap_ov.get("capacity", 1))
        for r in sim_ress:
            if r["id"] == rid:
                old_cap = r["capacity"]
                r["capacity"] = max(1, new_cap)
                applied_changes.append(f"Changed {r['id']} capacity from {old_cap} to {r['capacity']}.")

    # 3. Optional incident severity overrides: [{ incidentId, severityLevel }]
    for sev_ov in scenario.get("severityOverrides") or []:
        iid = sev_ov.get("incidentId")
        new_sev = sev_ov.get("severityLevel")
        if new_sev in ("Low", "Medium", "High", "Critical"):
            for i in sim_incs:
                if i["id"] == iid:
                    old_sev = i["severityLevel"]
                    i["severityLevel"] = new_sev
                    applied_changes.append(f"Changed {i['id']} severity from {old_sev} to {new_sev}.")

    # 4. Optional hypothetical new emergency incident
    new_inc = scenario.get("newIncident")
    if new_inc and new_inc.get("title"):
        sim_id = "SIM-NEW-001"
        sim_incs.append(
            {
                "id": sim_id,
                "title": str(new_inc["title"]).strip(),
                "incidentType": new_inc.get("incidentType", "Medical emergency"),
                "latitude": float(new_inc.get("latitude", 12.9716)),
                "longitude": float(new_inc.get("longitude", 77.5946)),
                "peopleAffected": int(new_inc.get("peopleAffected", 12)),
                "severityLevel": new_inc.get("severityLevel", "Critical"),
                "timeSensitivity": new_inc.get("timeSensitivity", "Immediate"),
                "riskLevel": new_inc.get("riskLevel", "High"),
                "vulnerabilityLevel": new_inc.get("vulnerabilityLevel", "High"),
                "requiredResourceTypes": new_inc.get("requiredResourceTypes") or ["Ambulance"],
                "requiredCapacity": int(new_inc.get("requiredCapacity", 4)),
            }
        )
        applied_changes.append(f"Added hypothetical incident '{new_inc['title']}' ({sim_id}).")

    # 5. Optional custom weights preview
    sim_weights = scenario.get("weights") or active_weights
    if scenario.get("weights"):
        applied_changes.append("Applied simulated urgency scoring weights.")

    baseline_plan = _simulate_plan(base_incs, base_ress, active_weights)
    revised_plan = _simulate_plan(sim_incs, sim_ress, sim_weights)

    all_ids = sorted(
        set(baseline_plan.keys()) | set(revised_plan.keys()),
        key=lambda k: -(revised_plan.get(k) or baseline_plan[k])["urgencyScore"],
    )

    comparisons = []
    changed_count = 0
    for inc_id in all_ids:
        b = baseline_plan.get(inc_id)
        r = revised_plan.get(inc_id)
        b_res = b["resourceId"] if b else None
        r_res = r["resourceId"] if r else None

        if not b and r:
            change_type = "Newly Assigned" if r_res else "Now Unallocated"
            reason = f"Hypothetical incident added (urgency {r['urgencyScore']}). {r['reason']}"
        elif b_res == r_res:
            change_type = "Unchanged"
            reason = "Allocation unaffected by this simulation scenario."
        elif not b_res and r_res:
            change_type = "Newly Assigned"
            reason = f"Resource {r_res} became optimal under revised constraints."
        elif b_res and not r_res:
            change_type = "Now Unallocated"
            reason = f"Previously assigned {b_res} is no longer available or has insufficient capacity."
        else:
            change_type = "Changed"
            reason = f"Reassigned from {b_res} to {r_res} due to updated urgency, availability, or capacity."

        if change_type != "Unchanged":
            changed_count += 1

        comparisons.append(
            {
                "incidentId": inc_id,
                "title": (r or b)["title"],
                "changeType": change_type,
                "previous": b,
                "revised": r,
                "urgencyDelta": round((r["urgencyScore"] if r else 0) - (b["urgencyScore"] if b else 0), 1),
                "reason": reason,
            }
        )

    return {
        "appliedChanges": applied_changes,
        "summary": {
            "totalEvaluated": len(comparisons),
            "changedCount": changed_count,
            "newlyAssigned": sum(1 for c in comparisons if c["changeType"] == "Newly Assigned"),
            "nowUnallocated": sum(1 for c in comparisons if c["changeType"] == "Now Unallocated"),
            "reassigned": sum(1 for c in comparisons if c["changeType"] == "Changed"),
        },
        "comparisons": comparisons,
        "note": "Read-only What-If Simulation: real SQLite database records were NOT modified.",
    }
