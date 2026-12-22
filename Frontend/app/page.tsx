"use client";

import { useEffect, useMemo, useRef, useState } from "react";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "https://airpredict.onrender.com";

const BISHKEK = {
  lat: 42.8746,
  lon: 74.5698,
};

const REQUEST_TIMEOUT_MS = 18000;
const RETRY_DELAYS_MS = [0, 3000, 7000, 12000];
const KEY_HORIZONS = [1, 6, 12, 24, 48, 72, 168];

type Source = {
  id: number;
  external_id: string;
  name: string;
  city: string | null;
  country: string | null;
  provider: string;
  source_type?: string | null;
  latitude: number;
  longitude: number;
  distance_km: number | null;
  last_successful_update: string | null;
};

type Measurement = {
  timestamp?: string | null;
  observed_at?: string | null;
  fetched_at?: string | null;
  source_provider?: string | null;
  source_type?: string | null;
  is_stale?: boolean | null;
  aqi?: number | null;
  dominant_pollutant?: string | null;
  pm25: number | null;
  pm10: number | null;
  no2: number | null;
  co: number | null;
  o3: number | null;
  temperature: number | null;
  humidity: number | null;
  wind_speed: number | null;
};

type NearbyResponse = {
  source: Source;
  latest_measurement: Measurement | null;
  forecast: {
    generated: boolean;
    points_created: number;
  };
  meta: {
    source_was_created: boolean;
  };
};

type ForecastPoint = {
  target_time: string;
  horizon_hours: number;
  predicted_aqi: number | null;
  predicted_pm25: number | null;
  predicted_pm10: number | null;
  predicted_no2: number | null;
  predicted_co: number | null;
  predicted_o3: number | null;
  confidence_score: number | null;
  ci_lower: number | null;
  ci_upper: number | null;
};

type ForecastResponse = {
  station: {
    id: number;
    name: string;
    city: string | null;
    country: string | null;
    provider: string;
    source_type?: string | null;
  };
  generated_at: string | null;
  model: {
    name: string;
    version: string | null;
  } | null;
  predictions: ForecastPoint[];
};

function fallbackPm25ToAQI(pm25: number | null): number | null {
  if (pm25 === null || pm25 === undefined) {
    return null;
  }

  const breakpoints = [
    [0.0, 9.0, 0, 50],
    [9.1, 35.4, 51, 100],
    [35.5, 55.4, 101, 150],
    [55.5, 125.4, 151, 200],
    [125.5, 225.4, 201, 300],
    [225.5, 325.4, 301, 500],
  ];

  for (const [cLow, cHigh, iLow, iHigh] of breakpoints) {
    if (pm25 >= cLow && pm25 <= cHigh) {
      return Math.round(
        ((iHigh - iLow) / (cHigh - cLow)) * (pm25 - cLow) + iLow
      );
    }
  }

  return 500;
}

function getAQIState(aqi: number | null) {
  if (aqi === null) {
    return {
      label: "No data",
      className: "neutral",
      message: "Waiting for environmental data.",
    };
  }

  if (aqi <= 50) {
    return {
      label: "Good",
      className: "good",
      message: "Air quality is satisfactory with minimal health risk.",
    };
  }

  if (aqi <= 100) {
    return {
      label: "Moderate",
      className: "moderate",
      message: "Air quality is acceptable for most people.",
    };
  }

  if (aqi <= 150) {
    return {
      label: "Sensitive Groups",
      className: "elevated",
      message: "Sensitive groups may experience mild respiratory effects.",
    };
  }

  if (aqi <= 200) {
    return {
      label: "Unhealthy",
      className: "high",
      message: "Everyone may begin to experience health effects.",
    };
  }

  return {
    label: "Very Unhealthy",
    className: "high",
    message: "Health alert: prolonged outdoor exertion should be avoided.",
  };
}

function formatValue(
  value: number | null | undefined,
  digits = 1
): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }

  return value.toFixed(digits);
}

function formatUpdatedAt(
  value: string | null | undefined
): string {
  if (!value) {
    return "Not available";
  }

  try {
    return new Intl.DateTimeFormat("en", {
      hour: "2-digit",
      minute: "2-digit",
      day: "numeric",
      month: "short",
    }).format(new Date(value));
  } catch {
    return "Recently";
  }
}

function formatModelLabel(modelName?: string | null): string {
  if (!modelName) {
    return "Adaptive ML Engine";
  }

  const map: Record<string, string> = {
    diurnal_baseline: "Diurnal Persistence Baseline",
    persistence_baseline: "Persistence Baseline",
    ridge_regression: "Ridge Multi-Horizon ML",
    hist_gradient_boosting: "Gradient Boosting ML",
    environmental_baseline: "Adaptive ML Engine",
  };

  return map[modelName] || modelName.replace(/_/g, " ");
}

function formatSourceType(sourceType?: string | null): {
  label: string;
  isPhysical: boolean;
} {
  if (sourceType === "physical_sensor") {
    return {
      label: "Physical Ground Sensor",
      isPhysical: true,
    };
  }

  return {
    label: "Atmospheric Grid Model",
    isPhysical: false,
  };
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

async function fetchWithTimeout(
  url: string,
  options: RequestInit = {},
  timeoutMs = REQUEST_TIMEOUT_MS
): Promise<Response> {
  const controller = new AbortController();

  const timeoutId = window.setTimeout(() => {
    controller.abort();
  }, timeoutMs);

  try {
    return await fetch(url, {
      ...options,
      signal: controller.signal,
    });
  } finally {
    window.clearTimeout(timeoutId);
  }
}

function getForecastStatus(
  forecastCount: number,
  loading: boolean,
  error: string | null
): string {
  if (forecastCount > 0) {
    return `${forecastCount}h active`;
  }

  if (loading) {
    return "Loading";
  }

  if (error) {
    return "Unavailable";
  }

  return "Pending";
}

export default function Home() {
  const [nearby, setNearby] = useState<NearbyResponse | null>(null);
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [locationLabel, setLocationLabel] = useState("Locating you...");
  const [usingDemo, setUsingDemo] = useState(false);
  const [attemptText, setAttemptText] = useState(
    "Connecting to environmental data..."
  );

  const startupLoadedRef = useRef(false);
  const requestIdRef = useRef(0);

  async function loadData(
    latitude: number,
    longitude: number,
    demo = false
  ) {
    const requestId = ++requestIdRef.current;

    setLoading(true);
    setError(null);
    setUsingDemo(demo);
    setAttemptText("Connecting to environmental data...");

    for (let attempt = 0; attempt < RETRY_DELAYS_MS.length; attempt++) {
      if (requestId !== requestIdRef.current) {
        return;
      }

      const delay = RETRY_DELAYS_MS[attempt];

      if (delay > 0) {
        setAttemptText(
          `Waking up environmental services... Retry ${attempt} of ${
            RETRY_DELAYS_MS.length - 1
          }`
        );
        await wait(delay);
      } else {
        setAttemptText("Connecting to environmental data...");
      }

      if (requestId !== requestIdRef.current) {
        return;
      }

      try {
        const nearbyResponse = await fetchWithTimeout(
          `${API_URL}/api/v1/gis/nearby?lat=${latitude}&lon=${longitude}`,
          {
            cache: "no-store",
          }
        );

        if (!nearbyResponse.ok) {
          throw new Error(
            `Nearby API failed with status ${nearbyResponse.status}`
          );
        }

        const nearbyData: NearbyResponse = await nearbyResponse.json();

        if (requestId !== requestIdRef.current) {
          return;
        }

        setNearby(nearbyData);

        const stationId = nearbyData.source.id;

        try {
          const forecastResponse = await fetchWithTimeout(
            `${API_URL}/api/v1/analytics/forecast/${stationId}?hours=168`,
            {
              cache: "no-store",
            }
          );

          if (forecastResponse.ok) {
            const forecastData: ForecastResponse =
              await forecastResponse.json();

            if (requestId === requestIdRef.current) {
              setForecast(forecastData);
            }
          } else {
            setForecast(null);
          }
        } catch (forecastError) {
          console.error(
            "AIRPredict forecast request failed:",
            forecastError
          );
          setForecast(null);
        }

        const city = nearbyData.source.city || "Detected location";
        const country = nearbyData.source.country
          ? `, ${nearbyData.source.country}`
          : "";

        setLocationLabel(`${city}${country}`);
        setError(null);
        setLoading(false);
        setAttemptText("Connected");

        return;
      } catch (err) {
        console.error(
          `AIRPredict request attempt ${attempt + 1} failed:`,
          err
        );

        if (attempt === RETRY_DELAYS_MS.length - 1) {
          setError(
            "Environmental data is temporarily unavailable. The service may be waking up. Please try again shortly."
          );
          setLoading(false);
          setAttemptText("Connection temporarily unavailable");
        }
      }
    }
  }

  function useMyLocation() {
    setLoading(true);
    setError(null);
    setLocationLabel("Locating you...");
    setAttemptText("Detecting your location...");

    if (!navigator.geolocation) {
      setLocationLabel("Bishkek, KG");
      void loadData(BISHKEK.lat, BISHKEK.lon, true);
      return;
    }

    navigator.geolocation.getCurrentPosition(
      (position) => {
        void loadData(
          position.coords.latitude,
          position.coords.longitude,
          false
        );
      },
      () => {
        setLocationLabel("Bishkek, KG");
        void loadData(BISHKEK.lat, BISHKEK.lon, true);
      },
      {
        enableHighAccuracy: true,
        timeout: 10000,
        maximumAge: 60000,
      }
    );
  }

  function loadBishkek() {
    setLocationLabel("Bishkek, KG");
    void loadData(BISHKEK.lat, BISHKEK.lon, true);
  }

  useEffect(() => {
    if (startupLoadedRef.current) {
      return;
    }

    startupLoadedRef.current = true;
    useMyLocation();
  }, []);

  const measurement = nearby?.latest_measurement || null;

  const currentAQI =
    measurement?.aqi !== null && measurement?.aqi !== undefined
      ? Math.round(measurement.aqi)
      : fallbackPm25ToAQI(measurement?.pm25 ?? null);

  const aqiState = getAQIState(currentAQI);

  const sourceTypeMeta = formatSourceType(
    measurement?.source_type || nearby?.source.source_type
  );

  const activeProvider =
    measurement?.source_provider || nearby?.source.provider || "Connecting";

  const observedTimestamp =
    measurement?.observed_at ||
    measurement?.timestamp ||
    nearby?.source.last_successful_update;

  const forecastPoints = useMemo(() => {
    const raw = forecast?.predictions || [];
    return [...raw].sort((a, b) => a.horizon_hours - b.horizon_hours);
  }, [forecast]);

  const highlightedForecastPoints = useMemo(() => {
    if (!forecastPoints.length) {
      return [];
    }

    const filtered = forecastPoints.filter((pt) =>
      KEY_HORIZONS.includes(pt.horizon_hours)
    );

    if (filtered.length >= 4) {
      return filtered;
    }

    const step = Math.max(1, Math.floor(forecastPoints.length / 7));
    return forecastPoints.filter((_, idx) => idx % step === 0).slice(0, 7);
  }, [forecastPoints]);

  const { chartLinePoints, chartAreaPoints, ciBandPoints } = useMemo(() => {
    if (!forecastPoints.length) {
      return { chartLinePoints: "", chartAreaPoints: "", ciBandPoints: "" };
    }

    const allNumbers: number[] = [];
    for (const item of forecastPoints) {
      if (item.predicted_aqi !== null) allNumbers.push(item.predicted_aqi);
      if (item.ci_lower !== null) allNumbers.push(item.ci_lower);
      if (item.ci_upper !== null) allNumbers.push(item.ci_upper);
    }

    if (!allNumbers.length) {
      return { chartLinePoints: "", chartAreaPoints: "", ciBandPoints: "" };
    }

    const min = Math.min(...allNumbers);
    const max = Math.max(...allNumbers);
    const width = 600;
    const height = 180;

    const toY = (val: number) => {
      const normalized = max === min ? 0.5 : (val - min) / (max - min);
      return height - normalized * (height - 40) - 20;
    };

    const lineCoords: string[] = [];
    const upperCoords: string[] = [];
    const lowerCoords: string[] = [];

    forecastPoints.forEach((item, index) => {
      const x =
        (index / Math.max(forecastPoints.length - 1, 1)) * width;
      const val = item.predicted_aqi ?? min;
      const upper = item.ci_upper ?? val;
      const lower = item.ci_lower ?? val;

      lineCoords.push(`${x.toFixed(1)},${toY(val).toFixed(1)}`);
      upperCoords.push(`${x.toFixed(1)},${toY(upper).toFixed(1)}`);
      lowerCoords.unshift(`${x.toFixed(1)},${toY(lower).toFixed(1)}`);
    });

    const lineStr = lineCoords.join(" ");

    return {
      chartLinePoints: lineStr,
      chartAreaPoints: `0,180 ${lineStr} 600,180`,
      ciBandPoints: `${upperCoords.join(" ")} ${lowerCoords.join(" ")}`,
    };
  }, [forecastPoints]);

  const mapEmbedUrl = useMemo(() => {
    const lat = nearby?.source.latitude ?? BISHKEK.lat;
    const lon = nearby?.source.longitude ?? BISHKEK.lon;

    const left = lon - 0.06;
    const right = lon + 0.06;
    const top = lat + 0.03;
    const bottom = lat - 0.03;

    return (
      "https://www.openstreetmap.org/export/embed.html" +
      `?bbox=${left}%2C${bottom}%2C${right}%2C${top}` +
      `&layer=mapnik` +
      `&marker=${lat}%2C${lon}`
    );
  }, [nearby]);

  return (
    <main className="site-shell">
      <div className="bg-orb orb-one" />
      <div className="bg-orb orb-two" />
      <div className="bg-grid" />

      <nav className="navbar">
        <div className="logo-area">
          <div className="logo-symbol">
            <span />
            A
          </div>

          <div>
            <strong>AIRPredict</strong>
            <small>Air quality intelligence</small>
          </div>
        </div>

        <div className="nav-right">
          <div className="live-indicator">
            <span />
            24/7 Pipeline Active
          </div>

          <div className="location-chip">
            <LocationIcon />
            {locationLabel}
          </div>
        </div>
      </nav>

      <section className="hero">
        <div className="hero-copy">
          <div className="hero-tag">
            <span />
            LOCATION-AWARE ATMOSPHERIC INSIGHT
          </div>

          <h1>
            Clean data for
            <br />
            <span>the air around you.</span>
          </h1>

          <p className="hero-lead">
            AIRPredict combines ground sensors, atmospheric grids, and adaptive
            machine learning into transparent US EPA air-quality insights and
            7-day forecasts.
          </p>

          <div className="hero-actions">
            <button className="button-primary" onClick={useMyLocation}>
              <LocationIcon />
              Use my location
            </button>

            <button className="button-secondary" onClick={loadBishkek}>
              Bishkek baseline
              <ArrowIcon />
            </button>
          </div>

          <div className="hero-proof">
            <div>
              <strong>168h (7d)</strong>
              <span>adaptive ML horizon</span>
            </div>

            <div>
              <strong>US EPA</strong>
              <span>multi-pollutant AQI</span>
            </div>

            <div>
              <strong>Verified</strong>
              <span>source transparency</span>
            </div>
          </div>
        </div>

        <div className="hero-visual">
          <div className={`air-card ${aqiState.className}`}>
            <div className="air-card-top">
              <div>
                <span className="micro-label">CURRENT AIR QUALITY</span>

                <p>
                  {nearby?.source.city ||
                    (usingDemo ? "Bishkek" : "Your location")}
                </p>
              </div>

              <div className="live-badge">
                <span />
                {measurement?.is_stale ? "DELAYED" : "LIVE"}
              </div>
            </div>

            <div className="badge-row">
              <span
                className={`source-type-badge ${
                  sourceTypeMeta.isPhysical ? "physical" : "modeled"
                }`}
              >
                {sourceTypeMeta.label}
              </span>

              {measurement?.is_stale && (
                <span className="stale-badge">
                  ⚠ Stale sensor reading (&gt;3h old)
                </span>
              )}
            </div>

            <div className="aqi-main">
              <div className="aqi-value">
                {loading ? (
                  <div className="skeleton-value" />
                ) : (
                  currentAQI ?? "—"
                )}
              </div>

              <div className="aqi-info">
                <strong>{loading ? "Connecting" : aqiState.label}</strong>
                <span>
                  US EPA AQI
                  {measurement?.dominant_pollutant
                    ? ` · ${measurement.dominant_pollutant.toUpperCase()}`
                    : ""}
                </span>
              </div>
            </div>

            <p className="aqi-message">
              {loading ? attemptText : error ? error : aqiState.message}
            </p>

            <div className="mini-metrics">
              <div>
                <span>PM2.5</span>
                <strong>{formatValue(measurement?.pm25)}</strong>
                <small>µg/m³</small>
              </div>

              <div>
                <span>Temperature</span>
                <strong>{formatValue(measurement?.temperature)}</strong>
                <small>°C</small>
              </div>

              <div>
                <span>Wind</span>
                <strong>{formatValue(measurement?.wind_speed)}</strong>
                <small>m/s</small>
              </div>
            </div>

            <div className="air-card-footer">
              <span>Provider: {activeProvider.toUpperCase()}</span>
              <span>Observed {formatUpdatedAt(observedTimestamp)}</span>
            </div>
          </div>

          <div className="floating-card floating-card-one">
            <div className="floating-icon">
              <ForecastIcon />
            </div>

            <div>
              <span>ML Forecast Engine</span>
              <strong>
                {forecastPoints.length > 0
                  ? `${forecastPoints.length}h horizon ready`
                  : "Computing trajectory"}
              </strong>
            </div>
          </div>

          <div className="floating-card floating-card-two">
            <div className="floating-dot" />

            <div>
              <span>Data provenance</span>
              <strong>{sourceTypeMeta.label}</strong>
            </div>
          </div>
        </div>
      </section>

      {error && !loading && (
        <div className="notice-bar">
          <div>
            <strong>Environmental service temporarily unavailable</strong>
            <span>{error}</span>
          </div>

          <button onClick={loadBishkek}>Retry</button>
        </div>
      )}

      <section className="stats-strip">
        <StatPill
          label="US EPA AQI"
          value={currentAQI !== null ? String(currentAQI) : "—"}
        />

        <StatPill
          label="PM2.5"
          value={`${formatValue(measurement?.pm25)} µg/m³`}
        />

        <StatPill
          label="Humidity"
          value={`${formatValue(measurement?.humidity, 0)}%`}
        />

        <StatPill
          label="Forecast Horizon"
          value={
            forecastPoints.length > 0
              ? `${forecastPoints.length} hours`
              : "168 hours"
          }
        />
      </section>

      <section className="dashboard-section">
        <div className="section-header">
          <div>
            <span className="section-kicker">
              LIVE ENVIRONMENTAL SNAPSHOT
            </span>

            <h2>Your air, decoded.</h2>
          </div>

          <p>
            Current pollution and meteorological indicators matched to the most
            reliable nearby source ({activeProvider.toUpperCase()}).
          </p>
        </div>

        <div className="metric-grid">
          <Metric
            label="PM2.5"
            value={formatValue(measurement?.pm25)}
            unit="µg/m³"
            description="Fine inhalable particles"
          />

          <Metric
            label="PM10"
            value={formatValue(measurement?.pm10)}
            unit="µg/m³"
            description="Coarse particulate matter"
          />

          <Metric
            label="NO₂"
            value={formatValue(measurement?.no2)}
            unit="µg/m³"
            description="Nitrogen dioxide"
          />

          <Metric
            label="O₃"
            value={formatValue(measurement?.o3)}
            unit="µg/m³"
            description="Ground-level ozone"
          />

          <Metric
            label="CO"
            value={formatValue(measurement?.co)}
            unit="µg/m³"
            description="Carbon monoxide"
          />

          <Metric
            label="Humidity"
            value={formatValue(measurement?.humidity, 0)}
            unit="%"
            description="Relative air humidity"
          />
        </div>
      </section>

      <section className="forecast-section">
        <div className="section-header">
          <div>
            <span className="section-kicker">PREDICTIVE LAYER</span>

            <h2>What happens next?</h2>
          </div>

          <p>
            A 168-hour (7-day) adaptive forecast with confidence bounds
            generated from historical trajectories and local weather features.
          </p>
        </div>

        <div className="forecast-panel">
          <div className="chart-column">
            <div className="chart-heading">
              <div>
                <span>7-DAY AQI TRAJECTORY</span>
                <strong>
                  Next {forecastPoints.length || 168} hours
                </strong>
              </div>

              <div className="model-chip">
                {formatModelLabel(forecast?.model?.name)}
              </div>
            </div>

            {forecastPoints.length > 0 ? (
              <>
                <div className="chart-wrapper">
                  <div className="chart-grid-line top" />
                  <div className="chart-grid-line middle" />
                  <div className="chart-grid-line bottom" />

                  <svg
                    viewBox="0 0 600 180"
                    preserveAspectRatio="none"
                    className="forecast-chart"
                  >
                    <defs>
                      <linearGradient
                        id="chartFillBlue"
                        x1="0"
                        x2="0"
                        y1="0"
                        y2="1"
                      >
                        <stop
                          offset="0%"
                          stopColor="#4ecbff"
                          stopOpacity="0.30"
                        />
                        <stop
                          offset="100%"
                          stopColor="#4ecbff"
                          stopOpacity="0"
                        />
                      </linearGradient>
                    </defs>

                    {ciBandPoints && (
                      <polygon
                        points={ciBandPoints}
                        fill="rgba(23, 124, 229, 0.10)"
                        stroke="none"
                      />
                    )}

                    <polyline
                      points={chartAreaPoints}
                      fill="url(#chartFillBlue)"
                      stroke="none"
                    />

                    <polyline
                      points={chartLinePoints}
                      fill="none"
                      stroke="#177ce5"
                      strokeWidth="3.5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </div>

                <div className="chart-labels">
                  {highlightedForecastPoints.map((point) => (
                    <span key={point.horizon_hours}>
                      +{point.horizon_hours}h
                    </span>
                  ))}
                </div>
              </>
            ) : (
              <div className="forecast-loading">
                {loading
                  ? attemptText
                  : "Forecast is temporarily unavailable."}
              </div>
            )}
          </div>

          <div className="forecast-list">
            {highlightedForecastPoints.map((point) => (
              <div className="forecast-row" key={point.horizon_hours}>
                <div>
                  <span>
                    +{point.horizon_hours}h{" "}
                    {point.horizon_hours >= 24
                      ? `(${Math.round(point.horizon_hours / 24)}d)`
                      : ""}
                  </span>

                  <small>
                    {point.ci_lower !== null && point.ci_upper !== null
                      ? `Range: ${Math.round(point.ci_lower)}–${Math.round(
                          point.ci_upper
                        )} AQI`
                      : point.confidence_score !== null
                        ? `${Math.round(
                            point.confidence_score * 100
                          )}% confidence`
                        : "Model estimate"}
                  </small>
                </div>

                <strong>
                  {point.predicted_aqi !== null
                    ? Math.round(point.predicted_aqi)
                    : "—"}
                  <small>AQI</small>
                </strong>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="map-section">
        <div className="section-header">
          <div>
            <span className="section-kicker">LOCALITY MAP</span>

            <h2>Where the data comes from.</h2>
          </div>

          <p>
            AIRPredict prioritizes physical monitoring stations when available
            and transparently labels atmospheric grid fallbacks.
          </p>
        </div>

        <div className="map-panel">
          <div className="map-frame-wrap">
            <iframe
              title="AIRPredict source map"
              src={mapEmbedUrl}
              className="map-frame"
              loading="lazy"
            />
          </div>

          <div className="map-details">
            <div className="map-card">
              <span>Source station</span>
              <strong>{nearby?.source.name || "Environmental source"}</strong>
            </div>

            <div className="map-card">
              <span>Provider & Type</span>
              <strong>
                {activeProvider.toUpperCase()} · {sourceTypeMeta.label}
              </strong>
            </div>

            <div className="map-card">
              <span>Observed timestamp</span>
              <strong>{formatUpdatedAt(observedTimestamp)}</strong>
            </div>

            <div className="map-card">
              <span>Coordinates & Distance</span>
              <strong>
                {nearby
                  ? `${nearby.source.latitude.toFixed(
                      4
                    )}, ${nearby.source.longitude.toFixed(4)}`
                  : `${BISHKEK.lat}, ${BISHKEK.lon}`}
                {nearby?.source.distance_km !== null &&
                nearby?.source.distance_km !== undefined
                  ? ` (${nearby.source.distance_km.toFixed(2)} km)`
                  : ""}
              </strong>
            </div>
          </div>
        </div>
      </section>

      <section className="process-section">
        <div className="section-header process-header">
          <div>
            <span className="section-kicker">HOW AIRPREDICT WORKS</span>
            <h2>From location to insight.</h2>
          </div>
        </div>

        <div className="process-grid">
          <ProcessCard
            number="01"
            title="Detect"
            text="AIRPredict queries OpenAQ, WAQI, and Open-Meteo around your coordinates, prioritizing physical sensors with verified timestamps."
          />

          <ProcessCard
            number="02"
            title="Standardize"
            text="Multi-pollutant concentrations (PM2.5, PM10, NO₂, CO, O₃) are validated and converted using official US EPA AQI breakpoints."
          />

          <ProcessCard
            number="03"
            title="Forecast"
            text="An adaptive ML pipeline scales automatically from diurnal baselines to Ridge and Gradient Boosting models up to 168 hours ahead."
          />
        </div>
      </section>

      <section className="impact-section">
        <div>
          <span className="section-kicker">WHY IT MATTERS</span>

          <h2>
            Air pollution is invisible.
            <br />
            Its impact isn&apos;t.
          </h2>
        </div>

        <div className="impact-copy">
          <p>
            Environmental data often exists, but it is fragmented across
            incompatible standards and hidden behind opaque averages.
          </p>

          <p>
            AIRPredict delivers transparent provenance, real observation
            timestamps, and actionable 7-day forecasts for any location.
          </p>
        </div>
      </section>

      <section className="source-section">
        <div>
          <span className="section-kicker">CURRENT DATA PROVENANCE</span>

          <h3>{nearby?.source.name || "Environmental source"}</h3>

          <p>
            {nearby?.source.city || "Location"}
            {nearby?.source.country ? `, ${nearby.source.country}` : ""} ·{" "}
            {sourceTypeMeta.label}
          </p>
        </div>

        <div className="source-stats">
          <div>
            <span>Provider</span>
            <strong>{activeProvider.toUpperCase()}</strong>
          </div>

          <div>
            <span>Observed</span>
            <strong>{formatUpdatedAt(observedTimestamp)}</strong>
          </div>

          <div>
            <span>Forecast</span>
            <strong>
              {getForecastStatus(forecastPoints.length, loading, error)}
            </strong>
          </div>
        </div>
      </section>

      <footer>
        <div className="logo-area footer-logo">
          <div className="logo-symbol">
            <span />
            A
          </div>

          <div>
            <strong>AIRPredict</strong>
            <small>Atmospheric intelligence</small>
          </div>
        </div>

        <p>
          Built to make local air-quality information transparent, accurate,
          and actionable worldwide.
        </p>
      </footer>
    </main>
  );
}

function Metric({
  label,
  value,
  unit,
  description,
}: {
  label: string;
  value: string;
  unit: string;
  description: string;
}) {
  return (
    <article className="metric-card">
      <div className="metric-card-top">
        <span>{label}</span>
        <div className="metric-indicator" />
      </div>

      <div className="metric-value">
        <strong>{value}</strong>
        <small>{unit}</small>
      </div>

      <p>{description}</p>
    </article>
  );
}

function ProcessCard({
  number,
  title,
  text,
}: {
  number: string;
  title: string;
  text: string;
}) {
  return (
    <article className="process-card">
      <span className="process-number">{number}</span>
      <div className="process-line" />
      <h3>{title}</h3>
      <p>{text}</p>
    </article>
  );
}

function StatPill({ label, value }: { label: string; value: string }) {
  return (
    <div className="stat-pill">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function LocationIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="17"
      height="17"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      aria-hidden="true"
    >
      <path d="M12 21s6-5.2 6-11a6 6 0 1 0-12 0c0 5.8 6 11 6 11Z" />
      <circle cx="12" cy="10" r="2.2" />
    </svg>
  );
}

function ArrowIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="17"
      height="17"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      aria-hidden="true"
    >
      <path d="M5 12h14" />
      <path d="m14 7 5 5-5 5" />
    </svg>
  );
}

function ForecastIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="19"
      height="19"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      aria-hidden="true"
    >
      <path d="M4 18 9 13l3 3 7-8" />
      <path d="M15 8h4v4" />
    </svg>
  );
}