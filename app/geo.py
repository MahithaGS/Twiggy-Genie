import math

CITY_CENTERS = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0760, 72.8777), "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867), "Chennai": (13.0827, 80.2707), "Pune": (18.5204, 73.8567),
}
ROAD_FACTOR = 1.3   # roads are longer than the straight line
SPEED_KMPH = 25.0   # average rider speed in city traffic


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    return max(1, math.ceil(distance_km * ROAD_FACTOR / SPEED_KMPH * 60))


def eta_minutes(prep_minutes: int, distance_km: float) -> int:
    """Delivery ETA = preparation time + distance-based travel time."""
    return prep_minutes + travel_minutes(distance_km)
