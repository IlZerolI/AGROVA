# Provider failure and troubleshooting

## Satellite (Earth Search / AWS Open Data)
- Search/process errors return `502` with `satellite_processing_failed` for provider failures, or a specific `404`/`422`/`400` for missing scenes/bands/no valid pixels.
- STAC requests retry up to 3 times with backoff for HTTP 429/5xx and transport errors; 4xx responses are not retried.
- `/api/provider-status` shows the last Earth Search attempt, latency, success/failure and consecutive failures. It is diagnostics, not a SLO.
- If the provider is down, the UI should show an unavailable state rather than fabricated imagery. Cached previews may remain available, but new scene processing needs the provider.
- Check `data/logs/agrova.log` for `STAC request failed`/HTTP status, proxy egress, TLS, rate limits and quota. For 429, back off and reduce concurrent loads; for 5xx, retry and contact the provider if persistent.
- Manual GeoTIFF ingestion does not use the STAC provider; invalid rasters return `400 invalid_raster` or `422 no_valid_pixels`, and missing bands return `400 missing_bands`.

## Weather (Open-Meteo)
- Forecast/historical requests retry once after a short delay; a cached snapshot is returned with `stale=True` and its original retrieval time when available.
- `/api/provider-status` shows the last Open-Meteo attempt. Missing variables remain null; forecasts/model archive are labelled and are not station observations.
- 429/timeouts often indicate quota/network/proxy issues. Check `AGROVA_WEATHER_TIMEOUT`, network egress, and logs; for historical requests verify the date range/provider coverage.

## General
- `/api/ready` checks DB and disk and reports the latest backup manifest age; `/api/health` reports DB/schema/provider configuration.
- Corrupted backups are rejected by manifest/checksum/integrity verification; do not restore unverified files.
- If logs are unavailable or disk is full, check `data/logs/agrova.log` rotation (`agrova.log.1`…`.5`) and free space.
- For production, ship logs/metrics to a central system and alert on error rate, 429/5xx, backup failures, provider consecutive failures, disk usage, and readiness failures.