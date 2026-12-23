import json
from datetime import datetime, timezone
from werkzeug.security import check_password_hash, generate_password_hash
from database import db


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    user_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(32), nullable=False, default="dispatcher")
    department = db.Column(db.String(120), nullable=True, default="Emergency Operations")
    phone = db.Column(db.String(32), nullable=True)
    address = db.Column(db.String(255), nullable=True, default="")
    district = db.Column(db.String(100), nullable=True, default="")
    city = db.Column(db.String(100), nullable=True, default="")
    emergency_contact = db.Column(db.String(32), nullable=True, default="")
    terms_accepted = db.Column(db.Boolean, nullable=False, default=True)
    operational_area = db.Column(db.String(120), nullable=False, default="All")
    badge_id = db.Column(db.String(40), nullable=True)
    shift = db.Column(db.String(80), nullable=True, default="Alpha Watch (08:00 - 20:00)")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    can_approve = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def to_dict(self):
        return {
            "id": self.id,
            "userCode": self.user_code,
            "name": self.name,
            "email": self.email,
            "role": self.role,
            "department": self.department or "",
            "phone": self.phone or "",
            "address": self.address or "",
            "district": self.district or "",
            "city": self.city or "",
            "emergencyContact": self.emergency_contact or "",
            "termsAccepted": bool(self.terms_accepted),
            "operationalArea": self.operational_area,
            "badgeId": self.badge_id,
            "shift": self.shift,
            "isActive": self.is_active,
            "canApprove": self.can_approve,
            "createdAt": iso(self.created_at),
            "updatedAt": iso(self.updated_at),
        }


class Incident(db.Model):
    __tablename__ = "incidents"

    id = db.Column(db.Integer, primary_key=True)
    incident_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    incident_type = db.Column(db.String(80), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True, default="")
    address = db.Column(db.String(255), nullable=False)
    area = db.Column(db.String(120), nullable=False, default="Central Metro")
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    people_affected = db.Column(db.Integer, nullable=False, default=1)
    severity_level = db.Column(db.String(20), nullable=False, default="Medium")
    severity_score_input = db.Column(db.Float, nullable=False, default=50.0)
    time_sensitivity = db.Column(db.String(20), nullable=False, default="Moderate")
    risk_level = db.Column(db.String(20), nullable=False, default="Medium")
    vulnerability_level = db.Column(db.String(20), nullable=False, default="Moderate")
    required_resource_types = db.Column(db.Text, nullable=False, default='["Ambulance"]')
    required_capacity = db.Column(db.Integer, nullable=False, default=1)
    urgency_score = db.Column(db.Float, nullable=False, default=0.0, index=True)
    priority = db.Column(db.String(20), nullable=False, default="Medium", index=True)
    factor_breakdown_json = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(40), nullable=False, default="Reported", index=True)
    contact_number = db.Column(db.String(32), nullable=True, default="")
    image_filename = db.Column(db.String(200), nullable=True)
    verification_status = db.Column(db.String(32), nullable=False, default="Verified")  # Pending Verification | Verified | Rejected
    rejection_reason = db.Column(db.Text, nullable=True)
    reported_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    assigned_dispatcher_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    reported_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    allocations = db.relationship("Allocation", back_populates="incident", lazy="selectin")

    def get_required_types(self):
        try:
            parsed = json.loads(self.required_resource_types or "[]")
            if isinstance(parsed, list):
                return [str(x) for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
        return [self.required_resource_types] if self.required_resource_types else []

    def get_breakdown(self):
        try:
            return json.loads(self.factor_breakdown_json) if self.factor_breakdown_json else []
        except json.JSONDecodeError:
            return []

    def to_dict(self):
        return {
            "id": self.incident_code,
            "dbId": self.id,
            "title": self.title,
            "incidentType": self.incident_type,
            "description": self.description or "",
            "address": self.address,
            "area": self.area,
            "latitude": round(self.latitude, 6),
            "longitude": round(self.longitude, 6),
            "peopleAffected": self.people_affected,
            "severityLevel": self.severity_level,
            "severityScoreInput": self.severity_score_input,
            "timeSensitivity": self.time_sensitivity,
            "riskLevel": self.risk_level,
            "vulnerabilityLevel": self.vulnerability_level or "Moderate",
            "requiredResourceTypes": self.get_required_types(),
            "requiredCapacity": self.required_capacity,
            "urgencyScore": round(self.urgency_score, 1),
            "priority": self.priority,
            "factorBreakdown": self.get_breakdown(),
            "status": self.status,
            "contactNumber": self.contact_number or "",
            "imageUrl": f"/api/uploads/{self.image_filename}" if self.image_filename else None,
            "verificationStatus": self.verification_status or "Verified",
            "rejectionReason": self.rejection_reason or "",
            "reportedById": self.reported_by_id,
            "assignedDispatcherId": self.assigned_dispatcher_id,
            "reportedAt": iso(self.reported_at),
            "updatedAt": iso(self.updated_at),
        }


class Resource(db.Model):
    __tablename__ = "resources"

    id = db.Column(db.Integer, primary_key=True)
    resource_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    name = db.Column(db.String(140), nullable=False)
    resource_type = db.Column(db.String(80), nullable=False, index=True)
    current_location = db.Column(db.String(255), nullable=False)
    area = db.Column(db.String(120), nullable=False, default="Central Metro")
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    location_source = db.Column(db.String(24), nullable=False, default="Simulated")  # Simulated | Real GPS
    capacity = db.Column(db.Integer, nullable=False, default=1)
    used_capacity = db.Column(db.Integer, nullable=False, default=0)
    availability_status = db.Column(db.String(32), nullable=False, default="Available", index=True)
    current_incident_code = db.Column(db.String(40), nullable=True)
    equipment_notes = db.Column(db.Text, nullable=True, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    allocations = db.relationship("Allocation", back_populates="resource", lazy="selectin")

    @property
    def remaining_capacity(self) -> int:
        return max(0, int(self.capacity or 0) - int(self.used_capacity or 0))

    def to_dict(self):
        return {
            "id": self.resource_code,
            "dbId": self.id,
            "name": self.name,
            "resourceType": self.resource_type,
            "currentLocation": self.current_location,
            "area": self.area,
            "latitude": round(self.latitude, 6),
            "longitude": round(self.longitude, 6),
            "locationSource": self.location_source or "Simulated",
            "capacity": self.capacity,
            "usedCapacity": int(self.used_capacity or 0),
            "remainingCapacity": self.remaining_capacity,
            "availabilityStatus": self.availability_status,
            "currentAssignment": self.current_incident_code,
            "equipmentNotes": self.equipment_notes or "",
            "isActive": self.is_active,
            "createdAt": iso(self.created_at),
            "lastUpdated": iso(self.updated_at),
        }


class Allocation(db.Model):
    __tablename__ = "allocations"

    id = db.Column(db.Integer, primary_key=True)
    allocation_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"), nullable=False, index=True)
    resource_id = db.Column(db.Integer, db.ForeignKey("resources.id"), nullable=True, index=True)
    allocation_type = db.Column(db.String(32), nullable=False, default="Recommendation")
    status = db.Column(db.String(32), nullable=False, default="Pending", index=True)
    distance_km = db.Column(db.Float, nullable=True)
    estimated_travel_min = db.Column(db.Float, nullable=True)
    distance_label = db.Column(db.String(80), nullable=False, default="Straight-line distance (Haversine)")
    incident_urgency_score = db.Column(db.Float, nullable=False, default=0.0)
    incident_priority = db.Column(db.String(20), nullable=False, default="Medium")
    explanation = db.Column(db.Text, nullable=False, default="")
    alternatives_json = db.Column(db.Text, nullable=True, default="[]")
    rejected_alternatives_json = db.Column(db.Text, nullable=True, default="[]")
    previous_resource_code = db.Column(db.String(40), nullable=True)
    reallocation_reason = db.Column(db.Text, nullable=True)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    decision_reason = db.Column(db.Text, nullable=True)
    decided_at = db.Column(db.DateTime, nullable=True)
    is_active_assignment = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    incident = db.relationship("Incident", back_populates="allocations")
    resource = db.relationship("Resource", back_populates="allocations")
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])
    history_entries = db.relationship("AllocationHistory", back_populates="allocation", lazy="selectin")

    def _safe_json_list(self, val):
        try:
            parsed = json.loads(val or "[]")
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []

    def to_dict(self):
        return {
            "id": self.allocation_code,
            "dbId": self.id,
            "incidentId": self.incident.incident_code if self.incident else None,
            "incidentTitle": self.incident.title if self.incident else None,
            "incidentType": self.incident.incident_type if self.incident else None,
            "incidentArea": self.incident.area if self.incident else None,
            "incidentAddress": self.incident.address if self.incident else None,
            "requiredCapacity": self.incident.required_capacity if self.incident else None,
            "requiredResourceTypes": self.incident.get_required_types() if self.incident else [],
            "resourceId": self.resource.resource_code if self.resource else None,
            "resourceName": self.resource.name if self.resource else None,
            "resourceType": self.resource.resource_type if self.resource else None,
            "resourceCapacity": self.resource.capacity if self.resource else None,
            "resourceRemainingCapacity": self.resource.remaining_capacity if self.resource else None,
            "resourceStatus": self.resource.availability_status if self.resource else None,
            "resourceLocationSource": self.resource.location_source if self.resource else None,
            "allocationType": self.allocation_type,
            "status": self.status,
            "distanceKm": round(self.distance_km, 2) if self.distance_km is not None else None,
            "estimatedTravelMin": round(self.estimated_travel_min, 1) if self.estimated_travel_min is not None else None,
            "distanceLabel": self.distance_label,
            "urgencyScore": round(self.incident_urgency_score, 1),
            "priority": self.incident_priority,
            "explanation": self.explanation,
            "alternatives": self._safe_json_list(self.alternatives_json),
            "rejectedAlternatives": self._safe_json_list(self.rejected_alternatives_json),
            "previousResourceId": self.previous_resource_code,
            "reallocationReason": self.reallocation_reason,
            "decidedBy": self.decided_by.name if self.decided_by else None,
            "decidedById": self.decided_by_id,
            "decisionReason": self.decision_reason,
            "decidedAt": iso(self.decided_at),
            "isActiveAssignment": self.is_active_assignment,
            "createdAt": iso(self.created_at),
            "updatedAt": iso(self.updated_at),
        }


class AllocationHistory(db.Model):
    __tablename__ = "allocation_history"

    id = db.Column(db.Integer, primary_key=True)
    allocation_id = db.Column(db.Integer, db.ForeignKey("allocations.id"), nullable=False, index=True)
    incident_code = db.Column(db.String(40), nullable=False, index=True)
    resource_code = db.Column(db.String(40), nullable=True)
    action = db.Column(db.String(40), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    reason = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    allocation = db.relationship("Allocation", back_populates="history_entries")
    actor = db.relationship("User", foreign_keys=[actor_id])

    def to_dict(self):
        return {
            "id": self.id,
            "allocationId": self.allocation.allocation_code if self.allocation else None,
            "incidentId": self.incident_code,
            "resourceId": self.resource_code,
            "action": self.action,
            "actorId": self.actor_id,
            "actorName": self.actor.name if self.actor else "System Algorithm",
            "reason": self.reason or "",
            "createdAt": iso(self.created_at),
        }


class ScoringSetting(db.Model):
    __tablename__ = "scoring_settings"

    id = db.Column(db.Integer, primary_key=True)
    severity_weight = db.Column(db.Float, nullable=False, default=30.0)
    people_weight = db.Column(db.Float, nullable=False, default=25.0)
    time_weight = db.Column(db.Float, nullable=False, default=20.0)
    risk_weight = db.Column(db.Float, nullable=False, default=15.0)
    vulnerability_weight = db.Column(db.Float, nullable=False, default=10.0)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    updated_by = db.relationship("User", foreign_keys=[updated_by_id])

    def to_dict(self):
        v_w = float(self.vulnerability_weight if self.vulnerability_weight is not None else 10.0)
        return {
            "id": self.id,
            "severity": self.severity_weight,
            "peopleAffected": self.people_weight,
            "timeSensitivity": self.time_weight,
            "riskLevel": self.risk_weight,
            "vulnerability": v_w,
            "total": round(
                self.severity_weight + self.people_weight + self.time_weight + self.risk_weight + v_w,
                2,
            ),
            "updatedBy": self.updated_by.name if self.updated_by else "System Default",
            "updatedAt": iso(self.updated_at),
        }


class EmergencyAlert(db.Model):
    __tablename__ = "emergency_alerts"

    id = db.Column(db.Integer, primary_key=True)
    alert_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    level = db.Column(db.String(20), nullable=False, default="High", index=True)  # Critical|High|Medium|Low
    title = db.Column(db.String(180), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    incident_code = db.Column(db.String(40), nullable=True, index=True)
    location = db.Column(db.String(255), nullable=True)
    source = db.Column(db.String(24), nullable=False, default="System")  # System | Simulated | Public Safety
    recipient_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    target_area = db.Column(db.String(120), nullable=True, default="All")
    is_public_safety = db.Column(db.Boolean, nullable=False, default=False, index=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def to_dict(self):
        return {
            "id": self.alert_code,
            "dbId": self.id,
            "level": self.level,
            "title": self.title,
            "reason": self.reason,
            "incidentId": self.incident_code,
            "location": self.location or "All Sectors",
            "source": self.source,
            "recipientUserId": self.recipient_user_id,
            "targetArea": self.target_area or "All",
            "isPublicSafety": bool(self.is_public_safety),
            "isRead": self.is_read,
            "createdAt": iso(self.created_at),
        }


class GpsLocationUpdate(db.Model):
    __tablename__ = "gps_location_updates"

    id = db.Column(db.Integer, primary_key=True)
    resource_id = db.Column(db.Integer, db.ForeignKey("resources.id"), nullable=False, index=True)
    resource_code = db.Column(db.String(40), nullable=False, index=True)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    source = db.Column(db.String(24), nullable=False, default="Simulated")  # Real GPS | Simulated
    speed_kmh = db.Column(db.Float, nullable=True, default=0.0)
    heading = db.Column(db.Float, nullable=True, default=0.0)
    recorded_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "resourceId": self.resource_code,
            "latitude": round(self.latitude, 6),
            "longitude": round(self.longitude, 6),
            "source": self.source,
            "speedKmh": round(float(self.speed_kmh or 0.0), 1),
            "heading": round(float(self.heading or 0.0), 1),
            "recordedAt": iso(self.recorded_at),
        }


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    actor_name = db.Column(db.String(120), nullable=False, default="System")
    actor_role = db.Column(db.String(32), nullable=False, default="system")
    action = db.Column(db.String(80), nullable=False, index=True)
    entity_type = db.Column(db.String(50), nullable=False)
    entity_id = db.Column(db.String(64), nullable=True)
    details = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "actorId": self.actor_id,
            "actorName": self.actor_name,
            "actorRole": self.actor_role,
            "action": self.action,
            "entityType": self.entity_type,
            "entityId": self.entity_id,
            "details": self.details,
            "createdAt": iso(self.created_at),
        }
