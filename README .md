# AIRPredict

AIRPredict is a location-aware air quality intelligence platform that turns environmental data into clear, local insights.

It detects the user's location, identifies a relevant environmental data source, shows current pollution and weather conditions, and generates a 72-hour baseline forecast.

## Features

- User geolocation
- Local environmental source matching
- PM2.5, PM10, NO2, CO and O3 data
- Temperature, humidity and wind data
- AQI calculation
- 72-hour baseline forecast
- Source location map
- Automatic backend data refresh
- Bishkek demo fallback

## How it works

1. AIRPredict gets the user's coordinates.
2. It searches for a relevant nearby environmental source.
3. Pollution and weather data are collected and stored.
4. The platform generates a short-term environmental forecast.
5. The frontend presents the results in a visual dashboard.

## Tech Stack

### Frontend
- Next.js
- React
- TypeScript
- OpenStreetMap

### Backend
- FastAPI
- Python
- SQLAlchemy
- APScheduler
- NumPy

### Database
- PostgreSQL
- Supabase
- PostGIS

## Main API endpoints

```text
GET /health
GET /api/v1/gis/nearby
GET /api/v1/analytics/latest/{station_id}
GET /api/v1/analytics/station-trend/{station_id}
GET /api/v1/analytics/forecast/{station_id}

Forecasting

The current AIRPredict version uses a baseline environmental forecasting engine based on recent pollution history and local environmental factors.

The current forecast should not be considered a fully trained production machine-learning model.

Future versions may include trained ML forecasting models using larger historical datasets.

Running locally

Backend:

cd Backend
python -m uvicorn app.main:app --reload

Frontend:

cd Frontend
npm install
npm run dev

Frontend:

http://localhost:3000

Backend API:

http://127.0.0.1:8000

Vision

AIRPredict aims to make local environmental information easier to understand and more useful for everyday decisions.

Author

Baiel Tashtanaliev

AIRPredict — 2026