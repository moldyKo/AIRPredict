from geoalchemy2.functions import ST_DistanceSphere
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.gis_models import EnvironmentalStation

MODELED_RADIUS_KM = 4.0  # отдельные районы внутри города получат свои точки сетки


class StationService:
    def __init__(self, db: Session):
        self.db = db

    def find_nearest_station(
        self,
        lat: float,
        lon: float,
    ):
        """
        Find the nearest active station within appropriate radius:
        - Physical sensors: up to settings.NEAREST_STATION_RADIUS_KM (e.g. 25 km)
        - Modeled grid points: up to MODELED_RADIUS_KM (4 km)
        """
        user_point = f"SRID=4326;POINT({lon} {lat})"

        distance_expression = ST_DistanceSphere(
            EnvironmentalStation.geom,
            user_point,
        )

        # Берём 5 ближайших кандидатов, чтобы приоритетно выбрать физический датчик
        # или близкую модельную точку
        candidates = (
            self.db.query(
                EnvironmentalStation,
                distance_expression.label("distance_meters"),
            )
            .filter(EnvironmentalStation.is_active.is_(True))
            .order_by(distance_expression.asc())
            .limit(5)
            .all()
        )

        if not candidates:
            return None, None

        nearest_physical = None
        nearest_modeled = None

        for station, distance_meters in candidates:
            distance_km = float(distance_meters) / 1000.0
            is_physical = getattr(station, "source_type", None) == "physical_sensor" or (station.provider or "").lower() in {"openaq", "waqi"}

            if is_physical and distance_km <= settings.NEAREST_STATION_RADIUS_KM:
                if nearest_physical is None or distance_km < nearest_physical[1]:
                    nearest_physical = (station, round(distance_km, 2))
            elif not is_physical and distance_km <= MODELED_RADIUS_KM:
                if nearest_modeled is None or distance_km < nearest_modeled[1]:
                    nearest_modeled = (station, round(distance_km, 2))

        if nearest_physical is not None:
            return nearest_physical

        if nearest_modeled is not None:
            return nearest_modeled

        return None, None