import math
from typing import Tuple

R_EARTH_KM = 6371.0088

def deg2rad(deg: float) -> float:
    return deg * math.pi / 180.0

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = deg2rad(lat1), deg2rad(lat2)
    dphi = phi2 - phi1
    dlambda = deg2rad(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return R_EARTH_KM * c

def bbox_deltas(lat0: float, radius_km: float) -> Tuple[float, float]:
    dlat = radius_km / 111.32
    cos_lat = math.cos(deg2rad(lat0))
    if abs(cos_lat) < 1e-6:
        cos_lat = 1e-6
    dlon = radius_km / (111.32 * cos_lat)
    return dlat, dlon
