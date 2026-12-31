"""Persistence models.

IDs are UUID strings so that offline-created records can be generated on the
client and reconciled with the server without a central sequence. Timestamps
are timezone-aware UTC; SQLite stores them as ISO-8601 text.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (JSON, Date, DateTime, ForeignKey, Integer, String, Text,
                       UniqueConstraint, Index, func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_naive() -> datetime:
    """Naive UTC for database columns (SQLite/PostgreSQL portability)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(120))
    # bs | hr | sr | en
    language: Mapped[str] = mapped_column(String(8), default="en")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Account security. email/totp are optional for existing local deployments;
    # enabling them is controlled by the API/config.
    email: Mapped[str | None] = mapped_column(String(240), unique=True, nullable=True, index=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(default=False)
    totp_last_step: Mapped[int | None] = mapped_column(nullable=True)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Incrementing this invalidates previously issued access tokens (e.g. after a
    # password reset). Tokens carry the version they were minted with.
    token_version: Mapped[int] = mapped_column(Integer, default=0)

    farms: Mapped[list["Farm"]] = relationship(back_populates="owner")


class Farm(Base):
    __tablename__ = "farms"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    region: Mapped[str] = mapped_column(String(160), default="")
    country: Mapped[str] = mapped_column(String(120), default="Bosnia and Herzegovina")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    owner: Mapped[User] = relationship(back_populates="farms")
    fields: Mapped[list["Field"]] = relationship(back_populates="farm")


class Field(Base):
    __tablename__ = "fields"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    farm_id: Mapped[str] = mapped_column(ForeignKey("farms.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(1000), default="")
    # GeoJSON geometry (Polygon or MultiPolygon) in WGS84 [lon, lat].
    geometry: Mapped[dict[str, Any]] = mapped_column(JSON)
    area_m2: Mapped[float] = mapped_column()
    centroid_lat: Mapped[float] = mapped_column()
    centroid_lon: Mapped[float] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    # Monotonic counter for offline conflict detection.
    version: Mapped[int] = mapped_column(Integer, default=1)

    farm: Mapped[Farm] = relationship(back_populates="fields")
    cycles: Mapped[list["CropCycle"]] = relationship(
        back_populates="field", cascade="all, delete-orphan"
    )

    @property
    def active_cycle(self) -> "CropCycle | None":
        for cycle in self.cycles:
            if cycle.status == "ACTIVE":
                return cycle
        return None


class CropType(Base):
    """Configurable crop catalogue. Thresholds are regional defaults, not rules."""

    __tablename__ = "crop_types"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    name_en: Mapped[str] = mapped_column(String(120))
    name_hr: Mapped[str] = mapped_column(String(120))
    name_sr: Mapped[str] = mapped_column(String(120))
    name_bs: Mapped[str] = mapped_column(String(120))
    family: Mapped[str] = mapped_column(String(80), default="")
    default_growing_days: Mapped[int] = mapped_column(Integer, default=120)
    # Agronomic reference defaults; overridden by the user per cycle.
    t_base_c: Mapped[float] = mapped_column(default=0.0)
    t_upper_c: Mapped[float | None] = mapped_column(nullable=True)
    frost_threshold_c: Mapped[float] = mapped_column(default=2.0)
    heat_threshold_c: Mapped[float] = mapped_column(default=32.0)
    is_active: Mapped[bool] = mapped_column(default=True)


class CropCycle(Base):
    __tablename__ = "crop_cycles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    crop_type_id: Mapped[str] = mapped_column(ForeignKey("crop_types.id"))
    variety: Mapped[str] = mapped_column(String(160), default="")
    planting_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expected_growing_days: Mapped[int] = mapped_column(Integer, default=120)
    status: Mapped[str] = mapped_column(String(24), default="ACTIVE")  # ACTIVE/HARVESTED/ABANDONED
    harvest_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    harvest_quantity: Mapped[float | None] = mapped_column(nullable=True)
    harvest_unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    notes: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    field: Mapped[Field] = relationship(back_populates="cycles")
    crop_type: Mapped[CropType] = relationship()


class Activity(Base):
    __tablename__ = "activities"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    type: Mapped[str] = mapped_column(String(40))  # planting/irrigation/fertilisation/...
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(String(1000), default="")
    quantity: Mapped[float | None] = mapped_column(nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SoilObservation(Base):
    __tablename__ = "soil_observations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    sample_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sampling_location: Mapped[str] = mapped_column(String(240), default="")
    soil_type: Mapped[str] = mapped_column(String(120), default="")
    texture: Mapped[str] = mapped_column(String(120), default="")
    ph: Mapped[float | None] = mapped_column(nullable=True)
    moisture_pct: Mapped[float | None] = mapped_column(nullable=True)
    moisture_source: Mapped[str] = mapped_column(String(40), default="USER_OBSERVATION")
    temperature_c: Mapped[float | None] = mapped_column(nullable=True)
    organic_matter_pct: Mapped[float | None] = mapped_column(nullable=True)
    nitrogen_pct: Mapped[float | None] = mapped_column(nullable=True)
    phosphorus_ppm: Mapped[float | None] = mapped_column(nullable=True)
    potassium_ppm: Mapped[float | None] = mapped_column(nullable=True)
    measurement_method: Mapped[str] = mapped_column(String(160), default="")
    # Provenance is mandatory: nothing is inferred silently.
    provenance: Mapped[str] = mapped_column(String(40), default="USER_OBSERVATION")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class IrrigationRecord(Base):
    __tablename__ = "irrigation_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    method: Mapped[str] = mapped_column(String(80), default="")
    volume_m3: Mapped[float | None] = mapped_column(nullable=True)
    duration_min: Mapped[float | None] = mapped_column(nullable=True)
    # MEASURED = user/sensor reading; ESTIMATED = modelled requirement.
    source: Mapped[str] = mapped_column(String(24), default="MEASURED")
    notes: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WeatherSnapshot(Base):
    __tablename__ = "weather_snapshots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    provider: Mapped[str] = mapped_column(String(80))
    latitude: Mapped[float] = mapped_column()
    longitude: Mapped[float] = mapped_column()
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SatelliteScene(Base):
    __tablename__ = "satellite_scenes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    provider: Mapped[str] = mapped_column(String(80))
    scene_id: Mapped[str] = mapped_column(String(160))
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cloud_cover_pct: Mapped[float | None] = mapped_column(nullable=True)
    crs: Mapped[str] = mapped_column(String(80), default="")
    resolution_m: Mapped[float | None] = mapped_column(nullable=True)
    bands: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="AVAILABLE")
    error: Mapped[str] = mapped_column(String(1000), default="")
    provider_url: Mapped[str] = mapped_column(String(1000), default="")
    processing: Mapped[str] = mapped_column(String(500), default="")
    scene_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    data_status: Mapped[str] = mapped_column(String(40), default="AVAILABLE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    indices: Mapped[list["SatelliteIndex"]] = relationship(
        back_populates="scene", cascade="all, delete-orphan"
    )


class SatelliteIndex(Base):
    __tablename__ = "satellite_indices"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scene_id: Mapped[str] = mapped_column(ForeignKey("satellite_scenes.id"), index=True)
    index_name: Mapped[str] = mapped_column(String(40))
    formula: Mapped[str] = mapped_column(String(500))
    valid_pixel_fraction: Mapped[float] = mapped_column()
    mean: Mapped[float | None] = mapped_column(nullable=True)
    p10: Mapped[float | None] = mapped_column(nullable=True)
    p50: Mapped[float | None] = mapped_column(nullable=True)
    p90: Mapped[float | None] = mapped_column(nullable=True)
    vmin: Mapped[float | None] = mapped_column(nullable=True)
    vmax: Mapped[float | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    scene: Mapped[SatelliteScene] = relationship(back_populates="indices")


class WeatherHistory(Base):
    """Daily weather observations/forecasts stored per field.

    Open-Meteo archive/forecast data is model output, not a station measurement;
    provenance and estimate flags make that distinction explicit. The unique
    constraint prevents duplicate history rows on repeated syncs/imports.
    """

    __tablename__ = "weather_history"

    __table_args__ = (
        Index("ix_weather_history_field_date", "field_id", "date"),
        UniqueConstraint("field_id", "date", "provider", name="uq_weather_history_field_date_provider"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    date: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(String(80))
    provenance: Mapped[str] = mapped_column(String(80), default="open-meteo-forecast")
    is_observed: Mapped[bool] = mapped_column(default=False)
    is_forecast: Mapped[bool] = mapped_column(default=False)
    is_estimated: Mapped[bool] = mapped_column(default=True)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    tmax_c: Mapped[float | None] = mapped_column(nullable=True)
    tmin_c: Mapped[float | None] = mapped_column(nullable=True)
    rh_max_pct: Mapped[float | None] = mapped_column(nullable=True)
    rh_min_pct: Mapped[float | None] = mapped_column(nullable=True)
    dew_point_c: Mapped[float | None] = mapped_column(nullable=True)
    precip_mm: Mapped[float | None] = mapped_column(nullable=True)
    rain_mm: Mapped[float | None] = mapped_column(nullable=True)
    snow_mm: Mapped[float | None] = mapped_column(nullable=True)
    wind_avg_ms: Mapped[float | None] = mapped_column(nullable=True)
    wind_max_ms: Mapped[float | None] = mapped_column(nullable=True)
    gust_ms: Mapped[float | None] = mapped_column(nullable=True)
    shortwave_mj_m2: Mapped[float | None] = mapped_column(nullable=True)
    et0_mm: Mapped[float | None] = mapped_column(nullable=True)
    et0_provider_mm: Mapped[float | None] = mapped_column(nullable=True)
    gdd: Mapped[float | None] = mapped_column(nullable=True)
    data_status: Mapped[str] = mapped_column(String(40), default="PROVISIONAL")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RecommendationRun(Base):
    """A persisted recommendation run, including its inputs and missing data."""

    __tablename__ = "recommendation_runs"

    __table_args__ = (Index("ix_recommendation_runs_field_created", "field_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    cycle_id: Mapped[str | None] = mapped_column(ForeignKey("crop_cycles.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recommendations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    data_status: Mapped[str] = mapped_column(String(80), default="mixed")
    engine_version: Mapped[str] = mapped_column(String(40), default="agrova-recipes-2.0")


class FieldReport(Base):
    """A generated, exportable field report snapshot."""

    __tablename__ = "field_reports"

    __table_args__ = (Index("ix_field_reports_field_created", "field_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    report_type: Mapped[str] = mapped_column(String(60), default="field_report")
    format: Mapped[str] = mapped_column(String(20), default="json")
    title: Mapped[str] = mapped_column(String(240), default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    file_path: Mapped[str] = mapped_column(String(1000), default="")
    content_type: Mapped[str] = mapped_column(String(120), default="application/json")
    size_bytes: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class CostRecord(Base):
    __tablename__ = "cost_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    cycle_id: Mapped[str | None] = mapped_column(ForeignKey("crop_cycles.id"), nullable=True)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(String(240), default="")
    amount: Mapped[float] = mapped_column()
    currency: Mapped[str] = mapped_column(String(8), default="EUR")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class RevenueRecord(Base):
    __tablename__ = "revenue_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    cycle_id: Mapped[str | None] = mapped_column(ForeignKey("crop_cycles.id"), nullable=True)
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str] = mapped_column(String(240), default="")
    amount: Mapped[float] = mapped_column()
    currency: Mapped[str] = mapped_column(String(8), default="EUR")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(80))
    entity: Mapped[str] = mapped_column(String(80))
    entity_id: Mapped[str] = mapped_column(String(32), default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    # Append-only hash chain. Legacy rows may have NULL seq/hash; new rows are
    # hashed from the latest non-null hash.
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    prev_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    audit_hash: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)


class MfaRecoveryCode(Base):
    """Single-use, hashed MFA recovery codes. Plaintext is shown only once."""

    __tablename__ = "mfa_recovery_codes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    """Active JWT session (jti) for listing/revoking individual devices."""

    __tablename__ = "user_sessions"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user_agent: Mapped[str] = mapped_column(String(400), default="")
    ip: Mapped[str] = mapped_column(String(100), default="")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)


class RecommendationFeedback(Base):
    """Accept/reject/snooze feedback on a recommendation rule/run."""

    __tablename__ = "recommendation_feedback"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    field_id: Mapped[str] = mapped_column(ForeignKey("fields.id"), index=True)
    rule_id: Mapped[str] = mapped_column(String(120), default="")
    run_id: Mapped[str | None] = mapped_column(ForeignKey("recommendation_runs.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(24))  # accepted/rejected/snoozed
    note: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Notification(Base):
    """In-app notification for alerts and recommendation events."""

    __tablename__ = "notifications"

    __table_args__ = (Index("ix_notifications_user_read", "user_id", "read_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(240))
    body: Mapped[str] = mapped_column(String(2000), default="")
    severity: Mapped[str] = mapped_column(String(24), default="info")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    entity_type: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AlertRule(Base):
    """User-defined alert rule. Rules are evaluated from stored/derived data only."""

    __tablename__ = "alert_rules"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    field_id: Mapped[str | None] = mapped_column(ForeignKey("fields.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    rule_type: Mapped[str] = mapped_column(String(60), default="severe_weather")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AlertEvent(Base):
    """Firing alert; dedupe_key prevents duplicate notifications for a rule/window."""

    __tablename__ = "alert_events"

    __table_args__ = (Index("ix_alert_events_rule_created", "rule_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    rule_id: Mapped[str | None] = mapped_column(ForeignKey("alert_rules.id"), nullable=True, index=True)
    field_id: Mapped[str | None] = mapped_column(ForeignKey("fields.id"), nullable=True, index=True)
    severity: Mapped[str] = mapped_column(String(24), default="action")
    title: Mapped[str] = mapped_column(String(240))
    body: Mapped[str] = mapped_column(String(2000), default="")
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ReportRevision(Base):
    """Versioned report payload; diffs are computed between revisions."""

    __tablename__ = "report_revisions"

    __table_args__ = (Index("ix_report_revisions_report_version", "report_id", "version"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    report_id: Mapped[str] = mapped_column(ForeignKey("field_reports.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("report_revisions.id"), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class BackgroundJob(Base):

    __tablename__ = "background_jobs"

    __table_args__ = (Index("ix_background_jobs_user_status_created", "user_id", "status", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    type: Mapped[str] = mapped_column(String(80))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="QUEUED")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IdempotencyKey(Base):
    """Stored response for repeated sync/push requests with the same key."""

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    request_hash: Mapped[str] = mapped_column(String(128))
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    response_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuthToken(Base):
    """Single-use, hashed auth tokens (email verification, password reset).

    Only a SHA-256 hash of the token is stored; the raw token is returned once
    in the development response / emailed link.
    """

    __tablename__ = "auth_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_tokens_hash"),
        Index("ix_auth_tokens_user_purpose", "user_id", "purpose"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(32))  # email_verify | password_reset
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)


class RevokedToken(Base):
    """A JWT jti revoked by logout/logout-all; access tokens are checked here."""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    reason: Mapped[str] = mapped_column(String(40), default="logout")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)


class RateLimitBucket(Base):
    """Durable fixed-window counter shared by all app workers/processes.

    A SQLite/PostgreSQL table makes the limiter shared across processes. The
    middleware falls back to per-process memory only if this table is unavailable.
    """

    __tablename__ = "rate_limit_buckets"

    key: Mapped[str] = mapped_column(String(240), primary_key=True)
    window_start: Mapped[int] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)