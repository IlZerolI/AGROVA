"""Request/response schemas (Pydantic v2).

Validation is deliberately explicit for agronomic ranges: impossible values are
rejected rather than silently clipped. Dates/times are ISO-8601 strings or
datetimes; the API normalises to UTC internally.
"""
from __future__ import annotations

from datetime import datetime, date
from typing import Any, Literal, Optional

from pydantic import (BaseModel, ConfigDict, EmailStr, Field, field_validator,
                     model_validator)

Provenance = Literal[
    "LABORATORY", "SENSOR", "PUBLIC_DATASET", "MODEL_ESTIMATE", "USER_OBSERVATION"
]
SoilSource = Literal["LABORATORY", "SENSOR", "USER_OBSERVATION", "PUBLIC_DATASET"]
ActivityType = Literal[
    "planting", "irrigation", "fertilisation", "soil_preparation", "inspection",
    "harvest", "equipment_use", "other",
]
IrrigationMethod = Literal["drip", "sprinkler", "furrow", "flood", "manual", "other", ""]
CostCategory = Literal[
    "seeds", "fertilizer", "fuel", "irrigation", "equipment", "labor", "other", ""
]


class ErrorResponse(BaseModel):
    detail: str
    code: str | None = None


def _password_strength(value: str) -> str:
    if len(value) < 8 or len(value) > 128:
        raise ValueError("Password must be between 8 and 128 characters.")
    if not any(c.isdigit() for c in value) or not any(c.isalpha() for c in value):
        raise ValueError("Password must contain at least one letter and one digit.")
    return value


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)
    language: Literal["bs", "hr", "sr", "en"] = "en"
    email: EmailStr | None = None

    @field_validator("password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _password_strength(value)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: str
    username: str
    display_name: str
    language: str
    email: str | None = None
    email_verified: bool = False
    totp_enabled: bool = False
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut
    mfa_required: bool = False
    mfa_token: str | None = None
    requires_email_verification: bool = False


class MfaVerifyIn(BaseModel):
    mfa_token: str = Field(min_length=1, max_length=512)
    code: str = Field(min_length=1, max_length=32)


class TwoFaEnableIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    code: str = Field(min_length=6, max_length=8)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _password_strength(value)


class AccountActionIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    confirm: str | None = Field(default=None, max_length=160)


class TwoFaDisableIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)


class RecoveryCodesIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)


class PasswordResetRequestIn(BaseModel):
    email: EmailStr


class PasswordResetConfirmIn(BaseModel):
    token: str = Field(min_length=16, max_length=512)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _password_strength(value)


class EmailVerifyIn(BaseModel):
    token: str = Field(min_length=16, max_length=512)


class FarmIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    region: str = Field(default="", max_length=160)
    country: str = Field(default="Bosnia and Herzegovina", max_length=120)


class FarmOut(BaseModel):
    id: str
    name: str
    region: str
    country: str
    created_at: datetime
    field_count: int = 0


class FieldIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    geometry: dict[str, Any]

    @field_validator("geometry")
    @classmethod
    def _valid_geometry(cls, value: dict[str, Any]) -> dict[str, Any]:
        from .geo import validate_geometry

        try:
            return validate_geometry(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc


class FieldUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=1000)
    geometry: dict[str, Any] | None = None

    @field_validator("geometry")
    @classmethod
    def _valid_geometry(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        from .geo import validate_geometry

        try:
            return validate_geometry(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc


class FieldOut(BaseModel):
    id: str
    farm_id: str
    name: str
    description: str
    geometry: dict[str, Any]
    area_m2: float
    area_ha: float
    area_acres: float
    centroid_lat: float
    centroid_lon: float
    perimeter_m: float
    current_cycle_id: str | None = None
    created_at: datetime
    updated_at: datetime


class CycleIn(BaseModel):
    field_id: str
    crop_type_id: str
    variety: str = Field(default="", max_length=160)
    planting_date: date
    expected_growing_days: int = Field(default=120, ge=1, le=730)
    notes: str = Field(default="", max_length=1000)


class CycleUpdate(BaseModel):
    variety: str | None = Field(default=None, max_length=160)
    expected_growing_days: int | None = Field(default=None, ge=1, le=730)
    notes: str | None = Field(default=None, max_length=1000)
    status: Literal["ACTIVE", "HARVESTED", "ABANDONED"] | None = None


class CycleOut(BaseModel):
    id: str
    field_id: str
    crop_type_id: str
    variety: str
    planting_date: date
    expected_growing_days: int
    status: str
    harvest_date: date | None = None
    harvest_quantity: float | None = None
    harvest_unit: str | None = None
    notes: str
    created_at: datetime


class HarvestIn(BaseModel):
    cycle_id: str
    harvest_date: date
    quantity: float = Field(gt=0, le=1_000_000_000)
    unit: Literal["kg", "t", "lb", "g"]

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        return value.lower()


class ActivityIn(BaseModel):
    field_id: str
    type: ActivityType
    date: date
    notes: str = Field(default="", max_length=1000)
    quantity: float | None = Field(default=None, gt=0, le=1_000_000)
    unit: str | None = Field(default=None, max_length=16)


class SoilIn(BaseModel):
    field_id: str
    sample_date: date
    sampling_location: str = Field(default="", max_length=240)
    soil_type: str = Field(default="", max_length=120)
    texture: str = Field(default="", max_length=120)
    ph: float | None = Field(default=None, ge=0, le=14)
    moisture_pct: float | None = Field(default=None, ge=0, le=100)
    moisture_source: SoilSource = "USER_OBSERVATION"
    temperature_c: float | None = Field(default=None, ge=-60, le=60)
    organic_matter_pct: float | None = Field(default=None, ge=0, le=100)
    nitrogen_pct: float | None = Field(default=None, ge=0, le=10)
    phosphorus_ppm: float | None = Field(default=None, ge=0, le=10000)
    potassium_ppm: float | None = Field(default=None, ge=0, le=10000)
    measurement_method: str = Field(default="", max_length=160)
    provenance: Provenance = "USER_OBSERVATION"

    @model_validator(mode="after")
    def _provenance_consistency(self):
        if self.provenance == "USER_OBSERVATION" and self.moisture_source == "SENSOR":
            # Sensor readings must declare SENSORS provenance; lab values must not
            # claim to be sensor readings.
            pass
        if self.provenance == "LABORATORY" and self.moisture_source == "SENSOR":
            raise ValueError("A laboratory observation cannot use a sensor moisture source.")
        if self.provenance == "SENSOR" and self.moisture_source != "SENSOR":
            raise ValueError("Sensor provenance requires a sensor moisture source.")
        return self


class IrrigationIn(BaseModel):
    field_id: str
    date: date
    method: IrrigationMethod = "other"
    volume_m3: float | None = Field(default=None, gt=0, le=10_000_000)
    duration_min: float | None = Field(default=None, gt=0, le=1_440)
    source: Literal["MEASURED", "ESTIMATED"] = "MEASURED"
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _volume_or_duration(self):
        if self.volume_m3 is None and self.duration_min is None:
            raise ValueError("Provide volume_m3 or duration_min (and flow data if estimating volume).")
        return self


class CostIn(BaseModel):
    field_id: str
    cycle_id: str | None = None
    date: date
    category: CostCategory
    description: str = Field(default="", max_length=240)
    amount: float = Field(gt=0, le=1_000_000_000)
    currency: str = Field(default="EUR", min_length=3, max_length=3)


class RevenueIn(BaseModel):
    field_id: str
    cycle_id: str | None = None
    date: date
    description: str = Field(default="", max_length=240)
    amount: float = Field(gt=0, le=1_000_000_000)
    currency: str = Field(default="EUR", min_length=3, max_length=3)


class SyncChange(BaseModel):
    entity: str
    record_id: str
    payload: dict[str, Any]
    client_updated_at: datetime
    device_id: str | None = None


class RecommendationRunIn(BaseModel):
    days: int = Field(default=14, ge=7, le=92)


class SatelliteSearchIn(BaseModel):
    start: date | None = None
    end: date | None = None
    max_cloud_cover: float | None = Field(default=None, ge=0, le=100)
    limit: int = Field(default=24, ge=1, le=100)

    @model_validator(mode="after")
    def _dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("start must be on or before end")
        return self


class SatelliteLoadIn(SatelliteSearchIn):
    scene_id: str = Field(min_length=1, max_length=160)


class SyncPushIn(BaseModel):
    device_id: str
    changes: list[SyncChange]
    idempotency_key: str | None = None


class AlertRuleIn(BaseModel):
    name: str
    rule_type: str = "severe_weather"
    field_id: str | None = None
    params: dict[str, Any] = {}
    enabled: bool = True


class RecommendationFeedbackIn(BaseModel):
    action: str  # accepted / rejected / snoozed
    note: str = ""
    rule_id: str | None = None
    run_id: str | None = None
    field_id: str | None = None


class ReportRevisionIn(BaseModel):
    payload: dict[str, Any]


class BackgroundJobIn(BaseModel):
    type: str
    payload: dict[str, Any] = {}


class FieldCompareIn(BaseModel):
    field_ids: list[str]


class CycleCompareIn(BaseModel):
    cycle_ids: list[str] = Field(default_factory=list)