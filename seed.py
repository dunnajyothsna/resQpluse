"""Database seeder for resQ+ (Multi-Incident Emergency Intelligence System).

Creates simulated demonstration data ONLY. Not connected to real emergency services.

Usage (Windows PowerShell):
    # Production-safe bootstrap (reads admin credentials from environment variables):
    $env:RESQ_ADMIN_EMAIL="admin@resq.local"
    $env:RESQ_ADMIN_PASSWORD="StrongPassword123!"
    python seed.py

    # Local demonstration mode (creates sample admin/dispatcher accounts if unset):
    python seed.py --demo
"""

import argparse
import getpass
import json
import os
from datetime import datetime, timedelta, timezone

from allocation import run_greedy_allocation
from app import create_app
from database import db
from models import AuditLog, EmergencyAlert, GpsLocationUpdate, Incident, Resource, ScoringSetting, User
from severity import DEFAULT_WEIGHTS, calculate_urgency


def upsert_user(
    *,
    email: str,
    name: str,
    password: str,
    role: str,
    department: str,
    phone: str,
    operational_area: str = "All",
    badge_id: str = None,
    shift: str = "Alpha Watch (08:00 - 20:00)",
):
    """Idempotently create or update a user account without duplicating records."""
    normalized_email = email.strip().lower()
    existing = User.query.filter_by(email=normalized_email).first()
    if existing:
        existing.name = name
        existing.role = role
        existing.department = department
        existing.phone = phone
        existing.operational_area = operational_area
        existing.is_active = True
        existing.can_approve = True
        if password and not existing.check_password(password):
            existing.set_password(password)
        db.session.commit()
        return existing, False

    prefix = "ADM" if role == "admin" else "USR"
    count = User.query.filter_by(role=role).count() + 1
    code = f"{prefix}-{count:03d}"
    while User.query.filter_by(user_code=code).first():
        count += 1
        code = f"{prefix}-{count:03d}"

    user = User(
        user_code=code,
        name=name,
        email=normalized_email,
        role=role,
        department=department,
        phone=phone,
        operational_area=operational_area,
        badge_id=badge_id or f"RESQ-{prefix}-{count:02d}",
        shift=shift,
        is_active=True,
        can_approve=True,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user, True


def seed_database(demo_mode: bool = False):
    app = create_app()
    with app.app_context():
        # 1. Scoring Settings (40 / 30 / 20 / 10)
        setting = ScoringSetting.query.first()
        if not setting:
            setting = ScoringSetting(
                severity_weight=DEFAULT_WEIGHTS["severity"],
                people_weight=DEFAULT_WEIGHTS["peopleAffected"],
                time_weight=DEFAULT_WEIGHTS["timeSensitivity"],
                risk_weight=DEFAULT_WEIGHTS["riskLevel"],
            )
            db.session.add(setting)
            db.session.commit()

        # 2. Initial Admin Account (no hardcoded production password unless --demo)
        if not User.query.filter_by(role="admin").first():
            admin_email = os.environ.get("RESQ_ADMIN_EMAIL")
            admin_password = os.environ.get("RESQ_ADMIN_PASSWORD")
            if not admin_email or not admin_password:
                if demo_mode:
                    admin_email = admin_email or "elena.vance@eiras.gov"
                    admin_password = admin_password or "ResQ@Admin2026"
                else:
                    print("First-run Admin Setup (set RESQ_ADMIN_EMAIL & RESQ_ADMIN_PASSWORD or pass --demo):")
                    admin_email = admin_email or input("Admin email: ").strip().lower()
                    admin_password = admin_password or getpass.getpass("Admin password (min 8 chars): ")

            admin, _ = upsert_user(
                email=admin_email,
                name="Elena Vance",
                password=admin_password,
                role="admin",
                department="Central Administration",
                phone="9876543211",
                operational_area="All",
                badge_id="RESQ-CMD-01",
                shift="Command Oversight",
            )
            print(f"[OK] Created initial admin: {admin.email}")

        # 3. Idempotent Demo Accounts (requested Dispatcher & Admin accounts)
        if demo_mode:
            disp_pw = os.environ.get("RESQ_DEMO_DISPATCHER_PASSWORD", "ResQ@Dispatch2026")
            adm_pw = os.environ.get("RESQ_DEMO_ADMIN_PASSWORD", "ResQ@Admin2026")

            d_user, d_created = upsert_user(
                email="dunnayjyothsna2006@gmail.com",
                name="DUNNAY JYOTHSNA",
                password=disp_pw,
                role="dispatcher",
                department="Emergency Operations",
                phone="9876543210",
                operational_area="All",
                badge_id="RESQ-DSP-01",
                shift="Alpha Watch (08:00 - 20:00)",
            )
            print(f"[OK] {'Created' if d_created else 'Verified'} demo dispatcher: {d_user.email}")

            a_user, a_created = upsert_user(
                email="elena.vance@eiras.gov",
                name="Elena Vance",
                password=adm_pw,
                role="admin",
                department="Central Administration",
                phone="9876543211",
                operational_area="All",
                badge_id="RESQ-ADM-01",
                shift="Command Oversight",
            )
            print(f"[OK] {'Created' if a_created else 'Verified'} demo admin: {a_user.email}")

            # Demo Citizen Account (for testing Citizen Dashboard & My Reports)
            cit_pw = os.environ.get("RESQ_DEMO_CITIZEN_PASSWORD", "ResQ@Citizen2026")
            c_user, c_created = upsert_user(
                email="citizen@resq.demo",
                name="Aarav Sharma",
                password=cit_pw,
                role="citizen",
                department="Citizen",
                phone="9123456780",
                operational_area="Central Metro",
                badge_id="CIT-001",
                shift="Resident",
            )
            if not c_user.address:
                c_user.address = "42 Residency Road"
                c_user.district = "Bengaluru Urban"
                c_user.city = "Bengaluru"
                c_user.emergency_contact = "9123456789"
                c_user.terms_accepted = True
                db.session.commit()
            print(f"[OK] {'Created' if c_created else 'Verified'} demo citizen: {c_user.email}")

            # Ensure existing seeded accounts stay intact with non-empty department info
            for existing_u in User.query.all():
                if not existing_u.department:
                    existing_u.department = (
                        "Central Administration" if existing_u.role == "admin" else "Emergency Operations"
                    )
            db.session.commit()

            # Seed sample simulated alerts if none exist
            if EmergencyAlert.query.count() == 0:
                db.session.add_all(
                    [
                        EmergencyAlert(
                            alert_code="ALT-DEMO-01",
                            level="Critical",
                            title="Commercial Tower Fire Escalation (Simulated)",
                            reason="High smoke spread detected across upper floors; aerial ladder recommended.",
                            incident_code="INC-2026-001",
                            location="Central Metro — 420 Meridian Tower",
                            source="Simulated",
                            is_read=False,
                        ),
                        EmergencyAlert(
                            alert_code="ALT-DEMO-02",
                            level="High",
                            title="Ring Road Shuttle Pileup — ALS Needed (Simulated)",
                            reason="Multiple casualties reported awaiting ambulance approval.",
                            incident_code="INC-2026-002",
                            location="East Corridor — Exit 7",
                            source="Simulated",
                            is_read=False,
                        ),
                        EmergencyAlert(
                            alert_code="ALT-DEMO-03",
                            level="Medium",
                            title="Medic Unit 03 Scheduled Maintenance (Simulated)",
                            reason="Unit temporarily excluded from allocation pool until check completes.",
                            incident_code=None,
                            location="East Corridor — East Transit Staging",
                            source="Simulated",
                            is_read=True,
                        ),
                    ]
                )
                db.session.commit()
                print("[OK] Seeded 3 simulated emergency alerts.")

            # Seed initial GPS location updates if empty
            if GpsLocationUpdate.query.count() == 0:
                for res in Resource.query.filter_by(is_active=True).all():
                    db.session.add(
                        GpsLocationUpdate(
                            resource_id=res.id,
                            resource_code=res.resource_code,
                            latitude=res.latitude,
                            longitude=res.longitude,
                            source="Simulated",
                            speed_kmh=0.0,
                            heading=0.0,
                        )
                    )
                db.session.commit()
                print("[OK] Seeded initial simulated GPS location fixes.")

        # 4. Simulated Emergency Resources (all 6 required types)
        if Resource.query.count() == 0:
            sample_resources = [
                ("RES-AMB-01", "Medic Unit 01 — ALS", "Ambulance", "Central Trauma Depot", "Central Metro", 12.9718, 77.6012, 4, "Available", "Full ACLS suite, ventilator, cardiac monitor"),
                ("RES-AMB-02", "Medic Unit 02 — Harbor", "Ambulance", "Harbor Medical Station", "Harbor Zone", 12.9362, 77.6248, 6, "Available", "Dual stretcher oxygen manifold"),
                ("RES-AMB-03", "Medic Unit 03 — East", "Ambulance", "East Transit Staging", "East Corridor", 12.9690, 77.6562, 5, "Maintenance", "Scheduled brake & telemetry check"),
                ("RES-FIR-01", "Engine 04 — Civic Ladder", "Fire engine", "Station 1 Central", "Central Metro", 12.9742, 77.5905, 8, "Available", "32m aerial ladder, foam tank 1200L"),
                ("RES-FIR-02", "Engine 07 — Heavy Tanker", "Fire engine", "East Firehouse", "East Corridor", 12.9648, 77.6410, 10, "Available", "4500L water tanker, hydraulic cutters"),
                ("RES-MED-01", "Rapid Med Team Alpha", "Medical team", "St. Jude Annex", "North Civic", 13.0082, 77.5818, 6, "Available", "Triage nurses & trauma physician crew"),
                ("RES-MED-02", "Mobile Clinic Team Beta", "Medical team", "South Bay Clinic", "South District", 12.9185, 77.5752, 4, "Available", "Emergency stabilization field kit"),
                ("RES-RSC-01", "USAR Squad 03 — Heavy", "Rescue team", "West Tech Depot", "West Park", 12.9574, 77.5355, 8, "Available", "Acoustic victim locators, concrete saws"),
                ("RES-RSC-02", "Swift-Water Squad 05", "Rescue team", "North Canal Base", "North Civic", 13.0145, 77.5912, 6, "Available", "Inflatable boats, dry suits, line launchers"),
                ("RES-DRT-01", "DRT Bravo — Multi-Hazard", "Disaster response team", "Metro Resilience Hub", "Central Metro", 12.9620, 77.5880, 12, "Available", "Mobile command, lighting towers, shelter kit"),
                ("RES-POL-01", "Support Unit 09 — Traffic", "Police support", "Central Sector HQ", "Central Metro", 12.9765, 77.5965, 4, "Available", "Perimeter barriers, evacuation routing"),
                ("RES-POL-02", "Support Unit 12 — Patrol", "Police support", "Harbor Outpost", "Harbor Zone", 12.9315, 77.6305, 4, "Unavailable", "Shift handover until 20:00"),
            ]
            for r in sample_resources:
                db.session.add(
                    Resource(
                        resource_code=r[0],
                        name=r[1],
                        resource_type=r[2],
                        current_location=r[3],
                        area=r[4],
                        latitude=r[5],
                        longitude=r[6],
                        capacity=r[7],
                        availability_status=r[8],
                        equipment_notes=r[9],
                        is_active=True,
                    )
                )
            db.session.commit()
            print(f"[OK] Seeded {len(sample_resources)} simulated emergency resources.")

        # 5. Simulated Emergency Incidents
        if Incident.query.count() == 0:
            weights = {
                "severity": setting.severity_weight,
                "peopleAffected": setting.people_weight,
                "timeSensitivity": setting.time_weight,
                "riskLevel": setting.risk_weight,
            }
            now = datetime.now(timezone.utc)
            sample_incidents = [
                ("INC-2026-001", "Commercial Tower Fire", "Fire accident", "Heavy smoke on floors 4-6; stairwells actively evacuating.", "420 Meridian Tower, MG Road", "Central Metro", 12.9756, 77.6032, 42, "Critical", "Immediate", "Critical", ["Fire engine"], 6, "Awaiting Allocation", 8),
                ("INC-2026-002", "Ring Road Shuttle Pileup", "Road accident", "Four-vehicle collision with three injured passengers awaiting extraction.", "Ring Road Overpass Exit 7", "East Corridor", 12.9661, 77.6489, 18, "Critical", "Immediate", "High", ["Ambulance"], 4, "Awaiting Allocation", 16),
                ("INC-2026-003", "Underpass Flash Flood Rescue", "Flood", "Rising stormwater stranded commuter vehicles; water rescue required.", "Civic Underpass 12, Hebbal", "North Civic", 13.0052, 77.5849, 15, "High", "High", "High", ["Rescue team"], 5, "Awaiting Allocation", 25),
                ("INC-2026-004", "Warehouse Roof Partial Collapse", "Building collapse", "Steel truss failure following intense rainfall; two workers unaccounted for.", "Plot 88 Logistics Park", "West Park", 12.9605, 77.5284, 9, "High", "Immediate", "High", ["Rescue team"], 6, "Awaiting Allocation", 32),
                ("INC-2026-005", "Arena Gate Medical Emergency", "Medical emergency", "Multiple heat-stroke and cardiac cases reported during evening event.", "Metro Arena South Plaza", "South District", 12.9218, 77.5812, 8, "High", "Immediate", "Medium", ["Medical team"], 3, "Awaiting Allocation", 41),
                ("INC-2026-006", "Coastal Storm Shelter Support", "Natural disaster", "Tree falls and local flooding displacing neighborhood residents.", "Harbor Civic Hall Sector 4", "Harbor Zone", 12.9344, 77.6285, 55, "Medium", "High", "Medium", ["Disaster response team"], 8, "Awaiting Allocation", 54),
                ("INC-2026-007", "Junction Signal Outage Traffic", "Other", "Arterial intersection requiring crowd and traffic diversion support.", "Central Blvd & 5th Ave", "Central Metro", 12.9789, 77.5872, 3, "Low", "Low", "Low", ["Police support"], 2, "Reported", 67),
                ("INC-2026-008", "Harbor Clinic Urgent Triage", "Medical emergency", "Backup triage capacity requested for clinic transfer patients.", "88 Bayview Plaza", "Harbor Zone", 12.9410, 77.6198, 4, "Medium", "Moderate", "Low", ["Ambulance"], 2, "Awaiting Allocation", 76),
            ]
            admin_user = User.query.filter_by(role="admin").first()
            for idx, item in enumerate(sample_incidents):
                score_res = calculate_urgency(
                    severity_level=item[9],
                    people_affected=item[8],
                    time_sensitivity=item[10],
                    risk_level=item[11],
                    weights=weights,
                )
                db.session.add(
                    Incident(
                        incident_code=item[0],
                        title=item[1],
                        incident_type=item[2],
                        description=item[3],
                        address=item[4],
                        area=item[5],
                        latitude=item[6],
                        longitude=item[7],
                        people_affected=item[8],
                        severity_level=item[9],
                        severity_score_input=score_res["breakdown"][0]["normalizedScore"],
                        time_sensitivity=item[10],
                        risk_level=item[11],
                        required_resource_types=json.dumps(item[12]),
                        required_capacity=item[13],
                        urgency_score=score_res["urgencyScore"],
                        priority=score_res["priority"],
                        factor_breakdown_json=json.dumps(score_res["breakdown"]),
                        status=item[14],
                        reported_by_id=admin_user.id if admin_user else None,
                        reported_at=now - timedelta(minutes=item[15]),
                    )
                )
            db.session.add(
                AuditLog(
                    actor_id=admin_user.id if admin_user else None,
                    actor_name="Seed Script",
                    actor_role="system",
                    action="DEMO_SEEDED",
                    entity_type="system",
                    entity_id="INIT",
                    details="Loaded simulated resQ+ demonstration incidents and resources.",
                )
            )
            db.session.commit()
            print(f"[OK] Seeded {len(sample_incidents)} simulated emergency incidents.")

            # Run initial greedy allocation so recommendations await human review immediately
            run_greedy_allocation(actor_id=admin_user.id if admin_user else None)
            print("[OK] Generated initial constraint-based recommendations for review.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed resQ+ SQLite database.")
    parser.add_argument("--demo", action="store_true", help="Create demo admin & dispatcher accounts if env vars are unset.")
    args = parser.parse_args()
    seed_database(demo_mode=args.demo)
