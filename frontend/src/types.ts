export type Farm = {
  id: string;
  name: string;
  region: string | null;
  country: string | null;
  created_at: string;
  updated_at: string;
};

export type Field = {
  id: string;
  farm_id: string;
  name: string;
  description: string;
  area_m2: number;
  area_ha: number;
  area_acres: number;
  perimeter_m: number;
  centroid_lat: number;
  centroid_lon: number;
  geometry: { type: string; coordinates: any };
  current_cycle_id: string | null;
  created_at: string;
  updated_at: string;
  active_cycle?: Cycle | null;
};

export type Cycle = {
  id: string;
  field_id: string;
  crop_type_id: string;
  crop_key: string;
  crop_name_en: string;
  crop_name_bs: string;
  variety: string | null;
  planting_date: string | null;
  expected_growing_days: number | null;
  harvest_date: string | null;
  harvest_quantity: number | null;
  harvest_unit: string | null;
  status: string;
  yield_kg_ha: number | null;
  created_at: string;
  updated_at: string;
};

export type SoilObservation = {
  id: string;
  field_id: string;
  sample_date: string;
  ph: number | null;
  moisture_pct: number | null;
  temperature_c: number | null;
  organic_matter_pct: number | null;
  nitrogen_pct: number | null;
  phosphorus_ppm: number | null;
  potassium_ppm: number | null;
  provenance: string;
  moisture_source: string | null;
  measurement_method: string | null;
  created_at: string;
};

export type Activity = {
  id: string;
  field_id: string;
  type: string;
  date: string;
  notes: string | null;
  quantity: number | null;
  unit: string | null;
  created_at: string;
};

export type Recommendation = {
  rule_id: string;
  severity: string;
  title: string;
  reason: string;
  inputs: Record<string, unknown>;
  confidence: string;
  confidence_basis: string;
  limitations: string[];
  suggested_verification: string;
  data_status: string;
  field: { id: string; name: string };
  created_at: string;
};

export type WeatherDay = {
  date: string;
  weather_code: number | null;
  tmax_c: number | null;
  tmin_c: number | null;
  precip_mm: number | null;
  et0_mm: number | null;
  wind_avg_ms: number | null;
  is_forecast: boolean;
};

export type WeatherResponse = {
  provider: string;
  stale: boolean;
  cached: boolean;
  age_minutes: number | null;
  daily: WeatherDay[];
  analysis: {
    frost_days: number;
    heat_days: number;
    precipitation_mm: number | null;
    effective_precipitation_mm: number | null;
    et0_mm_sum: number | null;
    max_gust_ms: number | null;
    period: { start: string; end: string };
  };
};

export type FinanceTotals = {
  cost: number;
  revenue: number;
  gross_margin: number | null;
  currency: string;
};

export type SceneSummary = {
  id: string;
  field_id: string;
  acquired_at: string | null;
  cloud_cover_pct: number | null;
  indices: Record<string, { mean: number | null; valid_pixel_count: number; valid_pixel_fraction: number }>;
};

export type SyncResult = {
  applied: string[];
  conflicts: Array<{ entity: string; id: string; reason: string; server_updated_at?: string }>;
  server_time: string;
};