"""Authentication and Role-Based Access Control (RBAC) utilities for resQ+.

Supports both secure HttpOnly Flask session cookies and signed Bearer tokens
generated with itsdangerous.URLSafeTimedSerializer. Roles are always loaded from
the SQLite database on the server — never trusted from client request payloads.
"""

from functools import wraps
from flask import current_app, g, jsonify, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from database import db
from models import User


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="resq-auth-v1")


def generate_token(user: User) -> str:
    return _serializer().dumps({"uid": user.id})


def verify_token(token: str):
    max_age = current_app.config.get("TOKEN_MAX_AGE_SECONDS", 60 * 60 * 12)
    try:
        payload = _serializer().loads(token, max_age=max_age)
        return payload.get("uid")
    except (BadSignature, SignatureExpired):
        return None


def get_authenticated_user():
    """Resolve current active User from Bearer token or Flask session cookie."""
    uid = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        uid = verify_token(token)

    if uid is None:
        uid = session.get("user_id")

    if uid is None:
        return None

    user = db.session.get(User, uid)
    if user is None or not user.is_active:
        return None
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if user is None:
            return jsonify({"error": "Authentication required. Please sign in."}), 401
        g.current_user = user
        return fn(*args, **kwargs)

    return wrapper


def roles_required(*allowed_roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_authenticated_user()
            if user is None:
                return jsonify({"error": "Authentication required. Please sign in."}), 401
            if user.role not in allowed_roles:
                return (
                    jsonify(
                        {
                            "error": "Access denied. Insufficient permissions for this operation."
                        }
                    ),
                    403,
                )
            g.current_user = user
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def user_can_access_area(user: User, area: str) -> bool:
    """Enforce server-side geographical operational area access restrictions."""
    if user.role == "admin":
        return True
    assigned = (user.operational_area or "").strip().lower()
    if assigned in ("", "all", "*"):
        return True
    return assigned == (area or "").strip().lower()
