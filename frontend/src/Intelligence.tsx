import { useEffect, useState } from "react";
import { api } from "./api";
import FieldMap from "./FieldMap";

type Imagery = {
  url: string;
  bounds: [number, number, number, number];
  opacity?: number;
  label?: string;
};

const today = () => new Date().toISOString().slice(0, 10);
const daysAgo = (days: number) => new Date(Date.now() - days * 86400000).toISOString().slice(0, 10);

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function SatellitePanel({ fieldId, geometry }: { fieldId: string; geometry: any }) {
  const [scenes, setScenes] = useState<any[]>([]);
  const [candidates, setCandidates] = useState<any[]>([]);
  const [start, setStart] = useState(daysAgo(90));
  const [end, setEnd] = useState(today());
  const [cloud, setCloud] = useState(30);
  const [imagery, setImagery] = useState<Imagery | null>(null);
  const [compare, setCompare] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const refreshScenes = async () => {
    try {
      const data = await api.satelliteScenes(fieldId);
      setScenes(data.scenes ?? []);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  useEffect(() => {
    void refreshScenes();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fieldId]);

  async function search() {
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const data = await api.satelliteSearch(fieldId, start, end, cloud);
      setCandidates(data.scenes ?? []);
      setMessage(`${data.count ?? 0} scenes returned by Earth Search.`);
    } catch (err) {
      setError(errorMessage(err));
      setCandidates([]);
    } finally {
      setLoading(false);
    }
  }

  async function load(scene: any) {
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const data = await api.satelliteLoad(fieldId, {
        scene_id: scene.scene_id,
        start,
        end,
        max_cloud_cover: cloud,
      });
      const loaded = data.scene;
      setScenes((prev) => [loaded, ...prev.filter((s: any) => s.id !== loaded.id)]);
      setImagery({
        url: loaded.images?.ndvi ?? loaded.preview_url,
        bounds: loaded.image_bounds_wgs84,
        label: loaded.acquired_at,
      });
      setCompare(null);
      setMessage(`Loaded ${loaded.acquired_at?.slice(0, 10) ?? "scene"} with ${Object.keys(loaded.indices ?? {}).length} indices.`);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  async function compareSelected(a: string, b: string) {
    if (!a || !b || a === b) return;
    setLoading(true);
    setError("");
    try {
      setCompare(await api.satelliteCompare(fieldId, a, b, "ndvi"));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="grid two">
      <div className="card">
        <h3>Satellite imagery (real Sentinel-2 L2A)</h3>
        <p className="tiny muted">
          Earth Search / AWS Open Data · no API key · field-boundary search · SCL cloud/shadow/snow masking ·
          NDVI, NDWI, GNDVI, NDMI, MNDWI. Imagery is cached locally after first load.
        </p>
        <div className="map-wrap">
          <FieldMap height="420px" geometry={geometry} imagery={imagery} />
        </div>
        {imagery && (
          <p className="tiny muted" style={{ marginTop: "0.4rem" }}>
            Imagery overlay: {imagery.label ?? "scene"} · NDVI · opacity {imagery.opacity ?? 0.78}
          </p>
        )}
        <div className="row" style={{ marginTop: "0.6rem" }}>
          <button className="small" onClick={() => setImagery(null)}>Clear overlay</button>
        </div>
      </div>

      <div className="card">
        <h3>Search acquisitions</h3>
        <div className="form-grid">
          <div className="field"><label>From</label><input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></div>
          <div className="field"><label>To</label><input type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></div>
          <div className="field"><label>Max cloud cover (%)</label><input type="number" min="0" max="100" value={cloud} onChange={(e) => setCloud(Number(e.target.value))} /></div>
        </div>
        <div className="row" style={{ marginTop: "0.6rem" }}>
          <button className="small" disabled={loading} onClick={() => void search()}>
            {loading ? "Searching / loading…" : "Search scenes"}
          </button>
        </div>
        {error && <div className="notice warn" style={{ marginTop: "0.6rem" }}>{error}</div>}
        {message && <div className="notice info" style={{ marginTop: "0.6rem" }}>{message}</div>}
        {candidates.length === 0 && <p className="small muted">No scenes in this window with the selected cloud cover. Try a wider date range or higher cloud limit.</p>}
        {candidates.map((s) => (
          <div className="rec" key={s.scene_id}>
            <div className="rec-head">
              <strong>{s.acquired_at?.slice(0, 10) ?? "Unknown date"}</strong>
              <span className="pill">cloud {Math.round(s.cloud_cover_pct ?? 0)}%</span>
              {s.already_loaded && <span className="badge ok">loaded</span>}
            </div>
            <p className="tiny muted">Indices available: {(s.available_indices ?? []).join(", ") || "ndvi, ndwi, gndvi, ndmi, mndwi"}</p>
            <div className="row">
              <button className="small" disabled={loading} onClick={() => void load(s)}>Load &amp; process</button>
            </div>
          </div>
        ))}
      </div>

      <div className="card">
        <h3>Loaded scenes</h3>
        {scenes.length === 0 && <p className="small muted">No scenes processed for this field. Loading a scene computes real indices from the provider window and caches them.</p>}
        {scenes.map((s: any, idx: number) => (
          <div className="rec" key={s.id}>
            <div className="rec-head">
              <strong>{s.acquired_at?.slice(0, 10) ?? "Unknown date"}</strong>
              {s.cloud_cover_pct !== null && <span className="pill">cloud {Math.round(s.cloud_cover_pct)}%</span>}
              <span className="badge info">{s.provider ?? "earth-search"}</span>
            </div>
            <table className="small">
              <tbody>
                {Object.entries(s.indices ?? {}).map(([k, v]: any) => (
                  <tr key={k}>
                    <td>{k.toUpperCase()}</td>
                    <td>{v.mean ?? "—"}</td>
                    <td>{v.valid_pixel_fraction != null ? `${Math.round(v.valid_pixel_fraction * 100)}% valid` : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="row">
              <button className="small" onClick={() => setImagery({
                url: s.images?.ndvi ?? s.preview_url,
                bounds: s.image_bounds_wgs84,
                label: s.acquired_at,
              })}>Show NDVI on map</button>
              <button className="small secondary" disabled={loading || idx === 0 || !scenes[idx + 1]}
                onClick={() => void compareSelected(s.id, scenes[idx + 1].id)}>Compare with next</button>
            </div>
          </div>
        ))}
      </div>

      <div className="card">
        <h3>Compare acquisition dates</h3>
        {scenes.length < 2 && <p className="small muted">Load at least two scenes to compare dates.</p>}
        {compare && (
          <>
            <table className="small">
              <tbody>
                <tr><th>Index</th><td>{String(compare.index_name ?? "").toUpperCase()}</td></tr>
                <tr><th>Current mean</th><td>{compare.current?.mean ?? "—"}</td></tr>
                <tr><th>Previous mean</th><td>{compare.previous?.mean ?? "—"}</td></tr>
                <tr><th>Absolute change</th><td>{compare.absolute_change ?? "—"}</td></tr>
                <tr><th>Relative change</th><td>{compare.relative_change ?? "—"}</td></tr>
              </tbody>
            </table>
            <p className="tiny muted">{compare.note}</p>
          </>
        )}
        <div className="row" style={{ marginTop: "0.6rem" }}>
          <button className="small" disabled={scenes.length < 2 || loading}
            onClick={() => void compareSelected(scenes[0].id, scenes[1].id)}>
            Compare newest two
          </button>
        </div>
        <p className="tiny muted">Date comparison is a difference in scene-window statistics; it is not a diagnosis or yield prediction.</p>
      </div>
    </div>
  );
}

export function WeatherHistoryPanel({ fieldId }: { fieldId: string }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = async (force = false) => {
    setLoading(true);
    setError("");
    try {
      setData(await api.weatherHistory(fieldId, 90, force));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fieldId]);

  const daily: any[] = data?.daily ?? [];
  const recent = daily.slice(-14);
  const prov = data?.provenance_summary ?? {};
  const maxPrecip = Math.max(1, ...daily.map((d: any) => Number(d.precip_mm) || 0));
  const maxEt0 = Math.max(1, ...daily.map((d: any) => Number(d.et0_mm) || 0));

  return (
    <div className="card section">
      <h3>Weather history (90 days)</h3>
      <p className="tiny muted">
        Open-Meteo historical model/reanalysis (not station observations) · ET0 is FAO-56 computed locally ·
        missing values are not imputed. Observed/forecast/estimated flags are shown per day.
      </p>
      {loading && <p className="small muted">Loading weather history…</p>}
      {error && <div className="notice warn">{error}</div>}
      {data ? (
        <>
          <div className="grid three">
            <div><div className="tiny muted">Rows</div><div>{data.row_count ?? daily.length}</div></div>
            <div><div className="tiny muted">Retrieved</div><div>{String(data.retrieved_at ?? "—").slice(0, 19).replace("T", " ")}</div></div>
            <div><div className="tiny muted">Stale / cached</div><div>{data.stale ? "STALE" : data.cached ? "cached" : "fresh"}</div></div>
          </div>
          <p className="tiny muted" style={{ marginTop: "0.5rem" }}>
            Provenance: {JSON.stringify(prov.counts ?? {})} · observed {prov.observed_days ?? 0} ·
            forecast {prov.forecast_days ?? 0} · estimated {prov.estimated_days ?? 0} ·
            missing T {prov.missing_temperature_days ?? 0} · missing P {prov.missing_precipitation_days ?? 0} ·
            missing ET0 {prov.missing_et0_days ?? 0}
          </p>
          <div style={{ display: "flex", gap: 2, alignItems: "flex-end", height: 110, marginTop: "0.6rem" }}>
            {daily.map((d: any, i: number) => (
              <div key={`${d.date}-${i}`} style={{ flex: 1, display: "flex", flexDirection: "column", justifyContent: "flex-end", height: "100%", gap: 1 }} title={`${d.date} P ${d.precip_mm ?? 0} mm / ET0 ${d.et0_mm ?? 0} mm`}>
                <div style={{ height: `${Math.min(100, (Number(d.precip_mm) || 0) / maxPrecip * 100)}%`, background: "#4b7fa8", minHeight: 1 }}></div>
                <div style={{ height: `${Math.min(100, (Number(d.et0_mm) || 0) / maxEt0 * 100)}%`, background: "#c98b3e", minHeight: 1 }}></div>
              </div>
            ))}
          </div>
          <p className="tiny muted">Blue = precipitation, orange = ET0. Bars are scaled independently; hover/ title shows values.</p>
          <table className="small">
            <thead><tr><th>Date</th><th>Tmax/Tmin °C</th><th>Precip mm</th><th>ET0 mm</th><th>Provenance</th></tr></thead>
            <tbody>
              {recent.map((d: any) => (
                <tr key={d.date}>
                  <td>{d.date}</td>
                  <td>{d.tmax_c ?? "—"} / {d.tmin_c ?? "—"}</td>
                  <td>{d.precip_mm ?? "—"}</td>
                  <td>{d.et0_mm ?? "—"}</td>
                  <td className="tiny">{d.provenance ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row" style={{ marginTop: "0.6rem" }}>
            <button className="small" disabled={loading} onClick={() => void load(true)}>Force refresh</button>
          </div>
        </>
      ) : <p className="small muted">Weather history unavailable for this field.</p>}
    </div>
  );
}

export function RecommendationRunsPanel({ fieldId }: { fieldId: string }) {
  const [runs, setRuns] = useState<any[]>([]);
  const [compare, setCompare] = useState<any>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = async () => {
    try {
      const data = await api.recommendationRuns(fieldId);
      setRuns(data.runs ?? []);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fieldId]);

  async function run() {
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const result = await api.recommendationRun(fieldId, 14);
      setMessage(`Recommendation run ${result.run.id} stored (${result.recommendations.length} rules).`);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  async function compareLatest() {
    if (runs.length < 2) return;
    setLoading(true);
    setError("");
    try {
      setCompare(await api.recommendationCompare(fieldId, runs[0].id, runs[1].id));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="card">
      <h3>Recommendation history</h3>
      <p className="tiny muted">
        Each run stores the generated rules and their inputs/weather availability for later comparison.
        Runs are snapshots, not prescriptions; rules can change with new weather or observations.
      </p>
      <div className="row">
        <button className="small" disabled={loading} onClick={() => void run()}>
          {loading ? "Working…" : "Run & store recommendations"}
        </button>
        <button className="small secondary" disabled={loading || runs.length < 2} onClick={() => void compareLatest()}>
          Compare latest two
        </button>
      </div>
      {message && <div className="notice info" style={{ marginTop: "0.6rem" }}>{message}</div>}
      {error && <div className="notice warn" style={{ marginTop: "0.6rem" }}>{error}</div>}
      {runs.length === 0 && <p className="small muted">No stored recommendation runs yet.</p>}
      {runs.map((r) => (
        <div className="rec" key={r.id}>
          <div className="rec-head"><strong>{r.created_at?.slice(0, 19).replace("T", " ")}</strong>
            <span className="pill">{r.recommendation_count} rules</span>
            <span className="badge info">{r.data_status}</span>
          </div>
          <p className="tiny muted">Cycle {r.cycle_id ?? "—"} · engine {r.engine_version} · rules: {(r.rule_ids ?? []).join(", ") || "—"}</p>
        </div>
      ))}
      {compare && (
        <>
          <p className="small" style={{ marginTop: "0.6rem" }}>
            Previous {compare.counts?.previous ?? 0} → current {compare.counts?.current ?? 0} ·
            added {compare.added?.length ?? 0} · removed {compare.removed?.length ?? 0} ·
            changed {compare.changed?.length ?? 0}
          </p>
          <p className="tiny muted">{compare.note}</p>
        </>
      )}
    </div>
  );
}

export function AnalyticsPanel({ fieldId }: { fieldId: string }) {
  const [data, setData] = useState<any>(null);
  const [reports, setReports] = useState<any[]>([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const [analytics, reportList] = await Promise.all([api.analytics(fieldId), api.listReports(fieldId)]);
      setData(analytics);
      setReports(reportList.reports ?? []);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fieldId]);

  async function generateReport() {
    setLoading(true);
    setError("");
    try {
      const created = await api.createReport(fieldId);
      setMessage(`Report ${created.report_id} generated.`);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  const ndvi = data?.vegetation?.ndvi;
  const ndwi = data?.vegetation?.ndwi;
  const moisture = data?.moisture;
  const cycles = data?.crop_cycle_comparisons?.cycles ?? [];
  const comparisons = data?.crop_cycle_comparisons?.comparisons ?? [];

  const trendRows = (trend: any) => {
    if (!trend) return null;
    return (
      <table className="small">
        <tbody>
          <tr><th>Points</th><td>{trend.n ?? 0}</td></tr>
          <tr><th>Direction</th><td>{trend.direction ?? "—"}</td></tr>
          <tr><th>Slope / day</th><td>{trend.slope_per_day ?? "—"}</td></tr>
          <tr><th>Change</th><td>{trend.change ?? "—"}</td></tr>
          <tr><th>Confidence</th><td>{trend.confidence ?? "—"}</td></tr>
        </tbody>
      </table>
    );
  };

  return (
    <div className="grid two">
      <div className="card">
        <h3>Field analytics</h3>
        <p className="tiny muted">
          Vegetation trends from stored scene statistics, moisture from Open-Meteo model history + optional NDWI,
          and crop-cycle comparisons. Missing data stays missing; these are descriptive, not diagnoses or yield forecasts.
        </p>
        {loading && !data && <p className="small muted">Loading analytics…</p>}
        {error && <div className="notice warn" style={{ marginTop: "0.6rem" }}>{error}</div>}
        {data ? (
          <>
            <h4>NDVI</h4>
            {trendRows(ndvi?.trend)}
            <p className="tiny muted">
              Scenes: {ndvi?.points?.length ?? 0} · first {ndvi?.points?.[0]?.date ?? "—"} · last {ndvi?.points?.[ndvi.points.length - 1]?.date ?? "—"}
            </p>
            <h4>NDWI</h4>
            {trendRows(ndwi?.trend)}
            <p className="tiny muted">NDWI is a relative canopy/water proxy, not soil moisture.</p>
            <h4>Moisture / water inputs</h4>
            <table className="small">
              <tbody>
                <tr><td>Precipitation (mm)</td><td>{moisture?.precipitation_mm ?? "—"}</td></tr>
                <tr><td>ET₀ (mm)</td><td>{moisture?.et0_mm ?? "—"}</td></tr>
                <tr><td>Effective precipitation (mm)</td><td>{moisture?.effective_precipitation_mm ?? "—"}</td></tr>
                <tr><td>NDWI mean</td><td>{moisture?.ndwi_mean ?? "—"}</td></tr>
                <tr><td>Soil moisture latest (%)</td><td>{moisture?.soil_moisture_latest_pct ?? "—"}</td></tr>
              </tbody>
            </table>
            <h4>Seasonal comparison (NDVI)</h4>
            {data?.seasonal_comparison?.current_month ? (
              <p className="small">
                {data.seasonal_comparison.current_month.month}: mean {data.seasonal_comparison.current_month.mean}
                {" · "}previous {data.seasonal_comparison.previous_month?.month}: {data.seasonal_comparison.previous_month?.mean}
                {" · "}delta {data.seasonal_comparison.delta_current_minus_previous ?? "—"}
              </p>
            ) : <p className="small muted">Not enough scenes for a seasonal comparison.</p>}
            <h4>Crop cycles</h4>
            <table className="small">
              <thead><tr><th>Crop</th><th>Planted</th><th>Harvest</th><th>Yield kg/ha</th><th>Mean NDVI</th></tr></thead>
              <tbody>
                {cycles.map((c: any) => (
                  <tr key={c.cycle_id}>
                    <td>{c.crop_name ?? c.crop ?? "—"}</td>
                    <td>{c.start_date ?? "—"}</td>
                    <td>{c.end_date ?? "—"}</td>
                    <td>{c.yield_kg_ha ?? "—"}</td>
                    <td>{c.mean_ndvi ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {comparisons.length > 0 && (
              <p className="tiny muted">
                Comparisons: {comparisons.map((x: any) => `${x.yield_delta_kg_ha ?? "—"} kg/ha`).join(" · ")}
              </p>
            )}
            <h4>Recommendations in this analytics snapshot</h4>
            {data.recommendations?.length ? (
              <ul className="small">
                {data.recommendations.map((r: any) => (
                  <li key={r.rule_id}><strong>{r.severity}</strong> · {r.title} <span className="tiny muted">({r.confidence})</span></li>
                ))}
              </ul>
            ) : <p className="small muted">No active rules.</p>}
          </>
        ) : <p className="small muted">No analytics yet.</p>}
      </div>

      <div className="card">
        <h3>Reports</h3>
        <p className="small muted">
          A report snapshots stored cycles, satellite statistics, weather history provenance and recommendations.
          Export as JSON or CSV. Reports are snapshots, not live predictions.
        </p>
        <button className="small" disabled={loading} onClick={() => void generateReport()}>
          {loading ? "Working…" : "Generate field report"}
        </button>
        {message && <div className="notice info" style={{ marginTop: "0.6rem" }}>{message}</div>}
        {reports.length === 0 && <p className="small muted">No reports yet.</p>}
        {reports.map((r) => (
          <div className="rec" key={r.id}>
            <div className="rec-head"><strong>{r.title}</strong><span className="tiny muted">{r.created_at?.slice(0, 19).replace("T", " ")}</span></div>
            <div className="row">
              <button className="small" onClick={() => void api.exportReport(fieldId, r.id, "json").catch((e) => setError(e.message))}>JSON</button>
              <button className="small secondary" onClick={() => void api.exportReport(fieldId, r.id, "csv").catch((e) => setError(e.message))}>CSV</button>
            </div>
          </div>
        ))}
        <p className="tiny muted">
          Data provenance: weather Open-Meteo (historical model/forecast, FAO-56 ET0), satellite Earth Search L2A
          with SCL masking, user soil observations, and rule-based recommendations with inputs/limitations.
        </p>
      </div>
      <WeatherHistoryPanel fieldId={fieldId} />
    </div>
  );
}