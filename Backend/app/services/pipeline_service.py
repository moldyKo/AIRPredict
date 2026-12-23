from datetime import datetime, timedelta, timezone
from math import atan2, cos, radians, sin, sqrt
from typing import Any, Optional

import asyncio
import httpx
from geoalchemy2.elements import WKTElement
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging_config import logger
from app.models.gis_models import (
    EnvironmentalStation,
    StationMeasurement,
)
from app.services.aqi_calculator import iaqi_to_ugm3


class ProductionDataPipeline:
    """
    Multi-source environmental data ingestion pipeline.

    Queries physical sensor networks (OpenAQ v3, WAQI) and modeled grid
    fallback (OpenWeather), ranks candidates by observation freshness,
    source reliability, pollutant completeness, and distance, and enriches
    meteorology via Open-Meteo.
    """

    def __init__(self, db_session: Session):
        self.db = db_session

    async def run_pipeline_for_coordinate(
        self,
        lat: float,
        lon: float,
        city_name: Optional[str] = None,
    ) -> Optional[EnvironmentalStation]:
        location_label = city_name or f"{lat:.4f},{lon:.4f}"
        logger.info(f"AIRPredict multi-source pipeline started for {location_label}")

        best_candidate = await self._fetch_best_source(lat=lat, lon=lon)
        if best_candidate is None:
            logger.error(f"No usable environmental source found for {location_label}")
            return None

        try:
            station = self._write_to_database(
                raw_data=best_candidate,
                requested_lat=lat,
                requested_lon=lon,
                fallback_city_name=city_name,
            )
            logger.info(
                f"Pipeline completed for {location_label} -> "
                f"provider={best_candidate['provider_name']}, "
                f"type={best_candidate['source_type']}, "
                f"observed_at={best_candidate['observed_at'].isoformat()}"
            )
            return station
        except Exception:
            self.db.rollback()
            logger.exception(f"Database write failed for {location_label}")
            return None

    # =========================================================
    # CANDIDATE GATHERING & RANKING
    # =========================================================

    async def _fetch_best_source(
        self,
        lat: float,
        lon: float,
    ) -> Optional[dict[str, Any]]:
        timeout = httpx.Timeout(12.0, connect=5.0)
        now = datetime.now(timezone.utc)

        async with httpx.AsyncClient(timeout=timeout) as client:
            tasks = [
                self._fetch_openaq_v3(client, lat, lon),
                self._fetch_waqi(client, lat, lon),
                self._fetch_openweather(client, lat, lon),
                self._fetch_open_meteo_current(client, lat, lon),
            ]
            openaq_res, waqi_res, ow_res, meteo_res = await asyncio.gather(
                *tasks, return_exceptions=True
            )

        candidates: list[dict[str, Any]] = []
        for res in (openaq_res, waqi_res, ow_res):
            if isinstance(res, dict):
                candidates.append(res)

        if not candidates:
            return None

        meteo = meteo_res if isinstance(meteo_res, dict) else {}

        scored: list[tuple[float, dict[str, Any]]] = []
        for cand in candidates:
            # Обогащаем погодой из Open-Meteo, если провайдер не отдал метеоданные
            for field in (
                "temperature",
                "humidity",
                "wind_speed",
                "wind_direction",
                "pressure",
                "precipitation",
            ):
                if cand.get(field) is None and meteo.get(field) is not None:
                    cand[field] = meteo[field]

            score = self._score_candidate(cand, lat, lon, now)
            if score > -900:
                scored.append((score, cand))

        if not scored:
            return None

        scored.sort(key=lambda item: item[0], reverse=True)
        winner = scored[0][1]
        return winner

    def _score_candidate(
        self,
        cand: dict[str, Any],
        req_lat: float,
        req_lon: float,
        now: datetime,
    ) -> float:
        s_lat = cand.get("station_latitude")
        s_lon = cand.get("station_longitude")
        if s_lat is None or s_lon is None:
            return -1000.0

        dist_km = self._haversine_distance_km(req_lat, req_lon, float(s_lat), float(s_lon))
        if dist_km > settings.NEAREST_STATION_RADIUS_KM:
            return -1000.0

        observed_at: datetime = cand["observed_at"]
        age_minutes = max(0.0, (now - observed_at).total_seconds() / 60.0)

        score = 0.0
        # 1. Приоритет физического датчика над модельной сеткой
        if cand.get("source_type") == "sensor":
            score += 50.0
        else:
            score += 20.0

        # 2. Штраф за возраст наблюдения
        if age_minutes <= 60:
            score += 30.0
        elif age_minutes <= settings.MAX_OBSERVATION_AGE_MINUTES:
            score += 10.0 - (age_minutes / 30.0)
        else:
            # Устаревший датчик уступает актуальной модели, но сохраняется если других нет
            score -= 45.0

        # 3. Наличие PM2.5 и полнота загрязнителей
        if cand.get("pm25") is not None:
            score += 25.0
        else:
            score -= 30.0

        for p in ("pm10", "no2", "co", "o3"):
            if cand.get(p) is not None:
                score += 2.5

        # 4. Близость к пользователю
        score -= dist_km * 0.4
        return score

    # =========================================================
    # 1. OPENAQ V3 (PHYSICAL SENSORS)
    # =========================================================

    async def _fetch_openaq_v3(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
    ) -> Optional[dict[str, Any]]:
        if not settings.OPENAQ_API_KEY:
            return None

        headers = {"X-API-Key": settings.OPENAQ_API_KEY}
        radius_m = int(min(settings.NEAREST_STATION_RADIUS_KM * 1000, 25000))

        try:
            loc_resp = await client.get(
                "https://api.openaq.org/v3/locations",
                params={
                    "coordinates": f"{lat:.5f},{lon:.5f}",
                    "radius": radius_m,
                    "limit": 5,
                },
                headers=headers,
            )
            if loc_resp.status_code != 200:
                return None

            locations = loc_resp.json().get("results") or []
            if not locations:
                return None

            now = datetime.now(timezone.utc)
            best_loc = None
            best_dt = None

            for loc in locations:
                dt_last_raw = (loc.get("datetimeLast") or {}).get("utc")
                if not dt_last_raw:
                    continue
                dt_last = self._parse_iso_utc(dt_last_raw)
                if dt_last is None:
                    continue
                if (now - dt_last).total_seconds() <= settings.MAX_OBSERVATION_AGE_MINUTES * 60:
                    if best_dt is None or dt_last > best_dt:
                        best_dt = dt_last
                        best_loc = loc

            if best_loc is None or best_dt is None:
                return None

            loc_id = best_loc["id"]
            sensor_map: dict[int, str] = {}
            for s in best_loc.get("sensors") or []:
                param_name = ((s.get("parameter") or {}).get("name") or "").lower()
                if param_name in ("pm25", "pm10", "no2", "co", "o3"):
                    sensor_map[s["id"]] = param_name

            latest_resp = await client.get(
                f"https://api.openaq.org/v3/locations/{loc_id}/latest",
                headers=headers,
            )
            if latest_resp.status_code != 200:
                return None

            pollutants: dict[str, Optional[float]] = {
                "pm25": None,
                "pm10": None,
                "no2": None,
                "co": None,
                "o3": None,
            }
            latest_obs_dt = best_dt

            for item in latest_resp.json().get("results") or []:
                sid = item.get("sensorsId")
                param = sensor_map.get(sid)
                val = self._safe_float(item.get("value"))
                if param and val is not None:
                    pollutants[param] = val
                    obs_raw = (item.get("datetime") or {}).get("utc")
                    parsed = self._parse_iso_utc(obs_raw)
                    if parsed and parsed > latest_obs_dt:
                        latest_obs_dt = parsed

            coords = best_loc.get("coordinates") or {}
            s_lat = self._safe_float(coords.get("latitude"))
            s_lon = self._safe_float(coords.get("longitude"))
            if s_lat is None or s_lon is None:
                return None

            return {
                "provider_name": "openaq",
                "source_type": "sensor",
                "external_id": f"openaq_{loc_id}",
                "station_name": best_loc.get("name") or f"OpenAQ Station #{loc_id}",
                "station_latitude": s_lat,
                "station_longitude": s_lon,
                "city": best_loc.get("locality"),
                "country": (best_loc.get("country") or {}).get("code"),
                "observed_at": latest_obs_dt,
                "fetched_at": now,
                **pollutants,
                "provider_aqi": None,
            }
        except Exception as exc:
            logger.warning(f"OpenAQ v3 fetch warning: {exc}")
            return None

    # =========================================================
    # 2. WAQI (PHYSICAL STATIONS + IAQI CONVERSION)
    # =========================================================

    async def _fetch_waqi(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
    ) -> Optional[dict[str, Any]]:
        if not settings.WAQI_API_KEY:
            return None

        try:
            resp = await client.get(
                f"https://api.waqi.info/feed/geo:{lat};{lon}/",
                params={"token": settings.WAQI_API_KEY},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("status") != "ok":
                return None

            data = payload.get("data") or {}
            station_info = data.get("city") or {}
            geo = station_info.get("geo") or []
            if len(geo) < 2:
                return None

            s_lat, s_lon = float(geo[0]), float(geo[1])
            now = datetime.now(timezone.utc)

            # Извлекаем реальное время наблюдения
            time_info = data.get("time") or {}
            observed_at = None
            if time_info.get("iso"):
                observed_at = self._parse_iso_utc(time_info["iso"])
            elif time_info.get("v"):
                try:
                    observed_at = datetime.fromtimestamp(float(time_info["v"]), tz=timezone.utc)
                except (TypeError, ValueError):
                    observed_at = None

            if observed_at is None:
                return None

            iaqi = data.get("iaqi") or {}

            def get_iaqi_val(key: str) -> Optional[float]:
                node = iaqi.get(key)
                if isinstance(node, dict):
                    return self._safe_float(node.get("v"))
                return None

            pm25 = iaqi_to_ugm3("pm25", get_iaqi_val("pm25"))
            pm10 = iaqi_to_ugm3("pm10", get_iaqi_val("pm10"))
            no2 = iaqi_to_ugm3("no2", get_iaqi_val("no2"))
            co = iaqi_to_ugm3("co", get_iaqi_val("co"))
            o3 = iaqi_to_ugm3("o3", get_iaqi_val("o3"))

            station_id = data.get("idx")
            external_id = (
                f"waqi_{station_id}"
                if station_id is not None
                else f"waqi_{s_lat:.5f}_{s_lon:.5f}"
            )

            return {
                "provider_name": "waqi",
                "source_type": "sensor",
                "external_id": external_id,
                "station_name": station_info.get("name") or "WAQI Station",
                "station_latitude": s_lat,
                "station_longitude": s_lon,
                "city": None,
                "country": None,
                "observed_at": observed_at,
                "fetched_at": now,
                "pm25": pm25,
                "pm10": pm10,
                "no2": no2,
                "co": co,
                "o3": o3,
                "temperature": get_iaqi_val("t"),
                "humidity": get_iaqi_val("h"),
                "wind_speed": get_iaqi_val("w"),
                "pressure": get_iaqi_val("p"),
                "provider_aqi": self._safe_float(data.get("aqi")),
            }
        except Exception as exc:
            logger.warning(f"WAQI fetch warning: {exc}")
            return None

    # =========================================================
    # 3. OPENWEATHER (MODELED GRID FALLBACK)
    # =========================================================

    async def _fetch_openweather(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
    ) -> Optional[dict[str, Any]]:
        if not settings.OPENWEATHER_API_KEY:
            return None

        try:
            air_resp = await client.get(
                "https://api.openweathermap.org/data/2.5/air_pollution",
                params={
                    "lat": lat,
                    "lon": lon,
                    "appid": settings.OPENWEATHER_API_KEY,
                },
            )
            air_resp.raise_for_status()
            air_items = air_resp.json().get("list") or []
            if not air_items:
                return None

            air_item = air_items[0]
            components = air_item.get("components") or {}
            now = datetime.now(timezone.utc)

            # Реальное время модели из dt
            dt_unix = air_item.get("dt")
            observed_at = (
                datetime.fromtimestamp(float(dt_unix), tz=timezone.utc)
                if dt_unix is not None
                else now
            )

            weather_resp = await client.get(
                "https://api.openweathermap.org/data/2.5/weather",
                params={
                    "lat": lat,
                    "lon": lon,
                    "appid": settings.OPENWEATHER_API_KEY,
                    "units": "metric",
                },
            )
            weather_payload = weather_resp.json() if weather_resp.status_code == 200 else {}
            main = weather_payload.get("main") or {}
            wind = weather_payload.get("wind") or {}
            city_name = weather_payload.get("name") or "Grid Location"
            country = (weather_payload.get("sys") or {}).get("country")

            grid_lat = round(float(lat), 3)
            grid_lon = round(float(lon), 3)

            return {
                "provider_name": "openweather",
                "source_type": "modeled",
                "external_id": f"openweather_grid_{grid_lat}_{grid_lon}",
                "station_name": f"OpenWeather Grid - {city_name}",
                "station_latitude": grid_lat,
                "station_longitude": grid_lon,
                "city": city_name,
                "country": country,
                "observed_at": observed_at,
                "fetched_at": now,
                "pm25": self._safe_float(components.get("pm2_5")),
                "pm10": self._safe_float(components.get("pm10")),
                "no2": self._safe_float(components.get("no2")),
                "co": self._safe_float(components.get("co")),
                "o3": self._safe_float(components.get("o3")),
                "temperature": self._safe_float(main.get("temp")),
                "humidity": self._safe_float(main.get("humidity")),
                "wind_speed": self._safe_float(wind.get("speed")),
                "wind_direction": self._safe_float(wind.get("deg")),
                "pressure": self._safe_float(main.get("pressure")),
                "provider_aqi": self._safe_float((air_item.get("main") or {}).get("aqi")),
            }
        except Exception as exc:
            logger.warning(f"OpenWeather fetch warning: {exc}")
            return None

    # =========================================================
    # 4. OPEN-METEO CURRENT WEATHER (FREE, NO KEY)
    # =========================================================

    async def _fetch_open_meteo_current(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
    ) -> dict[str, Optional[float]]:
        try:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,precipitation,surface_pressure,wind_speed_10m,wind_direction_10m",
                    "wind_speed_unit": "ms",
                },
            )
            if resp.status_code != 200:
                return {}
            curr = resp.json().get("current") or {}
            return {
                "temperature": self._safe_float(curr.get("temperature_2m")),
                "humidity": self._safe_float(curr.get("relative_humidity_2m")),
                "precipitation": self._safe_float(curr.get("precipitation")),
                "pressure": self._safe_float(curr.get("surface_pressure")),
                "wind_speed": self._safe_float(curr.get("wind_speed_10m")),
                "wind_direction": self._safe_float(curr.get("wind_direction_10m")),
            }
        except Exception:
            return {}

    # =========================================================
    # DATABASE WRITE WITH DEDUPLICATION
    # =========================================================

    def _write_to_database(
        self,
        raw_data: dict[str, Any],
        requested_lat: float,
        requested_lon: float,
        fallback_city_name: Optional[str],
    ) -> EnvironmentalStation:
        external_id = raw_data["external_id"]
        provider_name = raw_data["provider_name"]
        source_type = raw_data.get("source_type", "unknown")
        observed_at: datetime = raw_data["observed_at"]
        fetched_at: datetime = raw_data.get("fetched_at") or datetime.now(timezone.utc)

        station = (
            self.db.query(EnvironmentalStation)
            .filter(EnvironmentalStation.external_id == external_id)
            .first()
        )

        s_lat = float(raw_data.get("station_latitude") or requested_lat)
        s_lon = float(raw_data.get("station_longitude") or requested_lon)
        wkt_point = f"POINT({s_lon} {s_lat})"
        city = raw_data.get("city") or fallback_city_name

        if station is None:
            station = EnvironmentalStation(
                external_id=external_id,
                name=raw_data.get("station_name") or "Environmental source",
                city=city,
                country=raw_data.get("country"),
                provider=provider_name,
                source_type=source_type,
                latitude=s_lat,
                longitude=s_lon,
                geom=WKTElement(wkt_point, srid=4326),
                is_active=True,
                last_requested_at=fetched_at,
                last_successful_update=fetched_at,
            )
            self.db.add(station)
            self.db.flush()
        else:
            station.name = raw_data.get("station_name") or station.name
            if city is not None:
                station.city = city
            if raw_data.get("country") is not None:
                station.country = raw_data.get("country")
            station.provider = provider_name
            if hasattr(station, "source_type"):
                station.source_type = source_type
            station.latitude = s_lat
            station.longitude = s_lon
            station.geom = WKTElement(wkt_point, srid=4326)
            station.is_active = True
            station.last_requested_at = fetched_at
            station.last_successful_update = fetched_at

        # Дедупликация по точному времени наблюдения observed_at
        existing = (
            self.db.query(StationMeasurement)
            .filter(
                StationMeasurement.station_id == station.id,
                StationMeasurement.observed_at == observed_at,
            )
            .first()
        )

        if existing is None:
            measurement = StationMeasurement(
                station_id=station.id,
                timestamp=observed_at,
                observed_at=observed_at,
                fetched_at=fetched_at,
                source_provider=provider_name,
                source_type=source_type,
                provider_aqi=raw_data.get("provider_aqi"),
                pm25=raw_data.get("pm25"),
                pm10=raw_data.get("pm10"),
                no2=raw_data.get("no2"),
                co=raw_data.get("co"),
                o3=raw_data.get("o3"),
                temperature=raw_data.get("temperature"),
                humidity=raw_data.get("humidity"),
                wind_speed=raw_data.get("wind_speed"),
                wind_direction=raw_data.get("wind_direction"),
                pressure=raw_data.get("pressure"),
                precipitation=raw_data.get("precipitation"),
            )
            self.db.add(measurement)

        self.db.commit()
        self.db.refresh(station)
        return station

    # =========================================================
    # HELPERS
    # =========================================================

    @staticmethod
    def _parse_iso_utc(raw_str: Optional[str]) -> Optional[datetime]:
        if not raw_str or not isinstance(raw_str, str):
            return None
        try:
            dt = datetime.fromisoformat(raw_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None

    @staticmethod
    def _haversine_distance_km(
        lat1: float,
        lon1: float,
        lat2: float,
        lon2: float,
    ) -> float:
        earth_radius_km = 6371.0088
        lat1_rad, lon1_rad = radians(lat1), radians(lon1)
        lat2_rad, lon2_rad = radians(lat2), radians(lon2)
        delta_lat = lat2_rad - lat1_rad
        delta_lon = lon2_rad - lon1_rad
        a = (
            sin(delta_lat / 2) ** 2
            + cos(lat1_rad) * cos(lat2_rad) * sin(delta_lon / 2) ** 2
        )
        a = min(1.0, max(0.0, a))
        return earth_radius_km * 2 * atan2(sqrt(a), sqrt(1 - a))

    @staticmethod
    def _safe_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        if result < 0:
            return None
        return result