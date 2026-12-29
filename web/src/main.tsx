import React, { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { GeoJSON, MapContainer, TileLayer } from "react-leaflet";
import type { FeatureCollection, Geometry } from "geojson";
import type { Layer, PathOptions } from "leaflet";
import "leaflet/dist/leaflet.css";
import "./style.css";

const API =
  import.meta.env.VITE_API_BASE_URL ||
  (import.meta.env.PROD ? "" : "http://localhost:8000");
type MetricBundle = {
  data_status: string;
  lineage: { source: string; license: string; coverage_start: number; coverage_end: number };
  metrics: { n_test: number; aggregation: string };
  per_crop: Record<string, { mae: number | null; rmse: number | null; r2: number | null; n_test: number }>;
  predictions: Array<{ year: number; crop: string; actual_yield_mt_ha: number; predicted_yield_mt_ha: number }>;
  run_metadata?: { validation_design?: string[] };
  target: string;
};
type ShapBundle = {
  method: string;
  per_crop: Record<string, { global_importance: Array<{ feature: string; mean_abs_shap_mt_ha: number }> }>;
};
type WeatherBundle = {
  lineage: { source: string; license: string; coverage_start: string; coverage_end: string; data_status: string };
  features: Array<{
    admin_code: string;
    region: string;
    rainfall_anomaly_z: number | null;
    rainfall_tier: string;
    latest_annual_precipitation_mm: number;
    latest_year: number;
  }>;
};
type GeoFeatureCollection = FeatureCollection<Geometry, { admin_code?: string; shapeName?: string }>;

async function readJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API}${path}`);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `API request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function Metric({ label, value, unit, badge }: { label: string; value: string; unit?: string; badge?: string }) {
  return <article className="metric-card"><div className="metric-header"><div className="metric-label">{label}</div>{badge && <span className="badge">{badge}</span>}</div><div className="metric-value">{value}<small>{unit}</small></div></article>;
}

function FitMap({ geo, weather, layer }: { geo: GeoFeatureCollection; weather: WeatherBundle; layer: string }) {
  const weatherByName = useMemo(() => new Map(weather.features.map((item) => [item.region.toLowerCase(), item])), [weather]);
  const style = (feature?: GeoFeatureCollection["features"][number]): PathOptions => {
    const state = feature?.properties.shapeName?.toLowerCase() ?? "";
    const observation = weatherByName.get(state);
    if (layer === "Rainfall anomaly" && observation?.rainfall_anomaly_z != null) {
      const z = observation.rainfall_anomaly_z;
      return { color: "#b9c9b8", weight: 1.2, fillOpacity: 0.82, fillColor: z <= -1 ? "#d68f44" : z >= 1 ? "#4c8eb4" : "#54866e" };
    }
    if (layer === "Rainfall watch tier" && observation) {
      const color = observation.rainfall_tier === "Drought Watch" ? "#d68f44" : observation.rainfall_tier === "Wet Watch" ? "#4c8eb4" : "#54866e";
      return { color: "#b9c9b8", weight: 1.2, fillOpacity: 0.82, fillColor: color };
    }
    return { color: "#789080", weight: 1.2, fillColor: "#253b2d", fillOpacity: 0.72 };
  };
  const onEachFeature = (feature: GeoFeatureCollection["features"][number], layerObject: Layer) => {
    const state = feature.properties.shapeName ?? "Region";
    const observation = weatherByName.get(state.toLowerCase());
    const details = observation
      ? `${observation.latest_year} observed rainfall: ${observation.latest_annual_precipitation_mm.toLocaleString()} mm; anomaly: ${observation.rainfall_anomaly_z ?? "unavailable"} SD; ${observation.rainfall_tier}.`
      : "Observed weather is not available for this region.";
    (layerObject as Layer & { bindPopup: (content: string) => void }).bindPopup(`<strong>${state}</strong><br>${details}`);
  };
  return <GeoJSON data={geo} style={style} onEachFeature={onEachFeature} />;
}

function Dashboard() {
  const [metrics, setMetrics] = useState<MetricBundle | null>(null);
  const [shap, setShap] = useState<ShapBundle | null>(null);
  const [weather, setWeather] = useState<WeatherBundle | null>(null);
  const [geo, setGeo] = useState<GeoFeatureCollection | null>(null);
  const [error, setError] = useState("");
  const [crop, setCrop] = useState("maize");
  const [year, setYear] = useState(new Date().getFullYear() - 1);
  const [layer, setLayer] = useState("Rainfall anomaly");
  const [predictionMessage, setPredictionMessage] = useState("");

  useEffect(() => {
    Promise.allSettled([
      readJson<MetricBundle>("/metrics").then(setMetrics),
      readJson<ShapBundle>("/shap").then(setShap),
      readJson<WeatherBundle>("/weather").then(setWeather),
      readJson<GeoFeatureCollection>("/regions").then(setGeo),
    ]).then((results) => {
      const failures = results.filter((result): result is PromiseRejectedResult => result.status === "rejected");
      if (failures.length) setError(failures.map((item) => item.reason instanceof Error ? item.reason.message : String(item.reason)).join(" · "));
    });
  }, []);

  const cropMetrics = metrics?.per_crop[crop];
  const evaluatedYears = metrics?.predictions.filter((row) => row.crop === crop).map((row) => row.year) ?? [];
  const latestEvaluatedYear = evaluatedYears.length ? Math.max(...evaluatedYears) : null;
  const alerts = weather?.features.filter((feature) => feature.rainfall_tier === "Drought Watch" || feature.rainfall_tier === "Wet Watch").length;
  const chartRows = metrics?.predictions.filter((row) => row.crop === crop) ?? [];
  const featureAttribution = shap?.per_crop[crop]?.global_importance ?? [];

  useEffect(() => {
    if (latestEvaluatedYear != null) setYear(latestEvaluatedYear);
  }, [crop, metrics]);

  async function inspectPrediction() {
    setPredictionMessage("");
    try {
      const value = await readJson<Record<string, unknown>>(`/predictions?crop=${crop}&year=${year}&risk=all`);
      setPredictionMessage(`Out-of-fold ${crop} yield for ${year}: ${Number(value.predicted_yield_mt_ha).toFixed(2)} MT/ha. This is Nigeria-national, not a state prediction.`);
    } catch (reason) {
      setPredictionMessage(reason instanceof Error ? reason.message : String(reason));
    }
  }

  return <main className="shell">
    <header className="topbar">
      <a className="brand" href="#"><span className="brand-mark">A</span><span>AGROPREDICT<span className="brand-suffix"> / NG</span><small>Evidence-first crop intelligence</small></span></a>
      <div className="header-note"><span className="status-dot" /> RESEARCH PROTOTYPE <span className="divider">|</span> <a href={`${API}/docs`} target="_blank" rel="noreferrer">API DOCS ↗</a></div>
    </header>
    <section className="hero">
      <div><p className="eyebrow">NIGERIA · CROP YIELD & CLIMATE OBSERVATIONS</p><h1>Signals for a more<br /><em>resilient harvest.</em></h1><p className="hero-copy">A reproducible, public-data prototype. National yield evaluation and regional observed weather are shown at their true geographic resolution.</p></div>
      <div className="truth-card"><span className="badge warning">SCOPE NOTE</span><p>National crop-yield labels do not support state-level yield predictions. Regional map values are weather observations only.</p></div>
    </section>
    {error && <div className="notice"><strong>Some data is unavailable.</strong> {error} Use the README fetch steps to retry. Missing data is intentionally not replaced with sample metrics.</div>}
    <section className="metrics-strip" aria-label="Model metrics">
      <Metric label={`National ${crop} yield CV R²`} value={cropMetrics?.r2 == null ? "—" : cropMetrics.r2.toFixed(3)} badge={metrics ? "CV TEST" : "NO RUN"} />
      <Metric label="Mean absolute error" value={cropMetrics?.mae == null ? "—" : cropMetrics.mae.toFixed(2)} unit={cropMetrics ? "MT/ha" : undefined} badge={metrics ? "CV TEST" : "NO RUN"} />
      <Metric label="Root mean squared error" value={cropMetrics?.rmse == null ? "—" : cropMetrics.rmse.toFixed(2)} unit={cropMetrics ? "MT/ha" : undefined} badge={metrics ? "CV TEST" : "NO RUN"} />
      <Metric label="Regions with observed weather" value={weather ? String(weather.features.length) : "—"} badge={weather?.lineage.data_status ?? "NO DATA"} />
      <Metric label="Out-of-fold yield records" value={cropMetrics ? String(cropMetrics.n_test) : "—"} badge={metrics ? "CV TEST" : "NO RUN"} />
      <Metric label="Rainfall anomaly watches" value={alerts == null ? "—" : String(alerts)} badge="RULE-BASED" />
    </section>
    {!metrics && <p className="data-empty">No actual CV evaluation artifact has been generated. Metrics remain blank until public yield observations or a validated local CSV are ingested and evaluated.</p>}

    <section className="content-grid">
      <article className="panel map-panel">
        <div className="panel-heading"><div><p className="eyebrow">OBSERVED CLIMATE · ADMIN 1</p><h2>Regional rainfall signal</h2></div><select aria-label="Map layer" value={layer} onChange={(event) => setLayer(event.target.value)}><option>Rainfall anomaly</option><option>Rainfall watch tier</option><option disabled>Expected yield (unavailable)</option></select></div>
        <div className="map-wrap">{geo && weather ? <MapContainer center={[9.2, 8.3]} zoom={5.5} scrollWheelZoom={false} className="map">
          <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
          <FitMap geo={geo} weather={weather} layer={layer} />
        </MapContainer> : <div className="map-empty">Verified state boundaries and Open-Meteo cache are required to draw this layer.</div>}</div>
        <div className="map-legend"><span><i className="swatch dry" />Drier than baseline</span><span><i className="swatch typical" />Typical range</span><span><i className="swatch wet" />Wetter than baseline</span><small>Annual precipitation z-score; not a flood forecast.</small></div>
        <div className="provenance-line">{weather ? `${weather.lineage.source} · ${weather.lineage.coverage_start} – ${weather.lineage.coverage_end} · ${weather.lineage.license}` : "Weather lineage unavailable"}</div>
      </article>

      <article className="panel diagnostics">
        <div className="panel-heading"><div><p className="eyebrow">TEMPORAL HOLDOUT</p><h2>Model diagnostics</h2></div><span className={`badge ${metrics ? "" : "muted"}`}>{metrics?.data_status ?? "NO RUN"}</span></div>
        {metrics ? <>
          <div className="controls"><label>Crop<select value={crop} onChange={(event) => setCrop(event.target.value)}><option value="maize">Maize</option><option value="sorghum">Sorghum</option><option value="cassava">Cassava</option></select></label><label>Evaluated year<select value={year} onChange={(event) => setYear(Number(event.target.value))}>{(evaluatedYears.length ? evaluatedYears : [year]).map((value) => <option key={value}>{value}</option>)}</select></label></div>
          <div className="chart" role="img" aria-label="Out-of-fold predicted versus actual yield observations">
            {chartRows.length > 1 ? chartRows.map((row) => <div className="chart-row" key={row.year}><span>{row.year}</span><div className="bar-track"><i style={{ width: `${Math.min(100, Math.max(3, row.actual_yield_mt_ha / Math.max(...chartRows.map((item) => item.actual_yield_mt_ha)) * 100))}%` }} /><b style={{ left: `${Math.min(99, Math.max(1, row.predicted_yield_mt_ha / Math.max(...chartRows.map((item) => item.actual_yield_mt_ha)) * 100))}%` }} /></div><small>{row.actual_yield_mt_ha.toFixed(2)} / {row.predicted_yield_mt_ha.toFixed(2)}</small></div>) : <div className="chart-empty">At least two out-of-fold observations are required to draw a comparison.</div>}
            <div className="chart-key"><span><i />Actual</span><span><b />Predicted</span></div>
          </div>
          <p className="small-note">Actual / predicted · MT/ha · every dot is from an expanding-window test fold.</p>
          <button className="button" onClick={inspectPrediction}>Inspect selected holdout</button>
          {predictionMessage && <p className="result-note">{predictionMessage}</p>}
          <div className="diagnostic-foot"><b>Exact linear SHAP · {crop}</b><span>{featureAttribution.map((item) => `${item.feature}: mean |SHAP| ${item.mean_abs_shap_mt_ha.toFixed(3)} MT/ha`).join(" · ") || "No feature-attribution values are available for this crop."} {shap?.method}</span></div>
        </> : <div className="diagnostic-empty">Diagnostics appear only after a real evaluation artifact exists. No default or sample score is rendered.</div>}
      </article>
    </section>

    <section className="lower-grid">
      <article className="panel simulator"><p className="eyebrow">WHAT-IF</p><h2>Scenario simulator</h2><p>Not enabled for this model. A national yield-only trend cannot estimate the causal effect of state rainfall or vegetation shocks.</p><button className="button disabled" disabled>Simulation unavailable</button></article>
      <article className="panel provenance"><p className="eyebrow">PROVENANCE & MODEL CARD</p><h2>What this prototype can claim</h2><ul><li><b>Yield targets:</b> {metrics?.lineage.source ?? "Public yield source pending"}; national Nigeria crop yields only.</li><li><b>Climate:</b> {weather?.lineage.source ?? "Open-Meteo / NASA POWER fetch pending"}; state-level observed precipitation and temperature.</li><li><b>Validation:</b> expanding-window temporal holdouts{metrics?.run_metadata?.validation_design?.includes("joint temporal + held-out-region") ? " plus held-out-region folds" : ""}; each test year is later than its training years.</li><li><b>Known gap:</b> no verified subnational yield/area labels; state yield forecasts, weather-conditioned predictions, and fertilizer advice are unavailable. SHAP is exact for the simple year-only linear model, not climate attribution.</li></ul></article>
    </section>
    <footer><span>AGROPREDICT-NG · PORTFOLIO PROTOTYPE</span><span>DATA VALUES ARE OMITTED WHEN THEIR SOURCE OR EVALUATION IS UNAVAILABLE.</span></footer>
  </main>;
}

createRoot(document.getElementById("root")!).render(<React.StrictMode><Dashboard /></React.StrictMode>);
