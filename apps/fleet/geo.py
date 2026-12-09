from math import asin, atan2, cos, degrees, radians, sin, sqrt


def haversine_km(lat1, lng1, lat2, lng2):
    la1, lo1, la2, lo2 = map(radians, (lat1, lng1, lat2, lng2))
    a = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0088 * asin(sqrt(a))


def bearing(lat1, lng1, lat2, lng2):
    """Compass bearing in degrees (0 = north) from the first point to the second."""
    la1, la2, dlo = radians(lat1), radians(lat2), radians(lng2 - lng1)
    y = sin(dlo) * cos(la2)
    x = cos(la1) * sin(la2) - sin(la1) * cos(la2) * cos(dlo)
    return (degrees(atan2(y, x)) + 360) % 360


def path_km(points):
    return sum(haversine_km(a[0], a[1], b[0], b[1]) for a, b in zip(points, points[1:]))
