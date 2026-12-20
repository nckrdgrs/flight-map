"""Value checks shared across the backend. A leaf module: imports
nothing from the app, so anything can use it."""
import math


def finite_number(value):
    """A real int/float that is not bool, nan or inf."""
    return isinstance(value, (int, float)) \
        and not isinstance(value, bool) and math.isfinite(value)


def valid_lat_lon(lat, lon):
    """Finite latitude/longitude inside [-90, 90] x [-180, 180]."""
    return finite_number(lat) and finite_number(lon) \
        and abs(lat) <= 90 and abs(lon) <= 180
