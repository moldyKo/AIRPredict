from dataclasses import dataclass
from typing import Optional


@dataclass
class AQIResult:
    aqi: Optional[float]
    dominant_pollutant: Optional[str]
    pollutants_used: list[str]
    is_partial: bool
    basis_label: str


# US EPA Breakpoints (обновлённый стандарт 2024 для PM2.5)
PM25_BREAKPOINTS = [
    (0.0, 9.0, 0, 50),
    (9.1, 35.4, 51, 100),
    (35.5, 55.4, 101, 150),
    (55.5, 125.4, 151, 200),
    (125.5, 225.4, 201, 300),
    (225.5, 325.4, 301, 500),
]

# PM10 (µg/m³)
PM10_BREAKPOINTS = [
    (0.0, 54.0, 0, 50),
    (55.0, 154.0, 51, 100),
    (155.0, 254.0, 101, 150),
    (255.0, 354.0, 151, 200),
    (355.0, 424.0, 201, 300),
    (425.0, 604.0, 301, 500),
]

# O3 8-hour (ppb) — перевод из µg/m³: ppb = µg/m³ / 1.96
O3_PPB_BREAKPOINTS = [
    (0.0, 54.0, 0, 50),
    (55.0, 70.0, 51, 100),
    (71.0, 85.0, 101, 150),
    (86.0, 105.0, 151, 200),
    (106.0, 200.0, 201, 300),
]

# NO2 1-hour (ppb) — перевод из µg/m³: ppb = µg/m³ / 1.88
NO2_PPB_BREAKPOINTS = [
    (0.0, 53.0, 0, 50),
    (54.0, 100.0, 51, 100),
    (101.0, 360.0, 101, 150),
    (361.0, 649.0, 151, 200),
    (650.0, 1249.0, 201, 300),
    (1250.0, 2049.0, 301, 500),
]

# CO 8-hour (ppm) — перевод из µg/m³: ppm = µg/m³ / 1145.0
CO_PPM_BREAKPOINTS = [
    (0.0, 4.4, 0, 50),
    (4.5, 9.4, 51, 100),
    (9.5, 12.4, 101, 150),
    (12.5, 15.4, 151, 200),
    (15.5, 30.4, 201, 300),
    (30.5, 50.4, 301, 500),
]


def _calc_subindex(
    concentration: Optional[float],
    breakpoints: list[tuple[float, float, int, int]],
) -> Optional[float]:
    if concentration is None:
        return None
    val = max(0.0, float(concentration))
    for c_low, c_high, aqi_low, aqi_high in breakpoints:
        if c_low <= val <= c_high:
            aqi = ((aqi_high - aqi_low) / (c_high - c_low)) * (val - c_low) + aqi_low
            return round(min(aqi, 500.0), 1)
    if val > breakpoints[-1][1]:
        return 500.0
    return None


def _invert_subindex(
    iaqi: Optional[float],
    breakpoints: list[tuple[float, float, int, int]],
) -> Optional[float]:
    """Обратный пересчёт US EPA субиндекса в концентрацию (для полей WAQI iaqi)."""
    if iaqi is None:
        return None
    idx = max(0.0, float(iaqi))
    for c_low, c_high, aqi_low, aqi_high in breakpoints:
        if aqi_low <= idx <= aqi_high:
            conc = ((idx - aqi_low) / (aqi_high - aqi_low)) * (c_high - c_low) + c_low
            return round(conc, 2)
    return None


def iaqi_to_ugm3(pollutant: str, iaqi_value: Optional[float]) -> Optional[float]:
    """Конвертирует WAQI iaqi в стандартные единицы мкг/м³."""
    if iaqi_value is None:
        return None
    if pollutant == "pm25":
        return _invert_subindex(iaqi_value, PM25_BREAKPOINTS)
    if pollutant == "pm10":
        return _invert_subindex(iaqi_value, PM10_BREAKPOINTS)
    if pollutant == "o3":
        ppb = _invert_subindex(iaqi_value, O3_PPB_BREAKPOINTS)
        return round(ppb * 1.96, 2) if ppb is not None else None
    if pollutant == "no2":
        ppb = _invert_subindex(iaqi_value, NO2_PPB_BREAKPOINTS)
        return round(ppb * 1.88, 2) if ppb is not None else None
    if pollutant == "co":
        ppm = _invert_subindex(iaqi_value, CO_PPM_BREAKPOINTS)
        return round(ppm * 1145.0, 2) if ppm is not None else None
    return None


def calculate_us_epa_aqi(
    pm25: Optional[float] = None,
    pm10: Optional[float] = None,
    no2: Optional[float] = None,
    co: Optional[float] = None,
    o3: Optional[float] = None,
) -> AQIResult:
    """
    Рассчитывает общий US EPA AQI как максимум из доступных субиндексов.
    Все входные концентрации ожидаются в µg/m³.
    """
    subindices: dict[str, float] = {}

    if pm25 is not None:
        val = _calc_subindex(pm25, PM25_BREAKPOINTS)
        if val is not None:
            subindices["pm25"] = val

    if pm10 is not None:
        val = _calc_subindex(pm10, PM10_BREAKPOINTS)
        if val is not None:
            subindices["pm10"] = val

    if o3 is not None:
        val = _calc_subindex(float(o3) / 1.96, O3_PPB_BREAKPOINTS)
        if val is not None:
            subindices["o3"] = val

    if no2 is not None:
        val = _calc_subindex(float(no2) / 1.88, NO2_PPB_BREAKPOINTS)
        if val is not None:
            subindices["no2"] = val

    if co is not None:
        val = _calc_subindex(float(co) / 1145.0, CO_PPM_BREAKPOINTS)
        if val is not None:
            subindices["co"] = val

    if not subindices:
        return AQIResult(
            aqi=None,
            dominant_pollutant=None,
            pollutants_used=[],
            is_partial=True,
            basis_label="Unavailable",
        )

    dominant = max(subindices, key=lambda k: subindices[k])
    used = list(subindices.keys())
    is_partial = len(used) < 3

    if used == ["pm25"]:
        basis = "US EPA AQI (based on PM2.5 only)"
    elif is_partial:
        basis = f"US EPA AQI (partial: {', '.join(u.upper() for u in used)})"
    else:
        basis = "US EPA AQI (multi-pollutant)"

    return AQIResult(
        aqi=subindices[dominant],
        dominant_pollutant=dominant,
        pollutants_used=used,
        is_partial=is_partial,
        basis_label=basis,
    )