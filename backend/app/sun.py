"""Amanecer y atardecer calculados en local (ecuación del amanecer), sin servicios externos."""
import datetime as dt
import math


def sun_times(date: dt.date, lat: float, lon: float, tz: dt.tzinfo) -> tuple[dt.datetime, dt.datetime] | None:
    """(amanecer, atardecer) en la zona horaria dada; None si ese día no sale o no se pone el sol."""
    n = (date - dt.date(2000, 1, 1)).days
    j_star = n - lon / 360
    m = math.radians((357.5291 + 0.98560028 * j_star) % 360)
    c = 1.9148 * math.sin(m) + 0.02 * math.sin(2 * m) + 0.0003 * math.sin(3 * m)
    lam = math.radians((math.degrees(m) + c + 180 + 102.9372) % 360)
    j_transit = 2451545.0 + j_star + 0.0053 * math.sin(m) - 0.0069 * math.sin(2 * lam)
    decl = math.asin(math.sin(lam) * math.sin(math.radians(23.4397)))
    phi = math.radians(lat)
    cos_w = (math.sin(math.radians(-0.833)) - math.sin(phi) * math.sin(decl)) / (math.cos(phi) * math.cos(decl))
    if not -1 <= cos_w <= 1:
        return None
    w = math.degrees(math.acos(cos_w)) / 360

    def to_dt(j: float) -> dt.datetime:
        return dt.datetime.fromtimestamp((j - 2440587.5) * 86400, tz)

    return to_dt(j_transit - w), to_dt(j_transit + w)


def is_night(now: dt.datetime, lat: float, lon: float) -> bool:
    times = sun_times(now.date(), lat, lon, now.tzinfo)
    if times is None:  # día o noche polar: aproximamos por estación
        return now.month in (11, 12, 1, 2) if lat > 0 else now.month in (5, 6, 7, 8)
    return not times[0] <= now < times[1]
