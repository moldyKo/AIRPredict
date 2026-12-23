from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.gis_models import (
    EnvironmentalStation,
    StationMeasurement,
)
from app.services.aqi_calculator import calculate_us_epa_aqi
from app.services.ml_engine import EnvironmentalMLEngine
from app.services.pipeline_service import ProductionDataPipeline
from app.services.station_service import StationService


router = APIRouter()


@router.get("/nearby")
async def get_nearest_station(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    db: Session = Depends(get_db),
):
    station_service = StationService(db)
    now = datetime.now(timezone.utc)

    station, distance_km = station_service.find_nearest_station(lat=lat, lon=lon)
    source_was_created = False
    refreshed_live = False

    needs_refresh = station is None
    latest_measurement = None

    if station is not None:
        latest_measurement = (
            db.query(StationMeasurement)
            .filter(StationMeasurement.station_id == station.id)
            .order_by(StationMeasurement.observed_at.desc().nullslast(), StationMeasurement.timestamp.desc())
            .first()
        )
        if latest_measurement is None:
            needs_refresh = True
        else:
            obs_time = latest_measurement.observed_at or latest_measurement.timestamp
            age_minutes = (now - obs_time).total_seconds() / 60.0
            if age_minutes > settings.CACHE_FRESHNESS_MINUTES:
                needs_refresh = True

    if needs_refresh:
        pipeline = ProductionDataPipeline(db)
        updated_station = await pipeline.run_pipeline_for_coordinate(
            lat=lat,
            lon=lon,
            city_name=None,
        )
        if updated_station is not None:
            refreshed_live = True
            if station is None:
                source_was_created = True
            station, distance_km = station_service.find_nearest_station(lat=lat, lon=lon)

    if station is None:
        raise HTTPException(
            status_code=503,
            detail="No nearby environmental monitoring source could provide data.",
        )

    station.last_requested_at = now
    station.is_active = True
    try:
        db.commit()
        db.refresh(station)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Could not update station state.")

    latest_measurement = (
        db.query(StationMeasurement)
        .filter(StationMeasurement.station_id == station.id)
        .order_by(StationMeasurement.observed_at.desc().nullslast(), StationMeasurement.timestamp.desc())
        .first()
    )

    obs_time = (
        (latest_measurement.observed_at or latest_measurement.timestamp)
        if latest_measurement is not None
        else None
    )
    age_minutes = round((now - obs_time).total_seconds() / 60.0, 1) if obs_time else None
    is_stale = (
        age_minutes is not None
        and age_minutes > settings.MAX_OBSERVATION_AGE_MINUTES
    )

    aqi_info = (
        calculate_us_epa_aqi(
            pm25=latest_measurement.pm25,
            pm10=latest_measurement.pm10,
            no2=latest_measurement.no2,
            co=latest_measurement.co,
            o3=latest_measurement.o3,
        )
        if latest_measurement is not None
        else None
    )

    forecast_generated = False
    forecast_points = 0
    if latest_measurement is not None and latest_measurement.pm25 is not None:
        try:
            ml_engine = EnvironmentalMLEngine(db)
            predictions = await ml_engine.generate_168h_forecast(station_id=station.id)
            forecast_points = len(predictions)
            forecast_generated = forecast_points > 0
        except Exception:
            db.rollback()

    latest_source_type = (
        getattr(latest_measurement, "source_type", None)
        if latest_measurement is not None
        else None
    )
    provider_lower = (getattr(station, "provider", None) or "").lower()
    station_source_type = (
        getattr(station, "source_type", None)
        or latest_source_type
        or ("physical_sensor" if provider_lower in {"openaq", "waqi"} else "modeled")
    )

    return {
        "source": {
            "id": station.id,
            "external_id": station.external_id,
            "name": station.name,
            "city": station.city,
            "country": station.country,
            "provider": station.provider,
            "source_type": station_source_type,
            "latitude": station.latitude,
            "longitude": station.longitude,
            "distance_km": round(distance_km, 2) if distance_km is not None else None,
            "last_successful_update": station.last_successful_update,
        },
        "latest_measurement": (
            {
                "timestamp": obs_time,
                "observed_at": obs_time,
                "fetched_at": latest_measurement.fetched_at,
                "age_minutes": age_minutes,
                "is_stale": is_stale,
                "source_type": latest_source_type or station_source_type,
                "aqi": aqi_info.aqi if aqi_info else None,
                "dominant_pollutant": aqi_info.dominant_pollutant if aqi_info else None,
                "aqi_basis": aqi_info.basis_label if aqi_info else None,
                "pm25": latest_measurement.pm25,
                "pm10": latest_measurement.pm10,
                "no2": latest_measurement.no2,
                "co": latest_measurement.co,
                "o3": latest_measurement.o3,
                "temperature": latest_measurement.temperature,
                "humidity": latest_measurement.humidity,
                "wind_speed": latest_measurement.wind_speed,
                "wind_direction": latest_measurement.wind_direction,
                "pressure": latest_measurement.pressure,
            }
            if latest_measurement is not None
            else None
        ),
        "forecast": {
            "generated": forecast_generated,
            "points_created": forecast_points,
        },
        "meta": {
            "source_was_created": source_was_created,
            "refreshed_live": refreshed_live,
        },
    }