"""Geographical distance & estimated travel time utilities using the Haversine formula.

IMPORTANT: Haversine computes straight-line (great-circle) surface distance between
latitude/longitude coordinates. Estimated travel times are approximations based on
average urban emergency speeds — NOT live traffic navigation feeds.
"""

import math

EARTH_RADIUS_KM = 6371.0

DEFAULT_SPEED_KMH = {
    "Ambulance": 48.0,
    "Fire engine": 42.0,
    "Medical team": 45.0,
    "Rescue team": 40.0,
    "Disaster response team": 38.0,
    "Police support": 52.0,
}


def validate_coordinates(lat: float, lon: float) -> bool:
    """Return True if latitude and longitude are within valid WGS-84 bounds."""
    return (
        isinstance(lat, (int, float))
        and isinstance(lon, (int, float))
        and -90.0 <= float(lat) <= 90.0
        and -180.0 <= float(lon) <= 180.0
    )


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate straight-line great-circle distance in kilometers between two points."""
    if not (validate_coordinates(lat1, lon1) and validate_coordinates(lat2, lon2)):
        raise ValueError("Invalid latitude or longitude values supplied.")

    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    delta_phi = math.radians(float(lat2) - float(lat1))
    delta_lambda = math.radians(float(lon2) - float(lon1))

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(EARTH_RADIUS_KM * c, 2)


def estimate_travel_minutes(distance_km: float, resource_type: str = "Ambulance") -> float:
    """Estimate emergency response travel time in minutes (straight-line + 1.25x road factor)."""
    if distance_km <= 0:
        return 1.0
    speed = DEFAULT_SPEED_KMH.get(resource_type, 44.0)
    road_approx_km = float(distance_km) * 1.25
    minutes = (road_approx_km / speed) * 60.0 + 1.0
    return round(max(1.5, minutes), 1)
