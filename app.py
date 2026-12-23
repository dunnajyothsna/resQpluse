"""resQ+ — Multi-Incident Emergency Intelligence and Constraint-Based Resource Allocation System.

Flask + Flask-SocketIO + SQLAlchemy + SQLite backend.
All simulated demonstration records, GPS coordinates, and alerts are clearly labeled
and NOT connected to live emergency services.
"""

import json
import os
import random
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, jsonify, request, send_from_directory, session
from flask_cors import CORS
from flask_socketio import SocketIO
from werkzeug.utils import secure_filename

from allocation import (
    generate_dynamic_reallocation,
    run_greedy_allocation,
    run_what_if_simulation,
)
from auth import (
    generate_token,
    login_required,
    roles_required,
    user_can_access_area,
)
from config import Config
from database import db, init_db
from distance import estimate_travel_minutes, haversine_km, validate_coordinates
from models import (
    Allocation,
    AllocationHistory,
    AuditLog,
    EmergencyAlert,
    GpsLocationUpdate,
    Incident,
    Resource,
    ScoringSetting,
    User,
)
from notifications import create_and_emit_alert
from severity import (
    DEFAULT_WEIGHTS,
    calculate_urgency,
    normalize_weights,
    validate_weights,
)

VALID_INCIDENT_TYPES = {
    "Fire accident",
    "Road accident",
    "Flood",
    "Medical emergency",
    "Building collapse",
    "Natural disaster",
    "Other",
}
VALID_SEVERITY_LEVELS = {"Low", "Medium", "High", "Critical"}
VALID_TIME_SENSITIVITY = {"Low", "Moderate", "Medium", "High", "Immediate", "Critical"}
VALID_RISK_LEVELS = {"Low", "Medium", "High", "Critical"}
VALID_VULNERABILITY = {"Low", "Moderate", "Medium", "High", "Critical"}
SEVERITY_ORDER = {"Low": 1, "Medium": 2, "High": 3, "Critical": 4}
VALID_INCIDENT_STATUSES = {
    "Reported",
    "Under Assessment",
    "Awaiting Allocation",
    "Allocation Recommended",
    "Approved",
    "Dispatched",
    "Resolved",
}
VALID_RESOURCE_TYPES = {
    "Ambulance",
    "Fire engine",
    "Medical team",
    "Rescue team",
    "Disaster response team",
    "Police support",
}
VALID_RESOURCE_STATUSES = {
    "Available",
    "Allocated",
    "En Route",
    "Busy",
    "Unavailable",
    "Maintenance",
}

UPLOAD_DIR = Path(__file__).resolve().parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_DIGITS_RE = re.compile(r"^\+?[\d\s\-()]{10,20}$")

socketio = SocketIO(async_mode="threading")


def validate_password_strength(password: str):
    if not password or len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return False, "Password must include at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return False, "Password must include at least one lowercase letter."
    if not re.search(r"\d", password):
        return False, "Password must include at least one number."
    if not re.search(r"[^A-Za-z0-9]", password):
        return False, "Password must include at least one special character."
    return True, "OK"


def validate_phone(phone: str) -> bool:
    if not phone or not PHONE_DIGITS_RE.match(phone.strip()):
        return False
    digits = re.sub(r"\D", "", phone)
    return 10 <= len(digits) <= 15


def get_active_weights() -> dict:
    setting = ScoringSetting.query.order_by(ScoringSetting.id.asc()).first()
    if not setting:
        setting = ScoringSetting(
            severity_weight=DEFAULT_WEIGHTS["severity"],
            people_weight=DEFAULT_WEIGHTS["peopleAffected"],
            time_weight=DEFAULT_WEIGHTS["timeSensitivity"],
            risk_weight=DEFAULT_WEIGHTS["riskLevel"],
            vulnerability_weight=DEFAULT_WEIGHTS["vulnerability"],
        )
        db.session.add(setting)
        db.session.commit()
    return {
        "severity": setting.severity_weight,
        "peopleAffected": setting.people_weight,
        "timeSensitivity": setting.time_weight,
        "riskLevel": setting.risk_weight,
        "vulnerability": float(setting.vulnerability_weight if setting.vulnerability_weight is not None else 10.0),
    }


def log_audit(action: str, entity_type: str, entity_id: str, details: str, actor: User = None):
    if actor is None and hasattr(g, "current_user"):
        actor = g.current_user
    db.session.add(
        AuditLog(
            actor_id=actor.id if actor else None,
            actor_name=actor.name if actor else "System",
            actor_role=actor.role if actor else "system",
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
            details=details,
        )
    )


def emit_alert(
    level: str,
    title: str,
    reason: str,
    incident_code: str = None,
    location: str = None,
    source: str = "System",
    recipient_user_id: int = None,
    target_area: str = "All",
    is_public_safety: bool = False,
):
    """Persist an EmergencyAlert in SQLite and broadcast in real time via Socket.IO."""
    return create_and_emit_alert(
        socketio,
        level=level,
        title=title,
        reason=reason,
        incident_code=incident_code,
        location=location,
        source=source,
        recipient_user_id=recipient_user_id,
        target_area=target_area,
        is_public_safety=is_public_safety,
    )


def emit_data_updated(topic: str = "all"):
    try:
        socketio.emit("data_updated", {"topic": topic, "timestamp": datetime.now(timezone.utc).isoformat()})
    except Exception:
        pass


def generate_code(prefix: str, model_cls, col_name: str) -> str:
    count = model_cls.query.count() + 1
    while True:
        code = f"{prefix}-{count:03d}"
        exists = model_cls.query.filter(getattr(model_cls, col_name) == code).first()
        if not exists:
            return code
        count += 1


def create_app(config_class=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)

    CORS(
        app,
        resources={r"/api/*": {"origins": app.config["CORS_ORIGINS"]}},
        supports_credentials=True,
    )
    socketio.init_app(app, cors_allowed_origins=app.config["CORS_ORIGINS"])
    init_db(app)

    # Ensure default 5-factor scoring weights row exists on startup
    with app.app_context():
        if ScoringSetting.query.first() is None:
            db.session.add(
                ScoringSetting(
                    severity_weight=DEFAULT_WEIGHTS["severity"],
                    people_weight=DEFAULT_WEIGHTS["peopleAffected"],
                    time_weight=DEFAULT_WEIGHTS["timeSensitivity"],
                    risk_weight=DEFAULT_WEIGHTS["riskLevel"],
                    vulnerability_weight=DEFAULT_WEIGHTS["vulnerability"],
                )
            )
            db.session.commit()

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------
    @app.errorhandler(404)
    def handle_404(_err):
        return jsonify({"error": "Requested resource not found."}), 404

    @app.errorhandler(500)
    def handle_500(err):
        db.session.rollback()
        app.logger.exception("Unhandled server error: %s", err)
        return jsonify({"error": "Internal server error. Check backend terminal logs for details."}), 500

    @app.errorhandler(Exception)
    def handle_unexpected_exception(err):
        from werkzeug.exceptions import HTTPException
        if isinstance(err, HTTPException):
            return jsonify({"error": err.description or err.name}), err.code
        db.session.rollback()
        app.logger.exception("Unhandled exception: %s", err)
        return jsonify({"error": "An unexpected server error occurred. Please check backend terminal logs."}), 500

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------
    @app.route("/api/health", methods=["GET"])
    def health():
        return jsonify(
            {
                "status": "ok",
                "service": "resQ+ Backend API (Socket.IO Enabled)",
                "database": "sqlite",
                "simulatedDataNotice": "Demonstration prototype — not connected to live emergency services.",
            }
        )

    # ------------------------------------------------------------------
    # Authentication & Registration
    # ------------------------------------------------------------------
    @app.route("/api/auth/setup-status", methods=["GET"])
    def setup_status():
        return jsonify({"adminInitialized": User.query.filter_by(role="admin").first() is not None})

    @app.route("/api/auth/setup-admin", methods=["POST"])
    def setup_admin():
        if User.query.filter_by(role="admin").first() is not None:
            return jsonify({"error": "Initial administrator already exists. Public admin registration is disabled."}), 403
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        if not name or not email or len(password) < 8:
            return jsonify({"error": "Name, valid email, and password (minimum 8 characters) are required."}), 400
        admin = User(
            user_code="ADM-001",
            name=name,
            email=email,
            role="admin",
            department="Central Administration",
            operational_area="All",
            badge_id="RESQ-ADMIN",
            shift="Command Oversight",
            is_active=True,
            can_approve=True,
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.flush()
        log_audit("ADMIN_BOOTSTRAPPED", "user", admin.user_code, f"Initial admin {admin.email} created.", admin)
        db.session.commit()
        session["user_id"] = admin.id
        return jsonify({"token": generate_token(admin), "user": admin.to_dict()}), 201

    @app.route("/api/auth/register", methods=["POST"])
    def register_citizen():
        """Public self-registration strictly limited to Citizen accounts."""
        data = request.get_json(silent=True) or {}
        full_name = (data.get("name") or data.get("fullName") or "").strip()
        email = (data.get("email") or "").strip().lower()
        phone = (data.get("phone") or data.get("mobile") or "").strip()
        address = (data.get("address") or "").strip()
        district = (data.get("district") or "").strip()
        city = (data.get("city") or "").strip()
        emergency_contact = (data.get("emergencyContact") or "").strip()
        password = data.get("password") or ""
        confirm_password = data.get("confirmPassword") or ""
        terms_accepted = bool(data.get("termsAccepted", True))
        requested_role = (data.get("role") or "citizen").strip().lower()

        if requested_role != "citizen":
            return (
                jsonify(
                    {
                        "error": (
                            "Public registration is available only for Citizen accounts. "
                            "Administrator and Dispatcher accounts must be created by an authorized administrator."
                        )
                    }
                ),
                403,
            )

        if not full_name:
            return jsonify({"error": "Full name is required."}), 400
        if not email or not EMAIL_RE.match(email):
            return jsonify({"error": "Please enter a valid email address."}), 400
        if not validate_phone(phone):
            return jsonify({"error": "Please enter a valid mobile number (10-15 digits)."}), 400
        if emergency_contact and not validate_phone(emergency_contact):
            return jsonify({"error": "Please enter a valid emergency contact number (10-15 digits)."}), 400
        if not terms_accepted:
            return jsonify({"error": "You must accept the terms and conditions to register."}), 400

        pw_ok, pw_msg = validate_password_strength(password)
        if not pw_ok:
            return jsonify({"error": pw_msg}), 400
        if password != confirm_password:
            return jsonify({"error": "Password and confirm password do not match."}), 400

        if User.query.filter_by(email=email).first():
            return jsonify({"error": "An account with this email address already exists."}), 409
        if User.query.filter_by(phone=phone).first():
            return jsonify({"error": "An account with this mobile number already exists."}), 409

        user_code = generate_code("CIT", User, "user_code")
        new_user = User(
            user_code=user_code,
            name=full_name,
            email=email,
            phone=phone,
            address=address,
            district=district,
            city=city,
            emergency_contact=emergency_contact,
            terms_accepted=True,
            department="Citizen",
            role="citizen",
            operational_area=district or city or "All",
            badge_id=user_code,
            shift="Resident",
            is_active=True,
            can_approve=False,
        )
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.flush()
        log_audit("CITIZEN_REGISTERED", "user", new_user.user_code, f"Registered Citizen {new_user.email}.", new_user)
        db.session.commit()

        emit_alert(
            level="Low",
            title=f"Welcome to ResQ+, {new_user.name}!",
            reason="Your citizen account is active. You can submit emergency reports and track updates here.",
            location=city or district or "All Sectors",
            source="System",
            recipient_user_id=new_user.id,
        )
        return jsonify({"message": "Citizen account registered successfully. You can now sign in.", "user": new_user.to_dict()}), 201

    @app.route("/api/auth/login", methods=["POST"])
    def login():
        data = request.get_json(silent=True) or {}
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        expected_portal = (data.get("portal") or "").strip().lower()

        if not email or not password:
            return jsonify({"error": "Email and password are required."}), 400

        user = User.query.filter_by(email=email).first()
        if not user or not user.check_password(password):
            return jsonify({"error": "Invalid email or password."}), 401
        if not user.is_active:
            return jsonify({"error": "Account is deactivated. Contact the system administrator."}), 403
        if expected_portal == "admin" and user.role != "admin":
            return jsonify({"error": "This portal is restricted to System Administrators."}), 403
        if expected_portal in ("dispatcher", "citizen", "user") and user.role == "admin":
            return jsonify({"error": "Please sign in through the Administrator Login portal."}), 403

        session.clear()
        session["user_id"] = user.id
        if data.get("rememberMe"):
            session.permanent = True

        token = generate_token(user)
        log_audit("USER_LOGIN", "user", user.user_code, f"Signed in via {expected_portal or user.role} portal.", user)
        db.session.commit()
        return jsonify({"token": token, "user": user.to_dict()})

    @app.route("/api/auth/logout", methods=["POST"])
    def logout():
        session.clear()
        return jsonify({"message": "Signed out successfully."})

    @app.route("/api/auth/me", methods=["GET"])
    @login_required
    def me():
        return jsonify({"user": g.current_user.to_dict()})

    @app.route("/api/auth/forgot-password", methods=["POST"])
    def forgot_password():
        data = request.get_json(silent=True) or {}
        email = (data.get("email") or "").strip().lower()
        if not email:
            return jsonify({"error": "Email is required."}), 400
        log_audit("PASSWORD_RESET_REQUESTED", "user", email, "Password reset requested via portal.")
        db.session.commit()
        return jsonify({"message": "If an active account matches this email, your administrator has been notified."})

    @app.route("/api/auth/profile", methods=["PUT"])
    @login_required
    def update_profile():
        data = request.get_json(silent=True) or {}
        user = g.current_user
        if "name" in data and str(data["name"]).strip():
            user.name = str(data["name"]).strip()
        if "phone" in data:
            phone_val = str(data["phone"] or "").strip()
            if phone_val and not validate_phone(phone_val):
                return jsonify({"error": "Please enter a valid phone number (10-15 digits)."}), 400
            user.phone = phone_val
        if "department" in data and str(data["department"]).strip():
            user.department = str(data["department"]).strip()
        if "address" in data:
            user.address = str(data["address"] or "").strip()
        if "district" in data:
            user.district = str(data["district"] or "").strip()
        if "city" in data:
            user.city = str(data["city"] or "").strip()
        if "emergencyContact" in data:
            ec = str(data["emergencyContact"] or "").strip()
            if ec and not validate_phone(ec):
                return jsonify({"error": "Please enter a valid emergency contact number (10-15 digits)."}), 400
            user.emergency_contact = ec
        if "shift" in data and str(data["shift"]).strip():
            user.shift = str(data["shift"]).strip()
        if data.get("newPassword"):
            if not user.check_password(str(data.get("currentPassword") or "")):
                return jsonify({"error": "Current password is incorrect."}), 400
            pw_ok, pw_msg = validate_password_strength(str(data["newPassword"]))
            if not pw_ok:
                return jsonify({"error": pw_msg}), 400
            user.set_password(str(data["newPassword"]))
        log_audit("PROFILE_UPDATED", "user", user.user_code, "Updated own profile details.")
        db.session.commit()
        return jsonify({"user": user.to_dict()})

    # ------------------------------------------------------------------
    # Scoring Utility (5-Factor)
    # ------------------------------------------------------------------
    @app.route("/api/calculate-urgency", methods=["POST"])
    @login_required
    def api_calculate_urgency():
        data = request.get_json(silent=True) or {}
        weights = data.get("weights") or get_active_weights()
        try:
            result = calculate_urgency(
                severity_level=data.get("severityLevel", "Medium"),
                people_affected=int(data.get("peopleAffected", 1)),
                time_sensitivity=data.get("timeSensitivity", "Moderate"),
                risk_level=data.get("riskLevel", "Medium"),
                vulnerability_level=data.get("vulnerabilityLevel", "Moderate"),
                weights=weights,
                severity_score_input=data.get("severityScoreInput"),
            )
            return jsonify(result)
        except (ValueError, TypeError) as exc:
            return jsonify({"error": str(exc)}), 400

    # ------------------------------------------------------------------
    # Citizen Portal Endpoints (Strict Ownership Enforcement)
    # ------------------------------------------------------------------
    @app.route("/api/uploads/<path:filename>", methods=["GET"])
    @login_required
    def serve_upload(filename):
        safe = secure_filename(filename)
        return send_from_directory(UPLOAD_DIR, safe)

    @app.route("/api/citizen/dashboard", methods=["GET"])
    @login_required
    def citizen_dashboard():
        user = g.current_user
        my_reports = (
            Incident.query.filter_by(reported_by_id=user.id)
            .order_by(Incident.reported_at.desc())
            .all()
        )
        unread_notifs = (
            EmergencyAlert.query.filter(
                EmergencyAlert.is_read == False,  # noqa: E712
                db.or_(
                    EmergencyAlert.recipient_user_id == user.id,
                    EmergencyAlert.is_public_safety == True,  # noqa: E712
                ),
            ).count()
        )
        return jsonify(
            {
                "stats": {
                    "totalReports": len(my_reports),
                    "pendingReports": sum(1 for r in my_reports if r.verification_status == "Pending Verification" or r.status in ("Reported", "Awaiting Allocation")),
                    "verifiedReports": sum(1 for r in my_reports if r.verification_status == "Verified" and r.status != "Resolved"),
                    "resolvedReports": sum(1 for r in my_reports if r.status == "Resolved"),
                    "unreadNotifications": unread_notifs,
                },
                "recentReports": [r.to_dict() for r in my_reports[:5]],
            }
        )

    @app.route("/api/citizen/reports", methods=["GET"])
    @login_required
    def citizen_list_reports():
        user = g.current_user
        rows = (
            Incident.query.filter_by(reported_by_id=user.id)
            .order_by(Incident.reported_at.desc())
            .all()
        )
        enriched = []
        for inc in rows:
            d = inc.to_dict()
            active = next((a for a in inc.allocations if a.is_active_assignment), None)
            d["assignedTeam"] = active.resource.name if (active and active.resource) else None
            d["assignedTeamStatus"] = active.resource.availability_status if (active and active.resource) else None
            enriched.append(d)
        return jsonify({"reports": enriched})

    @app.route("/api/citizen/reports", methods=["POST"])
    @login_required
    def citizen_submit_report():
        user = g.current_user
        if request.content_type and "multipart/form-data" in request.content_type:
            data = request.form
            image_file = request.files.get("image")
        else:
            data = request.get_json(silent=True) or {}
            image_file = None

        raw_type = (data.get("incidentType") or data.get("emergencyType") or "Other").strip()
        type_map = {
            "Medical Emergency": "Medical emergency",
            "Fire Accident": "Fire accident",
            "Road Accident": "Road accident",
            "Natural Disaster": "Natural disaster",
            "Other Emergency": "Other",
        }
        inc_type = type_map.get(raw_type, raw_type)
        if inc_type not in VALID_INCIDENT_TYPES:
            inc_type = "Other"

        req_type_default = {
            "Medical emergency": ["Ambulance"],
            "Fire accident": ["Fire engine"],
            "Road accident": ["Ambulance"],
            "Flood": ["Rescue team"],
            "Building collapse": ["Rescue team"],
            "Natural disaster": ["Disaster response team"],
        }.get(inc_type, ["Police support"])

        description = (data.get("description") or "").strip()
        address = (data.get("address") or data.get("location") or "").strip()
        area = (data.get("area") or user.district or user.city or "Central Metro").strip()
        severity_level = (data.get("severityLevel") or "High").strip()
        if severity_level not in VALID_SEVERITY_LEVELS:
            severity_level = "High"
        contact_number = (data.get("contactNumber") or user.phone or "").strip()
        title = (data.get("title") or f"{raw_type} — {address[:40]}").strip()

        if not address or not description:
            return jsonify({"error": "Incident location and description are required."}), 400

        try:
            people = max(1, int(data.get("peopleAffected") or 1))
            lat = float(data.get("latitude") or 12.9716)
            lon = float(data.get("longitude") or 77.5946)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid numeric values for affected people or coordinates."}), 400

        saved_image = None
        if image_file and image_file.filename:
            ext = Path(image_file.filename).suffix.lower()
            if ext not in ALLOWED_IMAGE_EXT:
                return jsonify({"error": "Only PNG, JPG, JPEG, or WEBP images are allowed."}), 400
            saved_image = f"{uuid.uuid4().hex}{ext}"
            image_file.save(UPLOAD_DIR / saved_image)

        score_res = calculate_urgency(
            severity_level=severity_level,
            people_affected=people,
            time_sensitivity="Immediate" if severity_level == "Critical" else "High",
            risk_level=severity_level,
            vulnerability_level="High" if severity_level in ("Critical", "High") else "Moderate",
            weights=get_active_weights(),
        )

        inc_code = generate_code("INC-2026", Incident, "incident_code")
        inc = Incident(
            incident_code=inc_code,
            title=title,
            incident_type=inc_type,
            description=description,
            address=address,
            area=area,
            latitude=lat,
            longitude=lon,
            people_affected=people,
            severity_level=severity_level,
            severity_score_input=score_res["breakdown"][0]["normalizedScore"],
            time_sensitivity="Immediate" if severity_level == "Critical" else "High",
            risk_level=severity_level,
            vulnerability_level="High" if severity_level in ("Critical", "High") else "Moderate",
            required_resource_types=json.dumps(req_type_default),
            required_capacity=min(10, max(2, people)),
            urgency_score=score_res["urgencyScore"],
            priority=score_res["priority"],
            factor_breakdown_json=json.dumps(score_res["breakdown"]),
            status="Reported",
            contact_number=contact_number,
            image_filename=saved_image,
            verification_status="Pending Verification",
            reported_by_id=user.id,
        )
        db.session.add(inc)
        db.session.flush()
        log_audit("CITIZEN_REPORT_SUBMITTED", "incident", inc.incident_code, f"Submitted by {user.name} ({user.user_code}).", user)
        db.session.commit()

        # Notify owning citizen (confirmation)
        emit_alert(
            level="Low",
            title=f"Report Submitted: {inc.incident_code}",
            reason=f"Your {raw_type} report at {address} has been received and is pending verification.",
            incident_code=inc.incident_code,
            location=address,
            source="System",
            recipient_user_id=user.id,
        )
        # Notify command center / admins in real time
        emit_alert(
            level=inc.priority,
            title=f"New Citizen Report: {inc.incident_code}",
            reason=f"{user.name} reported {raw_type} affecting {people} person(s) (Pending Verification).",
            incident_code=inc.incident_code,
            location=f"{area} — {address}",
            source="System",
            recipient_user_id=None,
        )
        emit_data_updated("incidents")
        return jsonify({"report": inc.to_dict(), "referenceNumber": inc.incident_code}), 201

    # ------------------------------------------------------------------
    # Admin / Dispatcher Verification & Rejection of Citizen Reports
    # ------------------------------------------------------------------
    @app.route("/api/incidents/<string:inc_code>/verify", methods=["POST"])
    @roles_required("admin", "dispatcher")
    def verify_incident_report(inc_code):
        inc = Incident.query.filter_by(incident_code=inc_code).first()
        if not inc:
            return jsonify({"error": "Incident not found."}), 404
        inc.verification_status = "Verified"
        if inc.status == "Reported":
            inc.status = "Awaiting Allocation"
        log_audit("REPORT_VERIFIED", "incident", inc.incident_code, f"Verified by {g.current_user.name}.")
        db.session.commit()

        realloc = generate_dynamic_reallocation(f"Report {inc.incident_code} verified", actor_id=g.current_user.id)
        if inc.reported_by_id:
            emit_alert(
                level="Medium",
                title=f"Report Verified: {inc.incident_code}",
                reason="Your emergency report has been verified by the ResQ+ Command Center. Response allocation is underway.",
                incident_code=inc.incident_code,
                location=inc.address,
                source="System",
                recipient_user_id=inc.reported_by_id,
            )
        emit_data_updated("incidents")
        return jsonify({"incident": inc.to_dict(), "reallocation": realloc})

    @app.route("/api/incidents/<string:inc_code>/reject-report", methods=["POST"])
    @roles_required("admin", "dispatcher")
    def reject_incident_report(inc_code):
        inc = Incident.query.filter_by(incident_code=inc_code).first()
        if not inc:
            return jsonify({"error": "Incident not found."}), 404
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Report could not be verified.").strip()
        inc.verification_status = "Rejected"
        inc.rejection_reason = reason
        inc.status = "Resolved"
        log_audit("REPORT_REJECTED", "incident", inc.incident_code, f"Rejected by {g.current_user.name}: {reason}")
        db.session.commit()

        if inc.reported_by_id:
            emit_alert(
                level="Low",
                title=f"Report Update: {inc.incident_code}",
                reason=f"Your report was closed as unverified. Reason: {reason}",
                incident_code=inc.incident_code,
                location=inc.address,
                source="System",
                recipient_user_id=inc.reported_by_id,
            )
        emit_data_updated("incidents")
        return jsonify({"incident": inc.to_dict()})

    # ------------------------------------------------------------------
    # Incidents CRUD & Dynamic Recalculation + Real-Time Alerts
    # ------------------------------------------------------------------
    @app.route("/api/incidents", methods=["GET"])
    @login_required
    def list_incidents():
        user = g.current_user
        query = Incident.query
        if user.role == "citizen":
            query = query.filter_by(reported_by_id=user.id)
        elif user.role != "admin":
            area = (user.operational_area or "").strip()
            if area and area.lower() not in ("all", "*"):
                query = query.filter(db.func.lower(Incident.area) == area.lower())

        inc_type = request.args.get("type")
        priority = request.args.get("priority")
        status = request.args.get("status")
        search = (request.args.get("search") or "").strip().lower()

        if inc_type and inc_type != "ALL":
            query = query.filter_by(incident_type=inc_type)
        if priority and priority != "ALL":
            query = query.filter_by(priority=priority)
        if status and status != "ALL":
            query = query.filter_by(status=status)

        items = query.order_by(Incident.urgency_score.desc(), Incident.reported_at.desc()).all()
        if search:
            items = [
                i
                for i in items
                if search in i.incident_code.lower()
                or search in i.title.lower()
                or search in i.address.lower()
                or search in i.incident_type.lower()
                or search in i.area.lower()
            ]
        return jsonify({"incidents": [i.to_dict() for i in items]})

    @app.route("/api/incidents/<string:inc_code>", methods=["GET"])
    @login_required
    def get_incident(inc_code):
        inc = Incident.query.filter_by(incident_code=inc_code).first()
        if not inc:
            return jsonify({"error": "Incident not found."}), 404
        if not user_can_access_area(g.current_user, inc.area):
            return jsonify({"error": "Access denied for this operational area."}), 403
        return jsonify({"incident": inc.to_dict()})

    @app.route("/api/incidents", methods=["POST"])
    @login_required
    def create_incident():
        data = request.get_json(silent=True) or {}
        title = (data.get("title") or "").strip()
        inc_type = (data.get("incidentType") or "Other").strip()
        address = (data.get("address") or "").strip()
        area = (data.get("area") or "Central Metro").strip()
        severity_level = (data.get("severityLevel") or "Medium").strip()
        time_sensitivity = (data.get("timeSensitivity") or "Moderate").strip()
        risk_level = (data.get("riskLevel") or "Medium").strip()
        vulnerability_level = (data.get("vulnerabilityLevel") or "Moderate").strip()

        if not title or not address:
            return jsonify({"error": "Incident title and address are required."}), 400
        if inc_type not in VALID_INCIDENT_TYPES:
            return jsonify({"error": f"Invalid incident type: {inc_type}"}), 400
        if severity_level not in VALID_SEVERITY_LEVELS:
            return jsonify({"error": f"Invalid severity level: {severity_level}"}), 400
        if risk_level not in VALID_RISK_LEVELS:
            return jsonify({"error": f"Invalid risk level: {risk_level}"}), 400
        if time_sensitivity not in VALID_TIME_SENSITIVITY:
            return jsonify({"error": f"Invalid time sensitivity: {time_sensitivity}"}), 400
        if vulnerability_level not in VALID_VULNERABILITY:
            vulnerability_level = "Moderate"

        try:
            lat = float(data.get("latitude"))
            lon = float(data.get("longitude"))
            people = int(data.get("peopleAffected", 1))
            req_cap = int(data.get("requiredCapacity", 1))
        except (TypeError, ValueError):
            return jsonify({"error": "Latitude, longitude, casualties, and capacity must be numeric."}), 400

        if not validate_coordinates(lat, lon) or people < 0 or req_cap < 1:
            return jsonify({"error": "Valid coordinates, casualties >= 0, and capacity >= 1 required."}), 400

        req_types = data.get("requiredResourceTypes")
        if isinstance(req_types, str):
            req_types = [req_types]
        if not isinstance(req_types, list) or not req_types:
            req_types = ["Ambulance"]

        score_res = calculate_urgency(
            severity_level=severity_level,
            people_affected=people,
            time_sensitivity=time_sensitivity,
            risk_level=risk_level,
            vulnerability_level=vulnerability_level,
            weights=get_active_weights(),
            severity_score_input=data.get("severityScoreInput"),
        )

        inc_code = generate_code("INC-2026", Incident, "incident_code")
        inc = Incident(
            incident_code=inc_code,
            title=title,
            incident_type=inc_type,
            description=(data.get("description") or "").strip(),
            address=address,
            area=area,
            latitude=lat,
            longitude=lon,
            people_affected=people,
            severity_level=severity_level,
            severity_score_input=score_res["breakdown"][0]["normalizedScore"],
            time_sensitivity=time_sensitivity,
            risk_level=risk_level,
            vulnerability_level=vulnerability_level,
            required_resource_types=json.dumps(req_types),
            required_capacity=req_cap,
            urgency_score=score_res["urgencyScore"],
            priority=score_res["priority"],
            factor_breakdown_json=json.dumps(score_res["breakdown"]),
            status="Awaiting Allocation",
            reported_by_id=g.current_user.id,
            assigned_dispatcher_id=g.current_user.id if g.current_user.role == "dispatcher" else None,
        )
        db.session.add(inc)
        db.session.flush()
        log_audit("INCIDENT_CREATED", "incident", inc.incident_code, f"Registered {inc.priority} {inc.incident_type} (score {inc.urgency_score}).")
        db.session.commit()

        # Always trigger dynamic recalculation when a new incident arrives
        reallocation_info = generate_dynamic_reallocation(
            f"New incident {inc.incident_code} ({inc.priority}) registered",
            actor_id=g.current_user.id,
        )

        # Emit real-time alert for High or Critical incidents
        if inc.priority in ("Critical", "High"):
            emit_alert(
                level=inc.priority,
                title=f"New {inc.priority} Incident: {inc.title}",
                reason=f"Registered with urgency score {inc.urgency_score}/100 affecting {inc.people_affected} people.",
                incident_code=inc.incident_code,
                location=f"{inc.area} — {inc.address}",
                source="System",
            )
        emit_data_updated("incidents")
        return jsonify({"incident": inc.to_dict(), "reallocation": reallocation_info}), 201

    @app.route("/api/incidents/<string:inc_code>", methods=["PUT"])
    @login_required
    def update_incident(inc_code):
        inc = Incident.query.filter_by(incident_code=inc_code).first()
        if not inc:
            return jsonify({"error": "Incident not found."}), 404
        if not user_can_access_area(g.current_user, inc.area):
            return jsonify({"error": "Access denied for this operational area."}), 403

        data = request.get_json(silent=True) or {}
        prev_severity = inc.severity_level
        prev_status = inc.status

        if "title" in data and str(data["title"]).strip():
            inc.title = str(data["title"]).strip()
        if "description" in data:
            inc.description = str(data["description"] or "").strip()
        if "address" in data and str(data["address"]).strip():
            inc.address = str(data["address"]).strip()
        if "area" in data and str(data["area"]).strip():
            inc.area = str(data["area"]).strip()
        if "incidentType" in data and data["incidentType"] in VALID_INCIDENT_TYPES:
            inc.incident_type = data["incidentType"]
        if "latitude" in data and "longitude" in data:
            lat, lon = float(data["latitude"]), float(data["longitude"])
            if not validate_coordinates(lat, lon):
                return jsonify({"error": "Invalid coordinates."}), 400
            inc.latitude, inc.longitude = lat, lon
        if "peopleAffected" in data:
            inc.people_affected = max(0, int(data["peopleAffected"]))
        if "severityLevel" in data and data["severityLevel"] in VALID_SEVERITY_LEVELS:
            inc.severity_level = data["severityLevel"]
        if "timeSensitivity" in data and data["timeSensitivity"] in VALID_TIME_SENSITIVITY:
            inc.time_sensitivity = data["timeSensitivity"]
        if "riskLevel" in data and data["riskLevel"] in VALID_RISK_LEVELS:
            inc.risk_level = data["riskLevel"]
        if "vulnerabilityLevel" in data and data["vulnerabilityLevel"] in VALID_VULNERABILITY:
            inc.vulnerability_level = data["vulnerabilityLevel"]
        if "requiredResourceTypes" in data and isinstance(data["requiredResourceTypes"], list):
            inc.required_resource_types = json.dumps(data["requiredResourceTypes"])
        if "requiredCapacity" in data:
            inc.required_capacity = max(1, int(data["requiredCapacity"]))
        if "status" in data and data["status"] in VALID_INCIDENT_STATUSES:
            inc.status = data["status"]

        score_res = calculate_urgency(
            severity_level=inc.severity_level,
            people_affected=inc.people_affected,
            time_sensitivity=inc.time_sensitivity,
            risk_level=inc.risk_level,
            vulnerability_level=inc.vulnerability_level or "Moderate",
            weights=get_active_weights(),
            severity_score_input=data.get("severityScoreInput"),
        )
        inc.urgency_score = score_res["urgencyScore"]
        inc.priority = score_res["priority"]
        inc.severity_score_input = score_res["breakdown"][0]["normalizedScore"]
        inc.factor_breakdown_json = json.dumps(score_res["breakdown"])

        trigger_realloc = None
        if inc.status == "Resolved" and prev_status != "Resolved":
            active_allocs = Allocation.query.filter_by(incident_id=inc.id, is_active_assignment=True).all()
            for alloc in active_allocs:
                alloc.is_active_assignment = False
                if alloc.resource:
                    alloc.resource.used_capacity = max(0, int(alloc.resource.used_capacity or 0) - int(inc.required_capacity or 1))
                    if alloc.resource.used_capacity == 0:
                        alloc.resource.availability_status = "Available"
                        alloc.resource.current_incident_code = None
                    db.session.add(
                        AllocationHistory(
                            allocation_id=alloc.id,
                            incident_code=inc.incident_code,
                            resource_code=alloc.resource.resource_code,
                            action="RELEASED",
                            actor_id=g.current_user.id,
                            reason=f"Incident {inc.incident_code} resolved; resource capacity released.",
                        )
                    )
            trigger_realloc = f"Incident {inc.incident_code} resolved and units released"
        elif inc.severity_level != prev_severity:
            trigger_realloc = f"Severity changed for {inc.incident_code} ({prev_severity} -> {inc.severity_level})"
        else:
            trigger_realloc = f"Conditions updated for {inc.incident_code}"

        log_audit("INCIDENT_UPDATED", "incident", inc.incident_code, f"Updated incident (status={inc.status}, urgency={inc.urgency_score}).")
        db.session.commit()

        # Real-time alert when severity increases
        if SEVERITY_ORDER.get(inc.severity_level, 0) > SEVERITY_ORDER.get(prev_severity, 0):
            emit_alert(
                level="Critical" if inc.severity_level == "Critical" else "High",
                title=f"Severity Escalated: {inc.incident_code}",
                reason=f"Severity escalated from {prev_severity} to {inc.severity_level} (new urgency {inc.urgency_score}/100).",
                incident_code=inc.incident_code,
                location=f"{inc.area} — {inc.address}",
                source="System",
            )

        reallocation_info = None
        if trigger_realloc:
            reallocation_info = generate_dynamic_reallocation(trigger_realloc, actor_id=g.current_user.id)

        emit_data_updated("incidents")
        return jsonify({"incident": inc.to_dict(), "reallocation": reallocation_info})

    @app.route("/api/incidents/<string:inc_code>/history", methods=["GET"])
    @login_required
    def incident_history(inc_code):
        inc = Incident.query.filter_by(incident_code=inc_code).first()
        if not inc:
            return jsonify({"error": "Incident not found."}), 404
        if not user_can_access_area(g.current_user, inc.area):
            return jsonify({"error": "Access denied."}), 403
        history = AllocationHistory.query.filter_by(incident_code=inc_code).order_by(AllocationHistory.created_at.desc()).all()
        return jsonify({"history": [h.to_dict() for h in history]})

    # ------------------------------------------------------------------
    # Resources CRUD & Dynamic Recalculation + Alerts
    # ------------------------------------------------------------------
    @app.route("/api/resources", methods=["GET"])
    @login_required
    def list_resources():
        user = g.current_user
        query = Resource.query.filter_by(is_active=True)
        if user.role != "admin":
            area = (user.operational_area or "").strip()
            if area and area.lower() not in ("all", "*"):
                query = query.filter(db.func.lower(Resource.area) == area.lower())
        res_type = request.args.get("type")
        status = request.args.get("status")
        if res_type and res_type != "ALL":
            query = query.filter_by(resource_type=res_type)
        if status and status != "ALL":
            query = query.filter_by(availability_status=status)
        return jsonify({"resources": [r.to_dict() for r in query.order_by(Resource.resource_code.asc()).all()]})

    @app.route("/api/resources", methods=["POST"])
    @roles_required("admin")
    def create_resource():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        res_type = (data.get("resourceType") or "").strip()
        location = (data.get("currentLocation") or "").strip()
        area = (data.get("area") or "Central Metro").strip()
        status = (data.get("availabilityStatus") or "Available").strip()
        if not name or not location:
            return jsonify({"error": "Resource name and current location are required."}), 400
        if res_type not in VALID_RESOURCE_TYPES:
            return jsonify({"error": f"Invalid resource type: {res_type}"}), 400
        if status not in VALID_RESOURCE_STATUSES:
            return jsonify({"error": f"Invalid status: {status}"}), 400
        try:
            lat = float(data.get("latitude"))
            lon = float(data.get("longitude"))
            cap = int(data.get("capacity", 1))
        except (TypeError, ValueError):
            return jsonify({"error": "Latitude, longitude, and capacity must be numeric."}), 400
        if not validate_coordinates(lat, lon) or cap < 1:
            return jsonify({"error": "Valid coordinates and capacity >= 1 required."}), 400

        custom_code = (data.get("id") or "").strip().upper()
        res_code = custom_code if (custom_code and not Resource.query.filter_by(resource_code=custom_code).first()) else generate_code("RES", Resource, "resource_code")

        res = Resource(
            resource_code=res_code,
            name=name,
            resource_type=res_type,
            current_location=location,
            area=area,
            latitude=lat,
            longitude=lon,
            location_source=data.get("locationSource", "Simulated"),
            capacity=cap,
            used_capacity=0,
            availability_status=status,
            equipment_notes=(data.get("equipmentNotes") or "").strip(),
            is_active=True,
        )
        db.session.add(res)
        db.session.flush()
        log_audit("RESOURCE_CREATED", "resource", res.resource_code, f"Added {res.name} ({res.resource_type}, cap {res.capacity}).")
        db.session.commit()
        emit_data_updated("resources")
        return jsonify({"resource": res.to_dict()}), 201

    @app.route("/api/resources/<string:res_code>", methods=["PUT"])
    @roles_required("admin")
    def update_resource(res_code):
        res = Resource.query.filter_by(resource_code=res_code).first()
        if not res:
            return jsonify({"error": "Resource not found."}), 404
        data = request.get_json(silent=True) or {}
        prev_status = res.availability_status
        prev_cap = res.capacity

        if "name" in data and str(data["name"]).strip():
            res.name = str(data["name"]).strip()
        if "resourceType" in data and data["resourceType"] in VALID_RESOURCE_TYPES:
            res.resource_type = data["resourceType"]
        if "currentLocation" in data and str(data["currentLocation"]).strip():
            res.current_location = str(data["currentLocation"]).strip()
        if "area" in data and str(data["area"]).strip():
            res.area = str(data["area"]).strip()
        if "latitude" in data and "longitude" in data:
            lat, lon = float(data["latitude"]), float(data["longitude"])
            if not validate_coordinates(lat, lon):
                return jsonify({"error": "Invalid coordinates."}), 400
            res.latitude, res.longitude = lat, lon
        if "capacity" in data:
            res.capacity = max(1, int(data["capacity"]))
        if "equipmentNotes" in data:
            res.equipment_notes = str(data["equipmentNotes"] or "").strip()
        if "isActive" in data:
            res.is_active = bool(data["isActive"])
        if "availabilityStatus" in data and data["availabilityStatus"] in VALID_RESOURCE_STATUSES:
            res.availability_status = data["availabilityStatus"]
            if res.availability_status == "Available":
                res.current_incident_code = None
                res.used_capacity = 0

        log_audit("RESOURCE_UPDATED", "resource", res.resource_code, f"Status: {prev_status} -> {res.availability_status}, Cap: {prev_cap} -> {res.capacity}.")
        db.session.commit()

        status_changed = prev_status != res.availability_status
        cap_changed = prev_cap != res.capacity
        reallocation_info = None
        if status_changed or cap_changed:
            reallocation_info = generate_dynamic_reallocation(
                f"Resource {res.resource_code} updated (status {prev_status}->{res.availability_status}, cap {prev_cap}->{res.capacity})",
                actor_id=g.current_user.id,
            )
            if res.availability_status in ("Unavailable", "Maintenance") and prev_status in ("Allocated", "En Route", "Busy"):
                emit_alert(
                    level="Critical",
                    title=f"Allocated Unit Offline: {res.resource_code}",
                    reason=f"{res.name} moved to {res.availability_status} while previously assigned. Reallocation required.",
                    incident_code=res.current_incident_code,
                    location=f"{res.area} — {res.current_location}",
                    source="System",
                )
            elif status_changed and res.availability_status in ("Unavailable", "Maintenance"):
                emit_alert(
                    level="Medium",
                    title=f"Resource Unavailable: {res.resource_code}",
                    reason=f"{res.name} marked {res.availability_status}. Recommendations recalculated.",
                    location=f"{res.area} — {res.current_location}",
                    source="System",
                )

        emit_data_updated("resources")
        return jsonify({"resource": res.to_dict(), "reallocation": reallocation_info})

    @app.route("/api/resources/<string:res_code>", methods=["DELETE"])
    @roles_required("admin")
    def deactivate_resource(res_code):
        res = Resource.query.filter_by(resource_code=res_code).first()
        if not res:
            return jsonify({"error": "Resource not found."}), 404
        res.is_active = False
        res.availability_status = "Unavailable"
        log_audit("RESOURCE_DEACTIVATED", "resource", res.resource_code, "Resource deactivated by admin.")
        db.session.commit()
        emit_data_updated("resources")
        return jsonify({"message": f"Resource {res_code} deactivated."})

    @app.route("/api/resources/<string:res_code>/history", methods=["GET"])
    @login_required
    def resource_history(res_code):
        history = AllocationHistory.query.filter_by(resource_code=res_code).order_by(AllocationHistory.created_at.desc()).all()
        return jsonify({"history": [h.to_dict() for h in history]})

    # ------------------------------------------------------------------
    # Algorithms: Allocate, Reallocate & What-If Simulation
    # ------------------------------------------------------------------
    @app.route("/api/allocate", methods=["POST"])
    @login_required
    def api_allocate():
        data = request.get_json(silent=True) or {}
        incident_ids = data.get("incidentIds")
        if incident_ids and not isinstance(incident_ids, list):
            incident_ids = [str(incident_ids)]
        created = run_greedy_allocation(incident_ids=incident_ids, actor_id=g.current_user.id)
        log_audit("ALLOCATION_RUN", "allocation", "BATCH", f"Greedy allocation generated {len(created)} recommendation(s).")
        db.session.commit()
        emit_data_updated("allocations")
        return jsonify(
            {
                "count": len(created),
                "allocations": [a.to_dict() for a in created],
                "note": "Recommendations require authorized human approval before dispatch. Distances are straight-line Haversine approximations.",
            }
        )

    @app.route("/api/reallocate", methods=["POST"])
    @login_required
    def api_reallocate():
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Manual reallocation recalculation requested").strip()
        result = generate_dynamic_reallocation(trigger_reason=reason, actor_id=g.current_user.id)
        log_audit("REALLOCATION_RUN", "allocation", "DYNAMIC", f"Dynamic reallocation triggered: {reason}.")
        db.session.commit()
        if any(c["changed"] for c in result["changes"]):
            emit_alert(
                level="High",
                title="Resource Reallocation Recommended",
                reason=f"{sum(1 for c in result['changes'] if c['changed'])} incident recommendation(s) updated. Reason: {reason}",
                location="Multi-Sector Operations",
                source="System",
            )
        emit_data_updated("allocations")
        return jsonify(result)

    @app.route("/api/simulate", methods=["POST"])
    @login_required
    def api_simulate():
        """Read-only What-If Simulation comparing baseline vs revised allocations."""
        data = request.get_json(silent=True) or {}
        try:
            result = run_what_if_simulation(scenario=data, active_weights=get_active_weights())
            return jsonify(result)
        except (ValueError, TypeError) as exc:
            return jsonify({"error": str(exc)}), 400

    # ------------------------------------------------------------------
    # Allocations & Human-in-the-Loop Approvals
    # ------------------------------------------------------------------
    @app.route("/api/allocations", methods=["GET"])
    @login_required
    def list_allocations():
        user = g.current_user
        status = request.args.get("status")
        alloc_type = request.args.get("type")
        query = Allocation.query
        if status and status != "ALL":
            query = query.filter_by(status=status)
        if alloc_type and alloc_type != "ALL":
            query = query.filter_by(allocation_type=alloc_type)
        rows = query.order_by(Allocation.created_at.desc()).all()
        if user.role != "admin":
            rows = [r for r in rows if r.incident and user_can_access_area(user, r.incident.area)]
        return jsonify({"allocations": [r.to_dict() for r in rows]})

    @app.route("/api/allocations/<string:alloc_code>/history", methods=["GET"])
    @login_required
    def allocation_history(alloc_code):
        alloc = Allocation.query.filter_by(allocation_code=alloc_code).first()
        if not alloc:
            return jsonify({"error": "Allocation not found."}), 404
        entries = AllocationHistory.query.filter_by(allocation_id=alloc.id).order_by(AllocationHistory.created_at.desc()).all()
        return jsonify({"history": [e.to_dict() for e in entries]})

    @app.route("/api/allocations/<string:alloc_code>/approve", methods=["POST"])
    @login_required
    def approve_allocation(alloc_code):
        user = g.current_user
        if user.role != "admin" and not user.can_approve:
            return jsonify({"error": "You do not have approval permission."}), 403
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Approved after human verification.").strip()

        alloc = Allocation.query.filter_by(allocation_code=alloc_code).first()
        if not alloc:
            return jsonify({"error": "Allocation recommendation not found."}), 404
        if not user_can_access_area(user, alloc.incident.area):
            return jsonify({"error": "Access denied for this operational area."}), 403
        if alloc.status not in ("Pending", "Modified"):
            return jsonify({"error": f"Cannot approve allocation in status '{alloc.status}'."}), 400
        if not alloc.resource:
            return jsonify({"error": "Cannot approve an Unallocated recommendation with no resource."}), 400

        res = alloc.resource
        req_cap = int(alloc.incident.required_capacity or 1)
        if res.availability_status != "Available" or res.remaining_capacity < req_cap:
            return jsonify({"error": f"Conflict: {res.resource_code} cannot accept {req_cap} capacity (status={res.availability_status}, remaining={res.remaining_capacity})."}), 409

        alloc.status = "Dispatched" if data.get("dispatchNow") else "Approved"
        alloc.is_active_assignment = True
        alloc.decided_by_id = user.id
        alloc.decision_reason = reason
        alloc.decided_at = datetime.now(timezone.utc)

        res.used_capacity = int(res.used_capacity or 0) + req_cap
        res.current_incident_code = alloc.incident.incident_code
        res.availability_status = "En Route" if data.get("dispatchNow") else "Allocated"
        alloc.incident.status = "Dispatched" if data.get("dispatchNow") else "Approved"

        db.session.add(
            AllocationHistory(
                allocation_id=alloc.id,
                incident_code=alloc.incident.incident_code,
                resource_code=res.resource_code,
                action="DISPATCHED" if data.get("dispatchNow") else "APPROVED",
                actor_id=user.id,
                reason=reason,
            )
        )
        log_audit("ALLOCATION_APPROVED", "allocation", alloc.allocation_code, f"Approved {res.resource_code} -> {alloc.incident.incident_code}.")
        db.session.commit()
        if alloc.incident.reported_by_id:
            emit_alert(
                level="Medium",
                title=f"Response Team {'Dispatched' if data.get('dispatchNow') else 'Assigned'}: {alloc.incident.incident_code}",
                reason=f"{res.name} ({res.resource_type}) has been {'dispatched to' if data.get('dispatchNow') else 'assigned to'} your incident.",
                incident_code=alloc.incident.incident_code,
                location=alloc.incident.address,
                source="System",
                recipient_user_id=alloc.incident.reported_by_id,
            )
        emit_data_updated("allocations")
        return jsonify({"allocation": alloc.to_dict()})

    @app.route("/api/allocations/<string:alloc_code>/reject", methods=["POST"])
    @login_required
    def reject_allocation(alloc_code):
        user = g.current_user
        if user.role != "admin" and not user.can_approve:
            return jsonify({"error": "You do not have approval permission."}), 403
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Rejected by reviewer.").strip()

        alloc = Allocation.query.filter_by(allocation_code=alloc_code).first()
        if not alloc:
            return jsonify({"error": "Allocation recommendation not found."}), 404
        if not user_can_access_area(user, alloc.incident.area):
            return jsonify({"error": "Access denied."}), 403
        if alloc.status != "Pending":
            return jsonify({"error": f"Cannot reject allocation in status '{alloc.status}'."}), 400

        alloc.status = "Rejected"
        alloc.decided_by_id = user.id
        alloc.decision_reason = reason
        alloc.decided_at = datetime.now(timezone.utc)
        alloc.incident.status = "Awaiting Allocation"

        db.session.add(
            AllocationHistory(
                allocation_id=alloc.id,
                incident_code=alloc.incident.incident_code,
                resource_code=alloc.resource.resource_code if alloc.resource else None,
                action="REJECTED",
                actor_id=user.id,
                reason=reason,
            )
        )
        log_audit("ALLOCATION_REJECTED", "allocation", alloc.allocation_code, f"Rejected for {alloc.incident.incident_code}: {reason}")
        db.session.commit()

        reallocation = generate_dynamic_reallocation(f"Allocation {alloc.allocation_code} rejected ({reason})", actor_id=user.id)
        emit_data_updated("allocations")
        return jsonify({"allocation": alloc.to_dict(), "reallocation": reallocation})

    @app.route("/api/allocations/<string:alloc_code>/modify", methods=["POST"])
    @login_required
    def modify_allocation(alloc_code):
        user = g.current_user
        if user.role != "admin" and not user.can_approve:
            return jsonify({"error": "Permission denied."}), 403
        data = request.get_json(silent=True) or {}
        new_res_code = (data.get("resourceId") or "").strip()
        reason = (data.get("reason") or "Modified by authorized reviewer.").strip()

        alloc = Allocation.query.filter_by(allocation_code=alloc_code).first()
        if not alloc:
            return jsonify({"error": "Allocation not found."}), 404
        new_res = Resource.query.filter_by(resource_code=new_res_code, is_active=True).first()
        if not new_res:
            return jsonify({"error": "Selected replacement resource not found."}), 404
        req_cap = int(alloc.incident.required_capacity or 1)
        if new_res.availability_status != "Available" or new_res.remaining_capacity < req_cap:
            return jsonify({"error": f"Resource {new_res_code} is unavailable or lacks remaining capacity ({new_res.remaining_capacity} < {req_cap})."}), 409
        req_types = set(alloc.incident.get_required_types())
        if req_types and new_res.resource_type not in req_types and user.role != "admin":
            return jsonify({"error": "Incompatible resource type. Only Admin can record a cross-type override."}), 403

        prev_code = alloc.resource.resource_code if alloc.resource else None
        dist = haversine_km(alloc.incident.latitude, alloc.incident.longitude, new_res.latitude, new_res.longitude)
        eta = estimate_travel_minutes(dist, new_res.resource_type)
        alloc.previous_resource_code = prev_code
        alloc.resource_id = new_res.id
        alloc.distance_km = dist
        alloc.estimated_travel_min = eta
        alloc.status = "Approved"
        alloc.is_active_assignment = True
        alloc.decided_by_id = user.id
        alloc.decision_reason = reason
        alloc.decided_at = datetime.now(timezone.utc)
        alloc.explanation = (
            f"Modified override: {new_res.name} ({new_res.resource_code}) replaced "
            f"{prev_code or 'Unallocated'} at {dist} km straight-line (~{eta} min est.). Reason: {reason}"
        )

        new_res.used_capacity = int(new_res.used_capacity or 0) + req_cap
        new_res.availability_status = "Allocated"
        new_res.current_incident_code = alloc.incident.incident_code
        alloc.incident.status = "Approved"

        db.session.add(
            AllocationHistory(
                allocation_id=alloc.id,
                incident_code=alloc.incident.incident_code,
                resource_code=new_res.resource_code,
                action="MODIFIED",
                actor_id=user.id,
                reason=reason,
            )
        )
        log_audit("ALLOCATION_MODIFIED", "allocation", alloc.allocation_code, f"Override {prev_code} -> {new_res.resource_code}.")
        db.session.commit()
        emit_data_updated("allocations")
        return jsonify({"allocation": alloc.to_dict()})

    # ------------------------------------------------------------------
    # Scoring Settings (5-Factor, with optional Auto-Normalize)
    # ------------------------------------------------------------------
    @app.route("/api/settings/weights", methods=["GET"])
    @login_required
    def get_weights():
        setting = ScoringSetting.query.order_by(ScoringSetting.id.asc()).first()
        if not setting:
            get_active_weights()
            setting = ScoringSetting.query.order_by(ScoringSetting.id.asc()).first()
        return jsonify({"weights": setting.to_dict()})

    @app.route("/api/settings/weights", methods=["PUT"])
    @roles_required("admin")
    def update_weights():
        data = request.get_json(silent=True) or {}
        if data.get("autoNormalize"):
            try:
                normed = normalize_weights(data)
            except (ValueError, TypeError) as exc:
                return jsonify({"error": str(exc)}), 400
            weights_dict = normed
        else:
            candidate = {
                "severity": data.get("severity"),
                "peopleAffected": data.get("peopleAffected"),
                "timeSensitivity": data.get("timeSensitivity"),
                "riskLevel": data.get("riskLevel"),
                "vulnerability": data.get("vulnerability", 0.0),
            }
            is_valid, msg = validate_weights(candidate)
            if not is_valid:
                return jsonify({"error": msg}), 400
            weights_dict = {k: float(v) for k, v in candidate.items()}

        setting = ScoringSetting.query.order_by(ScoringSetting.id.asc()).first()
        if not setting:
            setting = ScoringSetting()
            db.session.add(setting)

        setting.severity_weight = weights_dict["severity"]
        setting.people_weight = weights_dict["peopleAffected"]
        setting.time_weight = weights_dict["timeSensitivity"]
        setting.risk_weight = weights_dict["riskLevel"]
        setting.vulnerability_weight = weights_dict["vulnerability"]
        setting.updated_by_id = g.current_user.id

        incidents = Incident.query.all()
        for inc in incidents:
            score_res = calculate_urgency(
                severity_level=inc.severity_level,
                people_affected=inc.people_affected,
                time_sensitivity=inc.time_sensitivity,
                risk_level=inc.risk_level,
                vulnerability_level=inc.vulnerability_level or "Moderate",
                weights=weights_dict,
                severity_score_input=inc.severity_score_input,
            )
            inc.urgency_score = score_res["urgencyScore"]
            inc.priority = score_res["priority"]
            inc.factor_breakdown_json = json.dumps(score_res["breakdown"])

        log_audit("WEIGHTS_UPDATED", "scoring_settings", str(setting.id), f"Updated 5-factor weights: {weights_dict}. Recalculated {len(incidents)} incidents.")
        db.session.commit()
        emit_data_updated("weights")
        return jsonify({"weights": setting.to_dict(), "recalculatedIncidents": len(incidents)})

    # ------------------------------------------------------------------
    # Real-Time Emergency Alerts API
    # ------------------------------------------------------------------
    @app.route("/api/alerts", methods=["GET"])
    @login_required
    def list_alerts():
        user = g.current_user
        level = request.args.get("level")
        unread_only = request.args.get("unreadOnly") == "true"
        query = EmergencyAlert.query
        if user.role == "citizen":
            query = query.filter(
                db.or_(
                    EmergencyAlert.recipient_user_id == user.id,
                    EmergencyAlert.is_public_safety == True,  # noqa: E712
                )
            )
        if level and level != "ALL":
            query = query.filter_by(level=level)
        if unread_only:
            query = query.filter_by(is_read=False)
        alerts = query.order_by(EmergencyAlert.created_at.desc()).limit(100).all()
        unread_q = EmergencyAlert.query.filter_by(is_read=False)
        if user.role == "citizen":
            unread_q = unread_q.filter(
                db.or_(
                    EmergencyAlert.recipient_user_id == user.id,
                    EmergencyAlert.is_public_safety == True,  # noqa: E712
                )
            )
        return jsonify({"alerts": [a.to_dict() for a in alerts], "unreadCount": unread_q.count()})

    @app.route("/api/alerts/publish", methods=["POST"])
    @roles_required("admin")
    def publish_public_safety_alert():
        data = request.get_json(silent=True) or {}
        title = (data.get("title") or "").strip()
        message = (data.get("reason") or data.get("message") or "").strip()
        target_area = (data.get("targetArea") or "All").strip()
        level = data.get("level", "High")
        if not title or not message:
            return jsonify({"error": "Title and message are required."}), 400
        payload = emit_alert(
            level=level,
            title=title,
            reason=message,
            location=target_area,
            source="Public Safety",
            recipient_user_id=None,
            target_area=target_area,
            is_public_safety=True,
        )
        log_audit("PUBLIC_ALERT_PUBLISHED", "alert", payload["id"], f"Published public safety alert to {target_area}: {title}")
        db.session.commit()
        return jsonify({"alert": payload}), 201

    @app.route("/api/alerts/<string:alert_code>/read", methods=["POST"])
    @login_required
    def mark_alert_read(alert_code):
        alert = EmergencyAlert.query.filter_by(alert_code=alert_code).first()
        if not alert:
            return jsonify({"error": "Alert not found."}), 404
        alert.is_read = True
        db.session.commit()
        emit_data_updated("alerts")
        return jsonify({"alert": alert.to_dict()})

    @app.route("/api/alerts/read-all", methods=["POST"])
    @login_required
    def mark_all_alerts_read():
        EmergencyAlert.query.filter_by(is_read=False).update({"is_read": True})
        db.session.commit()
        emit_data_updated("alerts")
        return jsonify({"message": "All alerts marked as read."})

    @app.route("/api/alerts/simulate", methods=["POST"])
    @login_required
    def simulate_alert():
        data = request.get_json(silent=True) or {}
        level = data.get("level", "High")
        sample_titles = {
            "Critical": "Simulated Multi-Vehicle Pileup Alert",
            "High": "Simulated Substation Fire Escalation",
            "Medium": "Simulated Drainage Overflow Warning",
            "Low": "Simulated Patrol Route Clearance Notice",
        }
        payload = emit_alert(
            level=level,
            title=data.get("title") or sample_titles.get(level, "Simulated Emergency Alert"),
            reason=data.get("reason") or "Demonstration alert generated manually from the resQ+ Alert Panel. Not sent to real emergency services.",
            incident_code=data.get("incidentId"),
            location=data.get("location") or "Central Metro (Simulated)",
            source="Simulated",
        )
        return jsonify({"alert": payload}), 201

    # ------------------------------------------------------------------
    # Live GPS Tracking API (Real GPS vs Simulated clearly distinguished)
    # ------------------------------------------------------------------
    @app.route("/api/gps/resources", methods=["GET"])
    @login_required
    def gps_resources():
        resources = Resource.query.filter_by(is_active=True).order_by(Resource.resource_code.asc()).all()
        incidents = Incident.query.filter(Incident.status != "Resolved").all()
        inc_map = {i.incident_code: i for i in incidents}
        tracked = []
        for r in resources:
            target = inc_map.get(r.current_incident_code) if r.current_incident_code else None
            dist_km = None
            eta_min = None
            route = None
            if target:
                dist_km = haversine_km(r.latitude, r.longitude, target.latitude, target.longitude)
                eta_min = estimate_travel_minutes(dist_km, r.resource_type)
                route = [[r.latitude, r.longitude], [target.latitude, target.longitude]]
            latest_fix = (
                GpsLocationUpdate.query.filter_by(resource_id=r.id)
                .order_by(GpsLocationUpdate.recorded_at.desc())
                .first()
            )
            item = r.to_dict()
            item.update(
                {
                    "distanceToTargetKm": dist_km,
                    "estimatedTravelMin": eta_min,
                    "targetIncidentId": target.incident_code if target else None,
                    "targetTitle": target.title if target else None,
                    "route": route,
                    "speedKmh": latest_fix.speed_kmh if latest_fix else 0.0,
                    "heading": latest_fix.heading if latest_fix else 0.0,
                    "lastGpsFix": latest_fix.to_dict()["recordedAt"] if latest_fix else item["lastUpdated"],
                }
            )
            tracked.append(item)
        return jsonify({"resources": tracked})

    @app.route("/api/gps/history/<string:res_code>", methods=["GET"])
    @login_required
    def gps_history(res_code):
        rows = (
            GpsLocationUpdate.query.filter_by(resource_code=res_code)
            .order_by(GpsLocationUpdate.recorded_at.desc())
            .limit(40)
            .all()
        )
        return jsonify({"updates": [u.to_dict() for u in rows]})

    @app.route("/api/gps/update", methods=["POST"])
    @login_required
    def gps_update():
        data = request.get_json(silent=True) or {}
        res_code = (data.get("resourceId") or "").strip()
        res = Resource.query.filter_by(resource_code=res_code, is_active=True).first()
        if not res:
            return jsonify({"error": "Resource not found."}), 404
        try:
            lat = float(data.get("latitude"))
            lon = float(data.get("longitude"))
            speed = float(data.get("speedKmh", 0.0))
            heading = float(data.get("heading", 0.0))
        except (TypeError, ValueError):
            return jsonify({"error": "Latitude and longitude must be numeric."}), 400
        if not validate_coordinates(lat, lon):
            return jsonify({"error": "Invalid GPS coordinates."}), 400

        source = "Real GPS" if data.get("source") == "Real GPS" else "Simulated"
        res.latitude = lat
        res.longitude = lon
        res.location_source = source
        fix = GpsLocationUpdate(
            resource_id=res.id,
            resource_code=res.resource_code,
            latitude=lat,
            longitude=lon,
            source=source,
            speed_kmh=speed,
            heading=heading,
        )
        db.session.add(fix)
        db.session.commit()
        payload = {"resource": res.to_dict(), "fix": fix.to_dict()}
        try:
            socketio.emit("gps_update", payload)
        except Exception:
            pass
        return jsonify(payload)

    @app.route("/api/gps/simulate-tick", methods=["POST"])
    @login_required
    def gps_simulate_tick():
        """Move simulated resources slightly toward their assigned incident (or patrol jitter)."""
        resources = Resource.query.filter_by(is_active=True).all()
        incidents = {i.incident_code: i for i in Incident.query.all()}
        updated = []
        for r in resources:
            if r.availability_status in ("Unavailable", "Maintenance"):
                continue
            target = incidents.get(r.current_incident_code) if r.current_incident_code else None
            if target:
                d_lat = target.latitude - r.latitude
                d_lon = target.longitude - r.longitude
                dist_deg = (d_lat ** 2 + d_lon ** 2) ** 0.5
                if dist_deg > 0.0015:
                    step = 0.22
                    r.latitude = round(r.latitude + d_lat * step, 6)
                    r.longitude = round(r.longitude + d_lon * step, 6)
                    speed = round(random.uniform(36.0, 56.0), 1)
                else:
                    speed = 0.0
            else:
                r.latitude = round(r.latitude + random.uniform(-0.0018, 0.0018), 6)
                r.longitude = round(r.longitude + random.uniform(-0.0018, 0.0018), 6)
                speed = round(random.uniform(8.0, 22.0), 1)
            r.location_source = "Simulated"
            fix = GpsLocationUpdate(
                resource_id=r.id,
                resource_code=r.resource_code,
                latitude=r.latitude,
                longitude=r.longitude,
                source="Simulated",
                speed_kmh=speed,
                heading=round(random.uniform(0, 359), 1),
            )
            db.session.add(fix)
            updated.append({"resourceId": r.resource_code, "latitude": r.latitude, "longitude": r.longitude, "speedKmh": speed, "source": "Simulated"})
        db.session.commit()
        try:
            socketio.emit("gps_update", {"batch": updated})
        except Exception:
            pass
        return jsonify({"updatedCount": len(updated), "updates": updated, "source": "Simulated"})

    # ------------------------------------------------------------------
    # Dashboards & Admin
    # ------------------------------------------------------------------
    @app.route("/api/dispatcher/dashboard", methods=["GET"])
    @login_required
    def dispatcher_dashboard():
        user = g.current_user
        inc_query = Incident.query
        res_query = Resource.query.filter_by(is_active=True)
        if user.role != "admin":
            area = (user.operational_area or "").strip()
            if area and area.lower() not in ("all", "*"):
                inc_query = inc_query.filter(db.func.lower(Incident.area) == area.lower())
                res_query = res_query.filter(db.func.lower(Resource.area) == area.lower())
        incidents = inc_query.order_by(Incident.urgency_score.desc()).all()
        resources = res_query.all()
        allocations = Allocation.query.order_by(Allocation.created_at.desc()).all()
        if user.role != "admin":
            allocations = [a for a in allocations if a.incident and user_can_access_area(user, a.incident.area)]
        return jsonify(
            {
                "stats": {
                    "assignedIncidents": len(incidents),
                    "activeIncidents": sum(1 for i in incidents if i.status != "Resolved"),
                    "criticalIncidents": sum(1 for i in incidents if i.priority == "Critical" and i.status != "Resolved"),
                    "highIncidents": sum(1 for i in incidents if i.priority == "High" and i.status != "Resolved"),
                    "availableAmbulances": sum(1 for r in resources if r.resource_type == "Ambulance" and r.availability_status == "Available"),
                    "availableResources": sum(1 for r in resources if r.availability_status == "Available"),
                    "pendingRecommendations": sum(1 for a in allocations if a.status == "Pending"),
                },
                "incidents": [i.to_dict() for i in incidents],
                "resources": [r.to_dict() for r in resources],
                "recentAllocations": [a.to_dict() for a in allocations[:12]],
            }
        )

    @app.route("/api/admin/dashboard", methods=["GET"])
    @roles_required("admin")
    def admin_dashboard():
        incidents = Incident.query.order_by(Incident.urgency_score.desc()).all()
        resources = Resource.query.filter_by(is_active=True).all()
        allocations = Allocation.query.order_by(Allocation.created_at.desc()).all()
        users = User.query.order_by(User.created_at.desc()).all()
        logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(25).all()
        return jsonify(
            {
                "stats": {
                    "totalIncidents": len(incidents),
                    "activeIncidents": sum(1 for i in incidents if i.status != "Resolved"),
                    "criticalIncidents": sum(1 for i in incidents if i.priority == "Critical"),
                    "highIncidents": sum(1 for i in incidents if i.priority == "High"),
                    "mediumIncidents": sum(1 for i in incidents if i.priority == "Medium"),
                    "lowIncidents": sum(1 for i in incidents if i.priority == "Low"),
                    "availableAmbulances": sum(1 for r in resources if r.resource_type == "Ambulance" and r.availability_status == "Available"),
                    "availableResources": sum(1 for r in resources if r.availability_status == "Available"),
                    "busyResources": sum(1 for r in resources if r.availability_status in ("Allocated", "En Route", "Busy")),
                    "allocatedResources": sum(1 for r in resources if r.availability_status in ("Allocated", "En Route", "Busy")),
                    "unavailableResources": sum(1 for r in resources if r.availability_status in ("Unavailable", "Maintenance")),
                    "pendingRecommendations": sum(1 for a in allocations if a.status == "Pending"),
                    "approvedAllocations": sum(1 for a in allocations if a.status in ("Approved", "Dispatched")),
                    "resolvedIncidents": sum(1 for i in incidents if i.status == "Resolved"),
                    "registeredCitizens": sum(1 for u in users if u.role == "citizen"),
                    "totalUsers": len(users),
                },
                "incidents": [i.to_dict() for i in incidents],
                "resources": [r.to_dict() for r in resources],
                "recentAllocations": [a.to_dict() for a in allocations[:15]],
                "recentActivity": [l.to_dict() for l in logs],
            }
        )

    @app.route("/api/admin/users", methods=["GET"])
    @roles_required("admin")
    def admin_list_users():
        return jsonify({"users": [u.to_dict() for u in User.query.order_by(User.created_at.desc()).all()]})

    @app.route("/api/admin/users", methods=["POST"])
    @roles_required("admin")
    def admin_create_user():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        role = (data.get("role") or "dispatcher").strip().lower()
        area = (data.get("operationalArea") or "All").strip()
        if not name or not email or len(password) < 6:
            return jsonify({"error": "Name, valid email, and password (min 6 chars) required."}), 400
        if role not in ("admin", "dispatcher"):
            return jsonify({"error": "Role must be 'admin' or 'dispatcher'."}), 400
        if User.query.filter_by(email=email).first():
            return jsonify({"error": "A user with this email already exists."}), 409
        u = User(
            user_code=generate_code("USR" if role == "dispatcher" else "ADM", User, "user_code"),
            name=name,
            email=email,
            phone=(data.get("phone") or "").strip() or None,
            department=(data.get("department") or ("Central Administration" if role == "admin" else "Emergency Operations")).strip(),
            role=role,
            operational_area=area,
            badge_id=(data.get("badgeId") or f"RQ-{uuid.uuid4().hex[:4].upper()}").strip(),
            shift=(data.get("shift") or "Alpha Watch (08:00 - 20:00)").strip(),
            is_active=True,
            can_approve=bool(data.get("canApprove", True)),
        )
        u.set_password(password)
        db.session.add(u)
        db.session.flush()
        log_audit("USER_CREATED", "user", u.user_code, f"Created {u.role} {u.email}.")
        db.session.commit()
        return jsonify({"user": u.to_dict()}), 201

    @app.route("/api/admin/users/<int:user_id>", methods=["PUT"])
    @roles_required("admin")
    def admin_update_user(user_id):
        u = db.session.get(User, user_id)
        if not u:
            return jsonify({"error": "User not found."}), 404
        data = request.get_json(silent=True) or {}
        if "name" in data and str(data["name"]).strip():
            u.name = str(data["name"]).strip()
        if "operationalArea" in data and str(data["operationalArea"]).strip():
            u.operational_area = str(data["operationalArea"]).strip()
        if "role" in data and data["role"] in ("admin", "dispatcher"):
            u.role = data["role"]
        if "isActive" in data:
            u.is_active = bool(data["isActive"])
        if "canApprove" in data:
            u.can_approve = bool(data["canApprove"])
        if "shift" in data and str(data["shift"]).strip():
            u.shift = str(data["shift"]).strip()
        if data.get("password") and len(str(data["password"])) >= 6:
            u.set_password(str(data["password"]))
        log_audit("USER_UPDATED", "user", u.user_code, f"Updated {u.email}.")
        db.session.commit()
        return jsonify({"user": u.to_dict()})

    @app.route("/api/admin/audit-logs", methods=["GET"])
    @roles_required("admin")
    def admin_audit_logs():
        logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(100).all()
        return jsonify({"logs": [l.to_dict() for l in logs]})

    @app.route("/api/admin/reports", methods=["GET"])
    @roles_required("admin")
    def admin_reports():
        incidents = Incident.query.all()
        resources = Resource.query.filter_by(is_active=True).all()
        allocations = Allocation.query.all()
        by_type = {}
        by_priority = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
        by_area = {}
        for i in incidents:
            by_type[i.incident_type] = by_type.get(i.incident_type, 0) + 1
            by_priority[i.priority] = by_priority.get(i.priority, 0) + 1
            by_area[i.area] = by_area.get(i.area, 0) + 1
        res_by_type = {}
        for r in resources:
            b = res_by_type.setdefault(r.resource_type, {"available": 0, "allocated": 0, "unavailable": 0})
            if r.availability_status == "Available":
                b["available"] += 1
            elif r.availability_status in ("Allocated", "En Route", "Busy"):
                b["allocated"] += 1
            else:
                b["unavailable"] += 1
        return jsonify(
            {
                "generatedAt": datetime.now(timezone.utc).isoformat(),
                "summary": {
                    "totalIncidents": len(incidents),
                    "totalResources": len(resources),
                    "totalAllocations": len(allocations),
                    "avgUrgencyScore": round(sum(i.urgency_score for i in incidents) / len(incidents), 1) if incidents else 0.0,
                },
                "incidentsByType": by_type,
                "incidentsByPriority": by_priority,
                "incidentsByArea": by_area,
                "resourcesByType": res_by_type,
                "simulatedDataNotice": "Report derived from simulated demonstration dataset in SQLite.",
            }
        )

    return app


app = create_app()

if __name__ == "__main__":
    with app.app_context():
        user_count = User.query.count()
        print(f"[resQ+] Database ready: {app.config['SQLALCHEMY_DATABASE_URI']} ({user_count} user account(s))")
        print("[resQ+] Socket.IO real-time alerts enabled on http://127.0.0.1:5000")
    socketio.run(app, host="127.0.0.1", port=5000, debug=True, allow_unsafe_werkzeug=True)
