"""Notification & real-time Socket.IO alert helpers for ResQ+."""

import uuid
from database import db
from models import EmergencyAlert


def create_and_emit_alert(
    socketio,
    *,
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
    """Persist an EmergencyAlert in SQLite and emit over Socket.IO without crashing on test clients."""
    alert = EmergencyAlert(
        alert_code=f"ALT-{uuid.uuid4().hex[:6].upper()}",
        level=level if level in ("Critical", "High", "Medium", "Low") else "Medium",
        title=title,
        reason=reason,
        incident_code=incident_code,
        location=location or target_area or "All Sectors",
        source=source,
        recipient_user_id=recipient_user_id,
        target_area=target_area or "All",
        is_public_safety=bool(is_public_safety),
        is_read=False,
    )
    db.session.add(alert)
    db.session.commit()
    payload = alert.to_dict()
    try:
        socketio.emit("emergency_alert", payload)
    except Exception:
        pass
    return payload
