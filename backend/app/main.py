"""AGROVA API: authentication, farm/field management, crop cycles, soil,
weather, water balance, satellite ingestion, recommendations, yield/finance
and offline sync.

All agricultural calculations live in separate modules (agri.py, weather.py,
satellite.py, recommendations.py) and never inside this router.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import shutil
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from logging.handlers import RotatingFileHandler

from . import agri, analytics, exports, geo, recommendations, satellite, stac, weather
from .backup import start_backup_scheduler
from .config import DATA_DIR, settings, validate_production_config
from .db import Base, SessionLocal, engine, get_db
from .emailer import EmailUnavailable, send_email
from .mfa import (
    decrypt_secret,
    encrypt_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    totp_uri,
    verify_totp,
)
from .ratelimit import rate_limiter
from .request_context import set_request_id
from .models import (
    Activity, AlertEvent, AlertRule, AuditLog, BackgroundJob, CostRecord, CropCycle,
    CropType, Farm, Field, IdempotencyKey, IrrigationRecord, MfaRecoveryCode,
    Notification, RecommendationFeedback, RecommendationRun, ReportRevision,
    RevenueRecord, SatelliteIndex, SatelliteScene, SoilObservation, User, UserSession,
    FieldReport, AuthToken, RevokedToken, WeatherHistory, utcnow, utcnow_naive,
)
from .migrations import SCHEMA_VERSION
from .schemas import (
    ActivityIn, CostIn, CycleIn, CycleUpdate, EmailVerifyIn, FarmIn, HarvestIn,
    IrrigationIn, LoginIn, MfaVerifyIn, PasswordResetConfirmIn, PasswordResetRequestIn,
    RecommendationRunIn, RegisterIn, RevenueIn, SatelliteLoadIn, SatelliteSearchIn, SoilIn,
    SyncPushIn, PasswordChangeIn, AccountActionIn, TwoFaDisableIn, TwoFaEnableIn,
    RecoveryCodesIn, AlertRuleIn, RecommendationFeedbackIn, ReportRevisionIn,
    BackgroundJobIn, FieldCompareIn, CycleCompareIn,
)
from .security import (
    create_mfa_token,
    create_token,
    decode_token,
    hash_password,
    is_access_token,
    verify_password,
)


# ---------------------------------------------------------------------------
# App lifecycle / error handling
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    from . import migrations

    validate_production_config()
    migrations.migrate()
    Base.metadata.create_all(bind=engine)
    if settings.seed_demo:
        from . import seed

        with SessionLocal() as session:
            seed.seed_demo(session)
    backup_scheduler = start_backup_scheduler()
    try:
        yield
    finally:
        if backup_scheduler is not None:
            backup_scheduler[1].set()


app = FastAPI(title="AGROVA API", version="2.0.0", description="Precision agriculture platform", lifespan=lifespan)

# ---------------------------------------------------------------------------
# Structured request logging and a durable/shared rate limiter. Counters live
# in SQLite (or PostgreSQL) so multiple workers share one budget; if the DB is
# unavailable the limiter falls back to per-process memory and logs a warning.
# ---------------------------------------------------------------------------
LOG_DIR = DATA_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("agrova")
logger.setLevel(logging.INFO)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        if getattr(record, "request_id", None):
            payload["request_id"] = record.request_id
        return json.dumps(payload, default=str)


if not logger.handlers:
    _formatter = JsonFormatter() if os.environ.get("AGROVA_LOG_JSON") == "1" else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    _file_handler = RotatingFileHandler(
        LOG_DIR / "agrova.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    _file_handler.setFormatter(_formatter)
    logger.addHandler(_file_handler)
    logger.propagate = False

RATE_LIMIT_PER_MINUTE = int(os.environ.get("AGROVA_RATE_LIMIT_PER_MINUTE", "600"))
LOGIN_RATE_PER_MINUTE = int(os.environ.get("AGROVA_LOGIN_RATE_PER_MINUTE", "60"))

METRICS: dict[str, int] = {
    "requests_total": 0,
    "errors_total": 0,
    "rate_limited_total": 0,
    "backup_cycles_total": 0,
    "backup_failures_total": 0,
}

if settings.sentry_dsn:
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.sentry_environment,
            traces_sample_rate=float(os.environ.get("AGROVA_SENTRY_TRACES_RATE", "0")),
        )
        logger.info("sentry_initialized environment=%s", settings.sentry_environment)
    except Exception:
        logger.warning("sentry_init_failed install_or_config_error", exc_info=True)


def _security_headers(request) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' "
            "https://*.cartocdn.com; img-src 'self' data: blob: https://*.cartocdn.com; "
            "connect-src 'self' https://*.cartocdn.com; worker-src 'self' blob:; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        ),
    }
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0] == "https"
    if secure:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers


def _apply_security_headers(response, request) -> None:
    for key, value in _security_headers(request).items():
        response.headers[key] = value


@app.middleware("http")
async def hardening_middleware(request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    set_request_id(request_id)
    if request.method in {"POST", "PUT", "PATCH"}:
        try:
            content_length = int(request.headers.get("content-length") or 0)
        except ValueError:
            content_length = 0
        if content_length > settings.max_upload_bytes:
            logger.warning("body_too_large ip=%s path=%s bytes=%s", request.client.host if request.client else "local", request.url.path, content_length)
            response = JSONResponse(
                {"detail": "Request body too large", "code": "body_too_large"},
                status_code=413,
                headers={"X-Request-ID": request_id},
            )
            _apply_security_headers(response, request)
            return response
    if request.url.path.startswith("/api/"):
        is_login = request.url.path.endswith("/auth/login")
        limit = LOGIN_RATE_PER_MINUTE if is_login else RATE_LIMIT_PER_MINUTE
        client = request.client.host if request.client else "local"
        # Durable/shared counter: all workers against the same database share it.
        key = f"{client}:{'login' if is_login else 'api'}"
        allowed, retry_after, _count = rate_limiter.hit(key, limit)
        if not allowed:
            logger.warning("rate_limit ip=%s path=%s retry=%s", client, request.url.path, retry_after)
            METRICS["rate_limited_total"] += 1
            response = JSONResponse(
                {"detail": "Rate limit exceeded", "code": "rate_limited"},
                status_code=429,
                headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
            )
            _apply_security_headers(response, request)
            return response

    start = time.time()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("unhandled_error method=%s path=%s ip=%s", request.method, request.url.path, request.client.host if request.client else "local")
        raise
    logger.info(
        "request id=%s method=%s path=%s status=%s duration_ms=%.1f ip=%s",
        request_id,
        request.method,
        request.url.path,
        getattr(response, "status_code", None),
        (time.time() - start) * 1000,
        request.client.host if request.client else "local",
        extra={"request_id": request_id},
    )
    response.headers["X-Request-ID"] = request_id
    _apply_security_headers(response, request)
    METRICS["requests_total"] += 1
    if response.status_code >= 500:
        METRICS["errors_total"] += 1
    return response
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(404)
async def _not_found(_request, _exc):
    return JSONResponse(status_code=404, content={"detail": "Not found", "code": "not_found"})


@app.exception_handler(Exception)
async def _unhandled_error(request, exc):
    """Log with the request id and optionally forward to Sentry.

    A catch-all keeps the API from leaking stack traces; structured logs and the
    request id remain the operational breadcrumb.
    """
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    logger.error(
        "unhandled_error request_id=%s method=%s path=%s ip=%s",
        request_id,
        request.method,
        request.url.path,
        request.client.host if request.client else "local",
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    if settings.sentry_dsn:
        try:
            import sentry_sdk

            sentry_sdk.capture_exception(exc)
        except Exception:
            logger.warning("sentry_capture_failed", exc_info=True)
    METRICS["errors_total"] += 1
    response = JSONResponse(
        {"detail": "Internal server error", "code": "internal_error", "request_id": request_id},
        status_code=500,
        headers={"X-Request-ID": request_id},
    )
    _apply_security_headers(response, request)
    return response


bearer = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Auth and ownership helpers
# ---------------------------------------------------------------------------
def _naive_expiry(payload: dict[str, Any]) -> datetime | None:
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    return datetime.fromtimestamp(float(exp), timezone.utc).replace(tzinfo=None)


def _revoke_payload(db: Session, payload: dict[str, Any], reason: str) -> None:
    jti = payload.get("jti")
    expires = _naive_expiry(payload)
    if not jti or expires is None:
        return
    db.add(RevokedToken(
        jti=str(jti), user_id=payload.get("sub"), expires_at=expires, reason=reason,
        created_at=utcnow_naive(),
    ))
    db.commit()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing authentication token")
    payload = decode_token(credentials.credentials)
    if not payload:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    user = db.get(User, payload["sub"])
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    if not is_access_token(payload, user.token_version):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired, revoked, or MFA required")
    jti = payload.get("jti")
    if jti:
        session = db.get(UserSession, str(jti))
        if session is None or session.revoked_at is not None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session revoked")
        if db.get(RevokedToken, str(jti)) is not None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session revoked")
    return user


def get_farm_or_404(user: User, farm_id: str, db: Session) -> Farm:
    farm = db.get(Farm, farm_id)
    if farm is None or farm.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Farm not found")
    return farm


def get_field_or_404(user: User, field_id: str, db: Session) -> Field:
    field = db.get(Field, field_id)
    if field is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Field not found")
    farm = db.get(Farm, field.farm_id)
    if farm is None or farm.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Field not found")
    return field


def get_cycle_or_404(user: User, cycle_id: str, db: Session) -> CropCycle:
    cycle = db.get(CropCycle, cycle_id)
    if cycle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Crop cycle not found")
    field = db.get(Field, cycle.field_id)
    if field is None or db.get(Farm, field.farm_id) is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Crop cycle not found")
    return cycle


def get_crop_or_404(db: Session, crop_type_id: str, user: User) -> CropType:
    crop = db.get(CropType, crop_type_id)
    if crop is None or (crop.owner_id is not None and crop.owner_id != user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Crop type not found")
    return crop


def _audit_hash(prev_hash: str, row: AuditLog) -> str:
    """Hash the immutable audit fields plus the previous hash (tamper-evident)."""
    payload = json.dumps(
        {
            "seq": row.seq,
            "user_id": row.user_id,
            "action": row.action,
            "entity": row.entity,
            "entity_id": row.entity_id,
            "details": row.details,
            "created_at": (
            row.created_at.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
            if row.created_at and row.created_at.tzinfo
            else (row.created_at.isoformat() if row.created_at else None)
        ),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(f"{prev_hash}|{payload}".encode("utf-8")).hexdigest()


def _audit(db: Session, user: User | None, action: str, entity: str, entity_id: str, details: dict | None = None) -> None:
    last_stmt = select(AuditLog).where(AuditLog.audit_hash.is_not(None))
    if user is not None:
        last_stmt = last_stmt.where(AuditLog.user_id == user.id)
    last = db.execute(last_stmt.order_by(AuditLog.seq.desc()).limit(1)).scalars().first()
    seq = int(last.seq or 0) + 1 if last and last.seq is not None else 1
    prev = str(last.audit_hash) if last and last.audit_hash else "GENESIS"
    row = AuditLog(
        id=uuid.uuid4().hex,
        user_id=user.id if user else None,
        action=action,
        entity=entity,
        entity_id=entity_id,
        details=details or {},
        created_at=utcnow_naive(),
        seq=seq,
        prev_hash=prev,
    )
    row.audit_hash = _audit_hash(prev, row)
    db.add(row)


def _verify_audit_integrity(db: Session, user_id: str | None = None) -> dict[str, Any]:
    stmt = select(AuditLog).order_by(AuditLog.seq.asc(), AuditLog.created_at.asc())
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    rows = db.execute(stmt).scalars().all()
    expected_prev = "GENESIS"
    verified = 0
    legacy = 0
    issues: list[dict[str, Any]] = []
    for row in rows:
        if row.audit_hash:
            expected = _audit_hash(expected_prev, row)
            if row.prev_hash != expected_prev or row.audit_hash != expected:
                issues.append({"id": row.id, "seq": row.seq, "reason": "hash_chain_mismatch"})
            else:
                verified += 1
            expected_prev = str(row.audit_hash)
        else:
            legacy += 1
    return {
        "ok": not issues,
        "verified_entries": verified,
        "legacy_entries": legacy,
        "issues": issues[:100],
        "issue_count": len(issues),
    }


def _notify(db: Session, user: User, title: str, body: str = "", severity: str = "info",
            entity_type: str = "", entity_id: str = "") -> Notification:
    existing = db.execute(
        select(Notification).where(
            Notification.user_id == user.id,
            Notification.title == title,
            Notification.entity_type == entity_type,
            Notification.entity_id == entity_id,
        )
    ).scalars().first()
    if existing is not None:
        return existing
    notification = Notification(
        id=uuid.uuid4().hex, user_id=user.id, title=title[:240], body=body[:2000],
        severity=severity, entity_type=entity_type, entity_id=entity_id,
    )
    db.add(notification)
    db.flush()
    return notification


def _field_metrics(field: Field, db: Session) -> dict[str, Any]:
    cycles = db.query(CropCycle).filter(CropCycle.field_id == field.id).all()
    activities = db.query(Activity).filter(Activity.field_id == field.id).all()
    soil = db.query(SoilObservation).filter(SoilObservation.field_id == field.id).all()
    irrigation = db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id).all()
    weather = db.query(WeatherHistory).filter(WeatherHistory.field_id == field.id).all()
    return {
        "field_id": field.id,
        "name": field.name,
        "area_m2": field.area_m2,
        "cycles": len(cycles),
        "active_cycles": sum(1 for c in cycles if c.status == "ACTIVE"),
        "activities": len(activities),
        "soil_observations": len(soil),
        "irrigation_records": len(irrigation),
        "weather_days": len(weather),
        "latest_soil_ph": soil[0].ph if soil else None,
        "latest_moisture_pct": soil[0].moisture_pct if soil else None,
    }


def _cycle_metrics(cycle: CropCycle, db: Session) -> dict[str, Any]:
    activities = db.query(Activity).filter(Activity.field_id == cycle.field_id).all()
    irrigation = db.query(IrrigationRecord).filter(IrrigationRecord.field_id == cycle.field_id).all()
    return {
        "cycle_id": cycle.id,
        "field_id": cycle.field_id,
        "crop_type_id": cycle.crop_type_id,
        "variety": cycle.variety,
        "status": cycle.status,
        "planting_date": _iso(cycle.planting_date),
        "harvest_date": _iso(cycle.harvest_date),
        "harvest_quantity": cycle.harvest_quantity,
        "activities": len(activities),
        "irrigation_records": len(irrigation),
    }


def _field_quality(field: Field, db: Session) -> dict[str, Any]:
    weather = db.query(WeatherHistory).filter(WeatherHistory.field_id == field.id).all()
    soil = db.query(SoilObservation).filter(SoilObservation.field_id == field.id).all()
    irrigation = db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id).all()
    runs = db.query(RecommendationRun).filter(RecommendationRun.field_id == field.id).all()
    reports = db.query(FieldReport).filter(FieldReport.field_id == field.id).all()
    checks: list[dict[str, Any]] = []
    score = 100

    def check(name: str, status: str, detail: str, impact: int) -> None:
        nonlocal score
        checks.append({"name": name, "status": status, "detail": detail, "impact": impact})
        if status != "ok":
            score -= impact

    check("weather_history", "ok" if weather else "missing",
          f"{len(weather)} weather days" if weather else "No weather history for this field",
          25 if not weather else 0)
    check("soil_observations", "ok" if soil else "missing",
          f"{len(soil)} soil observations" if soil else "No soil observations",
          20 if not soil else 0)
    check("irrigation_records", "ok" if irrigation else "warning",
          f"{len(irrigation)} irrigation records" if irrigation else "No irrigation records",
          10 if not irrigation else 0)
    check("recommendation_runs", "ok" if runs else "warning",
          f"{len(runs)} recommendation runs" if runs else "No recommendation runs",
          10 if not runs else 0)
    check("reports", "ok" if reports else "warning",
          f"{len(reports)} reports" if reports else "No field reports",
          5 if not reports else 0)
    if soil and soil[0].moisture_pct is not None and not 0 <= soil[0].moisture_pct <= 100:
        check("soil_moisture_range", "invalid", "Latest moisture is outside 0-100%", 30)
    if soil and soil[0].ph is not None and not 0 <= soil[0].ph <= 14:
        check("soil_ph_range", "invalid", "Latest pH is outside 0-14", 30)
    return {
        "field_id": field.id,
        "quality_score": max(0, min(100, score)),
        "checks": checks,
        "gaps": [c["name"] for c in checks if c["status"] in ("missing", "invalid")],
        "limitations": [
            "Quality is based on recorded data coverage and simple range checks; it is not a soil, weather or crop model.",
            "Missing records are not imputed and do not prove the field is unmanaged.",
        ],
    }


def _evaluate_alert_rule(rule: AlertRule, field: Field, db: Session) -> dict[str, Any] | None:
    metric = str(rule.params.get("metric", "tmax_c"))
    threshold = float(rule.params.get("threshold", 0))
    operator = str(rule.params.get("operator", ">="))
    latest = db.query(WeatherHistory).filter(WeatherHistory.field_id == field.id) \
        .order_by(WeatherHistory.date.desc()).first()
    if latest is None:
        return None
    value = getattr(latest, metric, None)
    if value is None:
        return None
    if operator == ">=":
        triggered = float(value) >= threshold
    elif operator == "<=":
        triggered = float(value) <= threshold
    elif operator == ">":
        triggered = float(value) > threshold
    elif operator == "<":
        triggered = float(value) < threshold
    else:
        raise ValueError("operator must be one of >=, <=, >, <")
    if not triggered:
        return None
    day = latest.date.date().isoformat() if hasattr(latest.date, "date") else str(latest.date)[:10]
    dedupe_key = f"alert:{rule.id}:{field.id}:{metric}:{day}:{round(float(value), 2)}"
    existing = db.execute(select(AlertEvent).where(AlertEvent.dedupe_key == dedupe_key)).scalars().first()
    if existing is not None:
        return {"created": False, "event": existing}
    event = AlertEvent(
        id=uuid.uuid4().hex, user_id=rule.user_id, rule_id=rule.id, field_id=field.id,
        severity="severe" if threshold >= 30 else "action",
        title=f"{rule.name}: {metric} {float(value):.1f} {operator} {threshold:.1f}",
        body=f"Latest weather observation on {day} recorded {float(value):.1f}; rule evaluated from stored weather data.",
        dedupe_key=dedupe_key,
    )
    db.add(event)
    db.flush()
    _notify(db, db.get(User, rule.user_id), event.title, event.body, "warning",
            "alert_event", event.id)
    db.commit()
    return {"created": True, "event": event}


def _diff_payload(left: Any, right: Any, path: str = "$") -> list[dict[str, Any]]:
    if type(left) is not type(right):
        return [{"path": path, "left": left, "right": right}]
    if isinstance(left, dict):
        out = []
        for key in sorted(set(left) | set(right)):
            out.extend(_diff_payload(left.get(key), right.get(key), f"{path}.{key}"))
        return out
    if isinstance(left, list):
        out = []
        for index in range(max(len(left), len(right))):
            if index < len(left) and index < len(right):
                out.extend(_diff_payload(left[index], right[index], f"{path}[{index}]"))
            elif index < len(left):
                out.append({"path": f"{path}[{index}]", "left": left[index], "right": None})
            else:
                out.append({"path": f"{path}[{index}]", "left": None, "right": right[index]})
        return out
    return [] if left == right else [{"path": path, "left": left, "right": right}]


def _idempotent(func):
    """Store a sync/push response keyed by Idempotency-Key and user."""

    def wrapper(request: Request, payload: SyncPushIn,
                user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
        key = request.headers.get("Idempotency-Key") if request is not None else None
        if key:
            request_hash = hashlib.sha256(
                json.dumps(payload.model_dump(mode="json"), sort_keys=True, default=str).encode()
            ).hexdigest()
            existing = db.execute(
                select(IdempotencyKey).where(IdempotencyKey.key == key,
                                            IdempotencyKey.user_id == user.id)
            ).scalars().first()
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        detail={"code": "idempotency_key_reuse",
                                                "message": "This Idempotency-Key was used with a different payload."})
                return existing.response_json
        response = func(payload, user, db)
        if key:
            db.add(IdempotencyKey(
                key=key, user_id=user.id, request_hash=request_hash,
                status_code=200, response_json=response,
                expires_at=utcnow_naive() + timedelta(hours=24),
            ))
            db.commit()
        return response

    return wrapper


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    # Aware values are converted to UTC first; naive values are already UTC.
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat()


def _public_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "language": user.language,
        "email": user.email,
        "email_verified": bool(user.email_verified_at),
        "totp_enabled": bool(user.totp_enabled),
        "created_at": _iso(user.created_at),
    }


def _token_response(user: User, db: Session | None = None, **extra: Any) -> dict[str, Any]:
    token = create_token(user.id, token_version=user.token_version)
    if db is not None:
        payload = decode_token(token)
        if payload and payload.get("jti"):
            db.add(UserSession(
                jti=str(payload["jti"]),
                user_id=user.id,
                created_at=utcnow(),
                last_seen_at=utcnow(),
                user_agent="unknown",
                ip="unknown",
            ))
            db.commit()
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _public_user(user),
        **extra,
    }


def _new_auth_token(db: Session, user: User, purpose: str, *, minutes: int | None = None,
                    hours: int | None = None) -> str:
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if hours is not None:
        expires = utcnow_naive() + timedelta(hours=hours)
    else:
        expires = utcnow_naive() + timedelta(minutes=minutes or 60)
    db.add(AuthToken(
        id=uuid.uuid4().hex,
        user_id=user.id,
        token_hash=token_hash,
        purpose=purpose,
        expires_at=expires,
        created_at=utcnow_naive(),
    ))
    db.commit()
    return raw


def _auth_token_by_hash(db: Session, token: str, purpose: str) -> AuthToken | None:
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = utcnow_naive()
    return (
        db.query(AuthToken)
        .filter(
            AuthToken.token_hash == token_hash,
            AuthToken.purpose == purpose,
            AuthToken.used_at.is_(None),
            AuthToken.expires_at > now,
        )
        .first()
    )


def _consume_auth_token(db: Session, token: AuthToken) -> None:
    token.used_at = utcnow_naive()
    db.commit()


def _verification_url(token: str) -> str:
    return f"{settings.app_url}/verify-email?token={token}"


def _reset_url(token: str) -> str:
    return f"{settings.app_url}/reset-password?token={token}"


def _deliver_verification(db: Session, user: User) -> str | None:
    if not user.email:
        return None
    raw = _new_auth_token(
        db, user, "email_verify", hours=settings.email_verification_ttl_hours
    )
    url = _verification_url(raw)
    try:
        send_email(
            user.email,
            "Verify your AGROVA email",
            f"Verify your AGROVA email address by opening this link: {url}\n\n"
            "If you did not create this account, ignore this message.",
        )
    except EmailUnavailable:
        logger.warning("verification_email_unavailable user=%s", user.id)
    return url if settings.dev_show_reset_tokens else None


def _deliver_reset(db: Session, user: User) -> str | None:
    if not user.email:
        return None
    raw = _new_auth_token(db, user, "password_reset", minutes=settings.password_reset_ttl_minutes)
    url = _reset_url(raw)
    try:
        send_email(
            user.email,
            "Reset your AGROVA password",
            f"Reset your AGROVA password by opening this link: {url}\n\n"
            f"The link expires in {settings.password_reset_ttl_minutes} minutes. "
            "If you did not request this, no action is needed.",
        )
    except EmailUnavailable:
        logger.warning("reset_email_unavailable user=%s", user.id)
    return url if settings.dev_show_reset_tokens else None


def _plain(obj: Any) -> dict[str, Any]:
    """SQLAlchemy model → plain dict (no internals, no secrets)."""
    return {k: v for k, v in obj.__dict__.items() if not k.startswith("_") and k != "password_hash"}


def _parse_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _naive_utc(value)
    text = str(value)
    try:
        return _naive_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _today() -> date:
    return datetime.now(timezone.utc).date()


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------
def _field_out(field: Field) -> dict[str, Any]:
    area_acres = field.area_m2 / 4046.8564224
    return {
        "id": field.id,
        "farm_id": field.farm_id,
        "name": field.name,
        "description": field.description,
        "geometry": field.geometry,
        "area_m2": round(field.area_m2, 2),
        "area_ha": round(field.area_m2 / 10_000, 6),
        "area_acres": round(area_acres, 6),
        "perimeter_m": geo.geometry_perimeter_m(field.geometry),
        "centroid_lat": field.centroid_lat,
        "centroid_lon": field.centroid_lon,
        "current_cycle_id": field.active_cycle.id if field.active_cycle else None,
        "created_at": _iso(field.created_at),
        "updated_at": _iso(field.updated_at),
    }


def _crop_name(crop: CropType, lang: str = "en") -> str:
    return getattr(crop, f"name_{lang}", None) or crop.name_en


def _cycle_payload(cycle: CropCycle, db: Session, field: Field | None = None) -> dict[str, Any]:
    crop = db.get(CropType, cycle.crop_type_id)
    field_obj = field or db.get(Field, cycle.field_id)
    area_ha = field_obj.area_m2 / 10_000 if field_obj else None
    qty_kg = agri.to_kg(cycle.harvest_quantity, cycle.harvest_unit) if (
        cycle.harvest_quantity is not None and cycle.harvest_unit
    ) else None
    yield_kgha = qty_kg / area_ha if qty_kg is not None and area_ha else None
    return {
        "id": cycle.id,
        "field_id": cycle.field_id,
        "crop_type_id": cycle.crop_type_id,
        "crop_key": crop.key if crop else None,
        "crop_name_en": crop.name_en if crop else None,
        "crop_name_bs": crop.name_bs if crop else None,
        "crop_name_hr": crop.name_hr if crop else None,
        "crop_name_sr": crop.name_sr if crop else None,
        "variety": cycle.variety,
        "planting_date": _iso(cycle.planting_date),
        "expected_growing_days": cycle.expected_growing_days,
        "status": cycle.status,
        "harvest_date": _iso(cycle.harvest_date),
        "harvest_quantity": cycle.harvest_quantity,
        "harvest_unit": cycle.harvest_unit,
        "harvest_quantity_kg": round(qty_kg, 4) if qty_kg is not None else None,
        "yield_kg_ha": round(yield_kgha, 4) if yield_kgha is not None else None,
        "frost_threshold_c": crop.frost_threshold_c if crop else None,
        "heat_threshold_c": crop.heat_threshold_c if crop else None,
        "t_base_c": crop.t_base_c if crop else None,
        "notes": cycle.notes,
        "created_at": _iso(cycle.created_at),
        "updated_at": _iso(cycle.updated_at),
    }


def _field_detail(field: Field, db: Session) -> dict[str, Any]:
    active = field.active_cycle
    crop = db.get(CropType, active.crop_type_id) if active else None
    return {
        "field": _field_out(field),
        "active_cycle": _cycle_payload(active, db, field) if active else None,
        "crop": {
            "id": crop.id, "key": crop.key, "name_en": crop.name_en, "name_bs": crop.name_bs,
            "name_hr": crop.name_hr, "name_sr": crop.name_sr,
        } if crop else None,
        "counts": {
            "soil_observations": db.query(SoilObservation).filter(SoilObservation.field_id == field.id).count(),
            "activities": db.query(Activity).filter(Activity.field_id == field.id).count(),
            "irrigation_records": db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id).count(),
            "satellite_scenes": db.query(SatelliteScene).filter(SatelliteScene.field_id == field.id).count(),
        },
    }


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@app.post("/api/auth/register", response_model=None)
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Username already exists")
    email = str(payload.email).lower() if payload.email else None
    if email and db.query(User).filter(User.email == email).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    verified = bool(email and not settings.require_email_verification)
    user = User(
        id=uuid.uuid4().hex,
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        language=payload.language,
        email=email,
        email_verified_at=utcnow() if verified else None,
        created_at=utcnow(),
    )
    db.add(user)
    db.commit()
    _audit(db, user, "user.register", "users", user.id, {"username": user.username, "email": bool(email)})
    db.commit()

    verification_url = _deliver_verification(db, user) if (email and settings.require_email_verification) else None
    if settings.require_email_verification and email and not user.email_verified_at:
        return {
            "requires_email_verification": True,
            "message": "Check your email to verify your account before signing in.",
            "user": _public_user(user),
            "verification_url": verification_url,
        }
    return _token_response(user, db, verification_url=verification_url)


@app.post("/api/auth/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == payload.username).first()
    now = utcnow_naive()
    if user is not None and user.locked_until and user.locked_until > now:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "account_locked", "message": "Too many failed attempts. Try again later."},
        )
    if user is None or not verify_password(payload.password, user.password_hash):
        if user is not None:
            user.failed_login_attempts = int(user.failed_login_attempts or 0) + 1
            if user.failed_login_attempts >= 5:
                user.locked_until = utcnow_naive() + timedelta(minutes=15)
                user.failed_login_attempts = 0
            db.commit()
            _audit(db, user, "user.login_failed", "users", user.id, {"username": user.username})
            db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")

    user.failed_login_attempts = 0
    user.locked_until = None
    db.commit()
    _audit(db, user, "user.login", "users", user.id, {})
    db.commit()

    if user.totp_enabled:
        return {
            "mfa_required": True,
            "mfa_token": create_mfa_token(user.id, user.token_version),
            "user": _public_user(user),
        }
    if settings.require_email_verification and user.email and not user.email_verified_at:
        return {
            "requires_email_verification": True,
            "message": "Verify your email address before signing in.",
            "user": _public_user(user),
        }
    return _token_response(user, db)


@app.post("/api/auth/mfa/verify")
def mfa_verify(payload: MfaVerifyIn, db: Session = Depends(get_db)):
    token = decode_token(payload.mfa_token)
    if not token or token.get("purpose") != "mfa":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired MFA challenge")
    user = db.get(User, token.get("sub"))
    if user is None or not user.totp_enabled or int(token.get("tv", -1)) != int(user.token_version):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "MFA challenge is no longer valid")
    try:
        secret = decrypt_secret(user.totp_secret or "")
    except ValueError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "MFA is misconfigured")
    step = verify_totp(secret, payload.code, user.totp_last_step)
    if step is None:
        recovery = (
            db.query(MfaRecoveryCode)
            .filter(
                MfaRecoveryCode.user_id == user.id,
                MfaRecoveryCode.used_at.is_(None),
                MfaRecoveryCode.code_hash == hash_recovery_code(payload.code),
            )
            .first()
        )
        if recovery is not None:
            recovery.used_at = utcnow()
            db.commit()
            _audit(db, user, "auth.mfa_recovery_login", "users", user.id, {})
            db.commit()
            return _token_response(user, db)
        _audit(db, user, "auth.mfa_failed", "users", user.id, {})
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid MFA code")
    user.totp_last_step = step
    db.commit()
    _audit(db, user, "auth.mfa_login", "users", user.id, {})
    db.commit()
    return _token_response(user, db)


@app.post("/api/auth/2fa/setup")
def twofa_setup(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "2FA is already enabled")
    secret = generate_totp_secret()
    user.totp_secret = encrypt_secret(secret)
    user.totp_enabled = False
    user.totp_last_step = None
    db.commit()
    return {
        "enabled": False,
        "secret": secret,
        "uri": totp_uri(secret, user.username, settings.mfa_issuer),
    }


@app.post("/api/auth/2fa/enable")
def twofa_enable(payload: TwoFaEnableIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    if not user.totp_secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Start 2FA setup first")
    try:
        secret = decrypt_secret(user.totp_secret)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "2FA secret is unavailable")
    step = verify_totp(secret, payload.code, user.totp_last_step)
    if step is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid MFA code")
    user.totp_enabled = True
    user.totp_last_step = step
    user.token_version = int(user.token_version or 0) + 1
    db.commit()
    _audit(db, user, "auth.twofa_enabled", "users", user.id, {})
    db.commit()
    return {"enabled": True}


@app.post("/api/auth/2fa/disable")
def twofa_disable(payload: TwoFaDisableIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_step = None
    user.token_version = int(user.token_version or 0) + 1
    db.commit()
    _audit(db, user, "auth.twofa_disabled", "users", user.id, {})
    db.commit()
    return {"enabled": False}


@app.post("/api/auth/2fa/recovery-codes")
def issue_recovery_codes(payload: RecoveryCodesIn, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    if not user.totp_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enable 2FA before issuing recovery codes")
    db.query(MfaRecoveryCode).filter(MfaRecoveryCode.user_id == user.id).delete()
    codes = generate_recovery_codes(10)
    for code in codes:
        db.add(MfaRecoveryCode(user_id=user.id, code_hash=hash_recovery_code(code)))
    db.commit()
    _audit(db, user, "auth.recovery_codes_issued", "users", user.id, {"count": len(codes)})
    db.commit()
    return {"codes": codes, "message": "Store these recovery codes now; they are shown once and hashed at rest."}


@app.post("/api/auth/password-change")
def password_change(payload: PasswordChangeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid current password")
    if payload.current_password == payload.new_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "New password must differ from the current password")
    user.password_hash = hash_password(payload.new_password)
    user.token_version = int(user.token_version or 0) + 1
    user.failed_login_attempts = 0
    user.locked_until = None
    db.commit()
    _audit(db, user, "auth.password_changed", "users", user.id, {})
    db.commit()
    return {"changed": True}


@app.post("/api/auth/logout")
def logout(user: User = Depends(get_current_user), credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
          db: Session = Depends(get_db)):
    if credentials is not None:
        payload = decode_token(credentials.credentials)
        if payload and payload.get("purpose") == "access" and payload.get("sub") == user.id:
            _revoke_payload(db, payload, "logout")
            session = db.get(UserSession, str(payload.get("jti")))
            if session is not None:
                session.revoked_at = utcnow()
                session.revoked_reason = "logout"
                db.commit()
    return {"revoked": True}


def _account_export_data(db: Session, user: User) -> dict[str, Any]:
    """Return all user-owned records as JSON-safe data, excluding secret hashes."""
    farm_ids = list(db.execute(select(Farm.id).where(Farm.owner_id == user.id)).scalars())
    field_ids = list(db.execute(select(Field.id).where(Field.farm_id.in_(farm_ids))).scalars()) if farm_ids else []
    result: dict[str, Any] = {"user": _public_user(user)}
    for table in Base.metadata.sorted_tables:
        if table.name == "users":
            continue
        cols = {c.name for c in table.columns}
        if "owner_id" in cols:
            stmt = select(table).where(table.c.owner_id == user.id)
        elif "user_id" in cols:
            stmt = select(table).where(table.c.user_id == user.id)
        elif "farm_id" in cols and farm_ids:
            stmt = select(table).where(table.c.farm_id.in_(farm_ids))
        elif "field_id" in cols and field_ids:
            stmt = select(table).where(table.c.field_id.in_(field_ids))
        else:
            continue
        rows: list[dict[str, Any]] = []
        for row in db.execute(stmt).all():
            payload: dict[str, Any] = {}
            for col in table.columns:
                value = row._mapping[col.name]
                if hasattr(value, "isoformat"):
                    value = value.isoformat()
                if col.name in {"password_hash", "totp_secret"}:
                    continue
                payload[col.name] = value
            rows.append(payload)
        result[table.name] = rows
    return result


def _delete_user_data(db: Session, user: User) -> None:
    farm_ids = list(db.execute(select(Farm.id).where(Farm.owner_id == user.id)).scalars())
    field_ids = list(db.execute(select(Field.id).where(Field.farm_id.in_(farm_ids))).scalars()) if farm_ids else []
    for model in reversed(Base.metadata.sorted_tables):
        if model is User.__table__:
            continue
        cols = {c.name for c in model.columns}
        stmt = None
        if "owner_id" in cols:
            stmt = delete(model).where(model.c.owner_id == user.id)
        elif "user_id" in cols:
            stmt = delete(model).where(model.c.user_id == user.id)
        elif "farm_id" in cols and farm_ids:
            stmt = delete(model).where(model.c.farm_id.in_(farm_ids))
        elif "field_id" in cols and field_ids:
            stmt = delete(model).where(model.c.field_id.in_(field_ids))
        if stmt is not None:
            db.execute(stmt)
    db.delete(db.get(User, user.id))


@app.post("/api/auth/logout-all")
def logout_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user.token_version = int(user.token_version or 0) + 1
    now = utcnow()
    db.query(UserSession).filter(UserSession.user_id == user.id, UserSession.revoked_at.is_(None)).update(
        {UserSession.revoked_at: now, UserSession.revoked_reason: "logout_all"},
        synchronize_session=False,
    )
    db.commit()
    _audit(db, user, "auth.logout_all", "users", user.id, {})
    db.commit()
    return {"revoked": True}


@app.get("/api/auth/sessions")
def list_sessions(user: User = Depends(get_current_user),
                  credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                  db: Session = Depends(get_db)):
    current_jti = ""
    if credentials is not None:
        payload = decode_token(credentials.credentials)
        current_jti = str(payload.get("jti") or "") if payload else ""
    rows = db.execute(
        select(UserSession).where(UserSession.user_id == user.id)
        .order_by(UserSession.created_at.desc())
    ).scalars().all()
    return {
        "current_jti": current_jti,
        "sessions": [
            {
                "jti": row.jti,
                "current": row.jti == current_jti,
                "created_at": _iso(row.created_at),
                "last_seen_at": _iso(row.last_seen_at),
                "user_agent": row.user_agent,
                "ip": row.ip,
                "revoked": row.revoked_at is not None,
                "revoked_reason": row.revoked_reason,
            }
            for row in rows
        ],
    }


@app.delete("/api/auth/sessions/{jti}")
def revoke_session(jti: str, user: User = Depends(get_current_user),
                  credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                  db: Session = Depends(get_db)):
    current_jti = ""
    if credentials is not None:
        payload = decode_token(credentials.credentials)
        current_jti = str(payload.get("jti") or "") if payload else ""
    if jti == current_jti:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Revoke another session or use logout-all")
    session = db.get(UserSession, jti)
    if session is None or session.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    now = utcnow()
    session.revoked_at = now
    session.revoked_reason = "user_revoked"
    db.add(RevokedToken(jti=jti, user_id=user.id, expires_at=now + timedelta(days=1),
                       reason="user_revoked", created_at=now))
    db.commit()
    _audit(db, user, "auth.session_revoked", "user_session", jti, {})
    db.commit()
    return {"revoked": True, "jti": jti}


@app.get("/api/audit")
def my_audit(user: User = Depends(get_current_user), db: Session = Depends(get_db),
             limit: int = Query(100, ge=1, le=500)):
    rows = db.execute(
        select(AuditLog).where(AuditLog.user_id == user.id).order_by(AuditLog.created_at.desc()).limit(limit)
    ).scalars().all()
    return [{"id": row.id, "action": row.action, "entity": row.entity, "entity_id": row.entity_id,
             "details": row.details, "created_at": _iso(row.created_at)} for row in rows]


@app.get("/api/audit/export")
def export_audit(user: User = Depends(get_current_user), db: Session = Depends(get_db),
                limit: int = Query(500, ge=1, le=1000), format: str = Query("json", pattern="^(json|csv)$")):
    rows = db.execute(
        select(AuditLog).where(AuditLog.user_id == user.id).order_by(AuditLog.created_at.desc()).limit(limit)
    ).scalars().all()
    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["id", "created_at", "action", "entity", "entity_id", "details"])
        for row in rows:
            writer.writerow([row.id, _iso(row.created_at), row.action, row.entity, row.entity_id,
                             json.dumps(row.details, default=str, sort_keys=True)])
        return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="audit.csv"'})
    return [{"id": row.id, "action": row.action, "entity": row.entity, "entity_id": row.entity_id,
             "details": row.details, "created_at": _iso(row.created_at)} for row in rows]


@app.get("/api/audit/integrity")
def audit_integrity(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _verify_audit_integrity(db, user_id=user.id)


@app.get("/api/alert-rules")
def list_alert_rules(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rules = db.execute(select(AlertRule).where(AlertRule.user_id == user.id)
                       .order_by(AlertRule.created_at.desc())).scalars().all()
    return [{"id": r.id, "name": r.name, "rule_type": r.rule_type, "field_id": r.field_id,
             "params": r.params, "enabled": r.enabled, "created_at": _iso(r.created_at)} for r in rules]


@app.post("/api/alert-rules")
def create_alert_rule(payload: AlertRuleIn, user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    field = None
    if payload.field_id:
        field = _assert_field_access(user, payload.field_id, db)
    rule = AlertRule(id=uuid.uuid4().hex, user_id=user.id, field_id=field.id if field else None,
                    name=payload.name[:160], rule_type=payload.rule_type, params=payload.params,
                    enabled=payload.enabled, created_at=utcnow())
    db.add(rule)
    db.commit()
    _audit(db, user, "alert_rule.create", "alert_rules", rule.id, {"field_id": rule.field_id})
    db.commit()
    return {"id": rule.id, "name": rule.name, "field_id": rule.field_id, "params": rule.params,
            "enabled": rule.enabled}


@app.post("/api/alert-rules/{rule_id}/evaluate")
def evaluate_alert_rule(rule_id: str, field_id: str | None = None, user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    rule = db.get(AlertRule, rule_id)
    if rule is None or rule.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alert rule not found")
    if field_id is not None:
        fields = [_assert_field_access(user, field_id, db)]
    else:
        fields = db.query(Field).join(Farm, Field.farm_id == Farm.id) \
            .filter(Farm.owner_id == user.id).all()
    results: list[dict[str, Any]] = []
    for field in fields:
        try:
            result = _evaluate_alert_rule(rule, field, db)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
        if result is None:
            results.append({"field_id": field.id, "created": False, "reason": "no_trigger_or_data"})
        else:
            results.append({"field_id": field.id, **result})
    return {"rule_id": rule.id, "evaluated": len(fields), "results": results}


@app.get("/api/alerts")
def list_alerts(user: User = Depends(get_current_user), db: Session = Depends(get_db),
                limit: int = Query(100, ge=1, le=500)):
    rows = db.execute(select(AlertEvent).where(AlertEvent.user_id == user.id)
                     .order_by(AlertEvent.created_at.desc()).limit(limit)).scalars().all()
    return [{"id": r.id, "rule_id": r.rule_id, "field_id": r.field_id, "severity": r.severity,
             "title": r.title, "body": r.body, "created_at": _iso(r.created_at)} for r in rows]


@app.post("/api/recommendations/feedback")
def record_feedback(payload: RecommendationFeedbackIn, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    action = payload.action.lower()
    if action not in {"accepted", "rejected", "snoozed"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_feedback_action",
                                    "message": "action must be accepted, rejected or snoozed"})
    run = db.get(RecommendationRun, payload.run_id) if payload.run_id else None
    field_id = payload.field_id or (run.field_id if run else None)
    if field_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "run_id or field_id is required")
    field = _assert_field_access(user, field_id, db)
    if run is not None and run.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "run_id does not belong to field_id")
    feedback = RecommendationFeedback(
        id=uuid.uuid4().hex, user_id=user.id, field_id=field.id, rule_id=payload.rule_id or "",
        run_id=run.id if run else None, action=action, note=payload.note[:1000], created_at=utcnow(),
    )
    db.add(feedback)
    db.commit()
    _audit(db, user, "recommendation.feedback", "recommendation_feedback", feedback.id,
           {"action": action, "run_id": feedback.run_id})
    db.commit()
    return {"id": feedback.id, "action": feedback.action, "field_id": field.id,
            "run_id": feedback.run_id, "created_at": _iso(feedback.created_at)}


@app.get("/api/recommendations/feedback")
def list_feedback(user: User = Depends(get_current_user), db: Session = Depends(get_db),
                  field_id: str | None = None, limit: int = Query(100, ge=1, le=500)):
    stmt = select(RecommendationFeedback).where(RecommendationFeedback.user_id == user.id)
    if field_id is not None:
        _assert_field_access(user, field_id, db)
        stmt = stmt.where(RecommendationFeedback.field_id == field_id)
    rows = db.execute(stmt.order_by(RecommendationFeedback.created_at.desc()).limit(limit)).scalars().all()
    return [{"id": r.id, "field_id": r.field_id, "run_id": r.run_id, "rule_id": r.rule_id,
             "action": r.action, "note": r.note, "created_at": _iso(r.created_at)} for r in rows]


@app.get("/api/notifications")
def list_notifications(user: User = Depends(get_current_user), db: Session = Depends(get_db),
                      limit: int = Query(100, ge=1, le=500)):
    rows = db.execute(select(Notification).where(Notification.user_id == user.id)
                     .order_by(Notification.created_at.desc()).limit(limit)).scalars().all()
    return [{"id": r.id, "title": r.title, "body": r.body, "severity": r.severity,
             "read": r.read_at is not None, "entity_type": r.entity_type, "entity_id": r.entity_id,
             "created_at": _iso(r.created_at)} for r in rows]


@app.post("/api/notifications/{notification_id}/read")
def read_notification(notification_id: str, user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found")
    notification.read_at = utcnow()
    db.commit()
    return {"read": True}


@app.post("/api/notifications/read-all")
def read_all_notifications(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    result = db.execute(select(Notification).where(Notification.user_id == user.id,
                                                  Notification.read_at.is_(None))).scalars().all()
    now = utcnow()
    for row in result:
        row.read_at = now
    db.commit()
    return {"read": len(result)}


@app.post("/api/fields/{field_id}/reports/{report_id}/revisions")
def add_report_revision(field_id: str, report_id: str, payload: ReportRevisionIn,
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    report = db.get(FieldReport, report_id)
    if report is None or report.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    latest = db.execute(select(ReportRevision).where(ReportRevision.report_id == report.id)
                       .order_by(ReportRevision.version.desc()).limit(1)).scalars().first()
    revision = ReportRevision(
        id=uuid.uuid4().hex, report_id=report.id,
        version=(int(latest.version) + 1) if latest else 1,
        parent_id=latest.id if latest else None, payload=payload.payload, created_at=utcnow(),
    )
    db.add(revision)
    db.commit()
    _audit(db, user, "report.revision_added", "field_reports", report.id,
           {"version": revision.version, "parent_id": revision.parent_id})
    db.commit()
    return {"id": revision.id, "report_id": report.id, "version": revision.version,
            "parent_id": revision.parent_id, "created_at": _iso(revision.created_at)}


@app.get("/api/fields/{field_id}/reports/{report_id}/revisions")
def list_report_revisions(field_id: str, report_id: str, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    report = db.get(FieldReport, report_id)
    if report is None or report.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    rows = db.execute(select(ReportRevision).where(ReportRevision.report_id == report.id)
                     .order_by(ReportRevision.version.asc())).scalars().all()
    return [{"id": r.id, "report_id": r.report_id, "version": r.version, "parent_id": r.parent_id,
             "created_at": _iso(r.created_at), "payload": r.payload} for r in rows]


@app.get("/api/fields/{field_id}/reports/{report_id}/revisions/diff")
def diff_report_revisions(field_id: str, report_id: str, from_version: int, to_version: int,
                         user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    report = db.get(FieldReport, report_id)
    if report is None or report.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    left = db.execute(select(ReportRevision).where(ReportRevision.report_id == report.id,
                                                   ReportRevision.version == from_version)).scalars().first()
    right = db.execute(select(ReportRevision).where(ReportRevision.report_id == report.id,
                                                   ReportRevision.version == to_version)).scalars().first()
    if left is None or right is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report revision not found")
    return {"from_version": from_version, "to_version": to_version,
            "diff": _diff_payload(left.payload, right.payload)}


@app.post("/api/fields/compare")
def compare_fields(payload: FieldCompareIn, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    if len(payload.field_ids) < 2 or len(payload.field_ids) > 20:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Provide between 2 and 20 field ids")
    fields = []
    for field_id in payload.field_ids:
        fields.append(_assert_field_access(user, field_id, db))
    return {"fields": [_field_metrics(field, db) for field in fields]}


@app.post("/api/cycles/compare")
def compare_cycles(payload: CycleCompareIn, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    if len(payload.cycle_ids) < 2 or len(payload.cycle_ids) > 20:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Provide between 2 and 20 cycle ids")
    cycles = []
    for cycle_id in payload.cycle_ids:
        cycle = db.get(CropCycle, cycle_id)
        if cycle is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Crop cycle not found")
        _assert_field_access(user, cycle.field_id, db)
        cycles.append(cycle)
    return {"cycles": [_cycle_metrics(cycle, db) for cycle in cycles]}


@app.get("/api/fields/{field_id}/quality")
def field_quality(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    return _field_quality(field, db)


def _run_background_job(job_id: str) -> None:
    with SessionLocal() as db:
        job = db.get(BackgroundJob, job_id)
        if job is None or job.status != "QUEUED":
            return
        job.status = "RUNNING"
        job.started_at = utcnow()
        db.commit()
        try:
            if job.type == "field_report" and job.payload.get("field_id"):
                field = db.get(Field, job.payload["field_id"])
                if field is None:
                    raise ValueError("field not found")
                result = _field_metrics(field, db)
            elif job.type == "field_analytics" and job.payload.get("field_id"):
                field = db.get(Field, job.payload["field_id"])
                if field is None:
                    raise ValueError("field not found")
                result = _field_quality(field, db)
            elif job.type == "satellite_search" and job.payload.get("field_id"):
                field = db.get(Field, job.payload["field_id"])
                if field is None:
                    raise ValueError("field not found")
                bounds = geo.geometry_bounds(field.geometry)
                bbox = [bounds["min_lon"], bounds["min_lat"], bounds["max_lon"], bounds["max_lat"]]
                try:
                    scenes = stac.search_scenes(bbox, None, None, None, limit=24)
                except stac.SatelliteUnavailable as exc:
                    raise ValueError(f"satellite provider unavailable: {exc}") from exc
                existing = {
                    s.scene_id for s in db.query(SatelliteScene)
                    .filter(SatelliteScene.field_id == field.id,
                            SatelliteScene.provider == "earth-search").all()
                }
                stored = 0
                scene_ids: list[str] = []
                for meta in scenes[:10]:
                    scene_id = str(meta.get("scene_id") or "")
                    if scene_id and scene_id not in existing:
                        _store_stac_scene(db, field, meta)
                        stored += 1
                    if scene_id:
                        scene_ids.append(scene_id)
                result = {
                    "count": len(scenes),
                    "stored": stored,
                    "scene_ids": scene_ids,
                    "limitations": [
                        "Job stores catalog metadata; indices are computed when a scene is loaded.",
                        "Scene availability and cloud cover are provider-side values at search time.",
                    ],
                }
            else:
                result = {"echo": job.payload}
            job.status = "COMPLETED"
            job.result = result
            job.error = None
        except Exception as exc:
            job.status = "FAILED"
            job.error = str(exc)[:1000]
            job.result = None
        finally:
            job.finished_at = utcnow()
            db.commit()


@app.post("/api/jobs")
def create_background_job(payload: BackgroundJobIn, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    if payload.type not in {"field_report", "field_analytics", "satellite_search", "echo"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_job_type",
                                    "message": "type must be field_report, field_analytics, satellite_search or echo"})
    job = BackgroundJob(id=uuid.uuid4().hex, user_id=user.id, type=payload.type,
                       payload=payload.payload, status="QUEUED", created_at=utcnow())
    db.add(job)
    db.commit()
    threading.Thread(target=_run_background_job, args=(job.id,), daemon=True).start()
    return {"id": job.id, "type": job.type, "status": job.status}


@app.get("/api/jobs")
def list_jobs(user: User = Depends(get_current_user), db: Session = Depends(get_db),
             limit: int = Query(50, ge=1, le=200)):
    rows = db.execute(select(BackgroundJob).where(BackgroundJob.user_id == user.id)
                     .order_by(BackgroundJob.created_at.desc()).limit(limit)).scalars().all()
    return [{"id": j.id, "type": j.type, "status": j.status, "payload": j.payload,
             "result": j.result, "error": j.error, "created_at": _iso(j.created_at),
             "finished_at": _iso(j.finished_at)} for j in rows]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    job = db.get(BackgroundJob, job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return {"id": job.id, "type": job.type, "status": job.status, "payload": job.payload,
            "result": job.result, "error": job.error, "created_at": _iso(job.created_at),
            "finished_at": _iso(job.finished_at)}


@app.post("/api/account/export")
def account_export(payload: AccountActionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    return {"exported_at": utcnow_naive().isoformat(), "data": _account_export_data(db, user)}


@app.post("/api/account/delete")
def account_delete(payload: AccountActionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    if payload.confirm != user.username:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"confirm must equal username ({user.username})")
    _delete_user_data(db, user)
    db.commit()
    return {"deleted": True, "username": user.username}


@app.post("/api/auth/email-verify/request")
def email_verify_request(payload: PasswordResetRequestIn, db: Session = Depends(get_db)):
    """Always returns a generic response; the dev link is included for local setup."""
    user = db.query(User).filter(User.email == str(payload.email).lower()).first()
    url = None
    if user and not user.email_verified_at:
        url = _deliver_verification(db, user)
    if settings.dev_show_reset_tokens and url:
        return {"message": "Verification email generated.", "verification_url": url}
    return {"message": "If the account exists and is unverified, a verification email was sent."}


@app.post("/api/auth/email-verify/confirm")
def email_verify_confirm(payload: EmailVerifyIn, db: Session = Depends(get_db)):
    token = _auth_token_by_hash(db, payload.token, "email_verify")
    if token is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired verification token")
    user = db.get(User, token.user_id)
    if user is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired verification token")
    user.email_verified_at = utcnow()
    _consume_auth_token(db, token)
    _audit(db, user, "auth.email_verified", "users", user.id, {})
    db.commit()
    return {"verified": True}


@app.post("/api/auth/password-reset/request")
def password_reset_request(payload: PasswordResetRequestIn, db: Session = Depends(get_db)):
    """Enumeration-safe: the same response is returned whether or not the email exists."""
    user = db.query(User).filter(User.email == str(payload.email).lower()).first()
    url = _deliver_reset(db, user) if user else None
    if settings.dev_show_reset_tokens and url:
        return {"message": "Password reset requested.", "reset_url": url}
    return {"message": "If an account exists for that email, a reset link was sent."}


@app.get("/api/auth/me")
def me(user: User = Depends(get_current_user)):
    return _public_user(user)


@app.post("/api/auth/password-reset/confirm")
def password_reset_confirm(payload: PasswordResetConfirmIn, db: Session = Depends(get_db)):
    token = _auth_token_by_hash(db, payload.token, "password_reset")
    if token is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired reset token")
    user = db.get(User, token.user_id)
    if user is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired reset token")
    user.password_hash = hash_password(payload.new_password)
    user.token_version = int(user.token_version or 0) + 1
    user.failed_login_attempts = 0
    user.locked_until = None
    _consume_auth_token(db, token)
    _audit(db, user, "auth.password_reset", "users", user.id, {})
    db.commit()
    return {"reset": True}


# ---------------------------------------------------------------------------
# Bootstrap / health
# ---------------------------------------------------------------------------
@app.get("/api/bootstrap")
def bootstrap(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    crops = (
        db.query(CropType)
        .filter(or_(CropType.owner_id.is_(None), CropType.owner_id == user.id), CropType.is_active.is_(True))
        .order_by(CropType.name_en)
        .all()
    )
    return {
        "crop_types": [
            {"id": c.id, "key": c.key, "name_en": c.name_en, "name_bs": c.name_bs,
             "name_hr": c.name_hr, "name_sr": c.name_sr, "family": c.family,
             "default_growing_days": c.default_growing_days, "t_base_c": c.t_base_c,
             "frost_threshold_c": c.frost_threshold_c, "heat_threshold_c": c.heat_threshold_c,
             "custom": c.owner_id is not None}
            for c in crops
        ],
        "languages": [
            {"code": "bs", "name": "Bosnian"}, {"code": "hr", "name": "Croatian"},
            {"code": "sr", "name": "Serbian"}, {"code": "en", "name": "English"},
        ],
        "units": {
            "area": ["ha", "acre", "acres", "m2"],
            "mass": ["kg", "t", "lb", "g"],
            "volume": ["m3", "l"],
        },
        "weather": {"provider": "open-meteo", "auto_download": False,
                    "note": "Forecast/history requested per field; cached locally."},
        "satellite": {
            "auto_download": False,
            "rasterio_available": satellite.rasterio is not None,
            "note": "No imagery is downloaded automatically. Upload or configure a provider.",
        },
        "offline": {"sync": "client-generated IDs, pull since cursor, conflict detection"},
    }


# ---------------------------------------------------------------------------
# Observability: Prometheus-style counters and a DB/disk readiness probe.
# ---------------------------------------------------------------------------
@app.get("/api/metrics")
def metrics():
    from .provider_status import snapshot

    lines = [
        "# HELP agrova_requests_total Total HTTP requests",
        "# TYPE agrova_requests_total counter",
        f"agrova_requests_total {METRICS['requests_total']}",
        "# HELP agrova_errors_total Total unhandled/500 responses",
        "# TYPE agrova_errors_total counter",
        f"agrova_errors_total {METRICS['errors_total']}",
        "# HELP agrova_rate_limited_total Total 429 responses",
        "# TYPE agrova_rate_limited_total counter",
        f"agrova_rate_limited_total {METRICS['rate_limited_total']}",
        "# HELP agrova_backup_cycles_total Completed backup cycles",
        "# TYPE agrova_backup_cycles_total counter",
        f"agrova_backup_cycles_total {METRICS['backup_cycles_total']}",
        "# HELP agrova_backup_failures_total Failed backup cycles",
        "# TYPE agrova_backup_failures_total counter",
        f"agrova_backup_failures_total {METRICS['backup_failures_total']}",
    ]
    for provider, status in sorted(snapshot().items()):
        safe = provider.replace('"', "'")
        lines.append(f"# HELP agrova_provider_calls_total Provider calls for {provider}")
        lines.append("# TYPE agrova_provider_calls_total counter")
        lines.append(f'agrova_provider_calls_total{{provider="{safe}"}} {int(status.get("calls_total", 0))}')
        lines.append(f'# HELP agrova_provider_retries_total Provider retries for {provider}')
        lines.append("# TYPE agrova_provider_retries_total counter")
        lines.append(f'agrova_provider_retries_total{{provider="{safe}"}} {int(status.get("retries_total", 0))}')
        lines.append(f'# HELP agrova_provider_failures_total Provider failures for {provider}')
        lines.append("# TYPE agrova_provider_failures_total counter")
        lines.append(f'agrova_provider_failures_total{{provider="{safe}"}} {int(status.get("failures_total", 0))}')
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.get("/api/provider-status")
def provider_status():
    from .provider_status import snapshot

    return snapshot()


@app.get("/api/ready")
def ready(db: Session = Depends(get_db)):
    """Readiness: database reachable and disk has free space; backup age is reported."""
    try:
        db.execute(text("SELECT 1"))
        database = "ok"
        free_gb = shutil.disk_usage(DATA_DIR).free / (1024 ** 3)
        if free_gb < 1.0:
            database = "degraded_low_disk"
        manifests = sorted(Path(settings.backup_dir).glob("agrova-*.manifest.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        backup_age_hours = None
        if manifests:
            backup_age_hours = round((utcnow_naive() - datetime.fromtimestamp(manifests[0].stat().st_mtime)).total_seconds() / 3600, 1)
        return {
            "status": "ok" if database == "ok" else "degraded",
            "database": database,
            "free_disk_gb": round(free_gb, 2),
            "latest_backup_age_hours": backup_age_hours,
            "backup_manifests": len(manifests),
        }
    except Exception as exc:
        return JSONResponse({"status": "unavailable", "database": "error", "detail": str(exc)}, status_code=503)


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "version": "2.0.0",
        "schema_version": SCHEMA_VERSION,
        "database": "ok" if db_ok else "error",
        "satellite": {
            "provider": "Earth Search / AWS Open Data (Sentinel-2 L2A)",
            "auto_download": False,
            "rasterio_available": satellite.rasterio is not None,
            "note": "Scenes are searched by field boundary and processed on demand with SCL masking; uploads remain available.",
        },
        "weather": {
            "provider": "Open-Meteo",
            "et0": "FAO-56 computed locally",
            "history_days": 92,
        },
        "time": _iso(utcnow()),
    }


# ---------------------------------------------------------------------------
# Farms
# ---------------------------------------------------------------------------
@app.get("/api/farms")
def list_farms(user: User = Depends(get_current_user), db: Session = Depends(get_db),
              limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    farms = db.query(Farm).filter(Farm.owner_id == user.id).order_by(Farm.created_at).all()
    if limit is not None:
        farms = farms[offset:offset + limit]
    result = []
    for farm in farms:
        field_count = db.query(Field).filter(Field.farm_id == farm.id).count()
        result.append({**_plain(farm), "field_count": field_count})
    return result


@app.post("/api/farms")
def create_farm(payload: FarmIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    farm = Farm(id=uuid.uuid4().hex, owner_id=user.id, name=payload.name, region=payload.region,
                country=payload.country, created_at=utcnow())
    db.add(farm)
    db.commit()
    _audit(db, user, "farm.create", "farms", farm.id, {"name": farm.name})
    db.commit()
    return {"id": farm.id, "name": farm.name, "region": farm.region, "country": farm.country,
            "created_at": _iso(farm.created_at), "field_count": 0}


@app.get("/api/farms/{farm_id}")
def get_farm(farm_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    farm = get_farm_or_404(user, farm_id, db)
    fields = db.query(Field).filter(Field.farm_id == farm.id).order_by(Field.created_at).all()
    return {
        "farm": {"id": farm.id, "name": farm.name, "region": farm.region, "country": farm.country,
                 "created_at": _iso(farm.created_at)},
        "fields": [_field_out(f) for f in fields],
    }


@app.patch("/api/farms/{farm_id}")
def update_farm(farm_id: str, payload: dict[str, Any], user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    farm = get_farm_or_404(user, farm_id, db)
    for key in ("name", "region", "country"):
        if key in payload and payload[key] is not None:
            setattr(farm, key, str(payload[key])[:160])
    farm.updated_at = utcnow()
    db.commit()
    _audit(db, user, "farm.update", "farms", farm.id, {k: payload.get(k) for k in ("name", "region", "country") if k in payload})
    db.commit()
    return {"id": farm.id, "name": farm.name, "region": farm.region, "country": farm.country}


@app.delete("/api/farms/{farm_id}")
def delete_farm(farm_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    farm = get_farm_or_404(user, farm_id, db)
    fields = db.query(Field).filter(Field.farm_id == farm.id).all()
    for field in fields:
        for model, fk in (
            (Activity, "field_id"), (SoilObservation, "field_id"), (IrrigationRecord, "field_id"),
            (CostRecord, "field_id"), (RevenueRecord, "field_id"), (SatelliteScene, "field_id"),
        ):
            db.query(model).filter(getattr(model, fk) == field.id).delete(synchronize_session=False)
        db.delete(field)
    db.delete(farm)
    db.commit()
    _audit(db, user, "farm.delete", "farms", farm.id, {"fields_deleted": len(fields)})
    db.commit()
    return {"deleted": farm_id}


# ---------------------------------------------------------------------------
# Fields
# ---------------------------------------------------------------------------
@app.get("/api/farms/{farm_id}/fields")
def list_farm_fields(farm_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
                    limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    get_farm_or_404(user, farm_id, db)
    fields = db.query(Field).filter(Field.farm_id == farm_id).order_by(Field.created_at).all()
    if limit is not None:
        fields = fields[offset:offset + limit]
    result = []
    for field in fields:
        item = _field_out(field)
        cycle = field.active_cycle
        if cycle:
            crop = db.get(CropType, cycle.crop_type_id)
            item["active_cycle"] = _cycle_payload(cycle, db, field)
            item["crop_name"] = crop.name_en if crop else None
        else:
            item["active_cycle"] = None
            item["crop_name"] = None
        item["counts"] = {
            "soil_observations": db.query(SoilObservation).filter(SoilObservation.field_id == field.id).count(),
            "activities": db.query(Activity).filter(Activity.field_id == field.id).count(),
            "satellite_scenes": db.query(SatelliteScene).filter(SatelliteScene.field_id == field.id).count(),
        }
        result.append(item)
    return result


@app.post("/api/farms/{farm_id}/fields")
def create_field(farm_id: str, payload: dict[str, Any], user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    farm = get_farm_or_404(user, farm_id, db)
    try:
        geom = geo.validate_geometry(payload["geometry"])
        info = geo.describe_geometry(geom)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid geometry: {exc}")
    if info["area_m2"] < 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Field area must be at least 1 m².")
    field = Field(
        id=uuid.uuid4().hex, farm_id=farm.id, name=str(payload.get("name", "Field"))[:160],
        description=str(payload.get("description", ""))[:1000], geometry=geom,
        area_m2=info["area_m2"], centroid_lat=info["centroid_lat"], centroid_lon=info["centroid_lon"],
        created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(field)
    db.commit()
    _audit(db, user, "field.create", "fields", field.id, {"area_m2": info["area_m2"]})
    db.commit()
    return _field_out(field)


@app.get("/api/fields/{field_id}")
def get_field(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    return _field_detail(field, db)


@app.patch("/api/fields/{field_id}")
def update_field(field_id: str, payload: dict[str, Any], user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if "name" in payload and payload["name"] is not None:
        field.name = str(payload["name"])[:160]
    if "description" in payload and payload["description"] is not None:
        field.description = str(payload["description"])[:1000]
    if "geometry" in payload and payload["geometry"] is not None:
        try:
            geom = geo.validate_geometry(payload["geometry"])
            info = geo.describe_geometry(geom)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid geometry: {exc}")
        field.geometry = geom
        field.area_m2 = info["area_m2"]
        field.centroid_lat = info["centroid_lat"]
        field.centroid_lon = info["centroid_lon"]
    field.updated_at = utcnow()
    db.commit()
    _audit(db, user, "field.update", "fields", field.id, {"geometry_changed": "geometry" in payload})
    db.commit()
    return _field_out(field)


@app.post("/api/fields/{field_id}/geometry")
def update_geometry(field_id: str, payload: dict[str, Any], user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    return update_field(field_id, {"geometry": payload.get("geometry")}, user, db)


@app.delete("/api/fields/{field_id}")
def delete_field(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    for model, fk in (
        (Activity, "field_id"), (SoilObservation, "field_id"), (IrrigationRecord, "field_id"),
        (CostRecord, "field_id"), (RevenueRecord, "field_id"), (SatelliteScene, "field_id"),
    ):
        db.query(model).filter(getattr(model, fk) == field.id).delete(synchronize_session=False)
    db.delete(field)
    db.commit()
    _audit(db, user, "field.delete", "fields", field_id, {})
    db.commit()
    return {"deleted": field_id}


# ---------------------------------------------------------------------------
# Crop cycles and harvests
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/cycles")
def list_cycles(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
               limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    field = get_field_or_404(user, field_id, db)
    cycles = db.query(CropCycle).filter(CropCycle.field_id == field.id).order_by(CropCycle.planting_date.desc()).all()
    if limit is not None:
        cycles = cycles[offset:offset + limit]
    return [_cycle_payload(c, db, field) for c in cycles]


@app.post("/api/fields/{field_id}/cycles")
def create_cycle(field_id: str, payload: CycleIn, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id and payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    crop = get_crop_or_404(db, payload.crop_type_id, user)
    active = field.active_cycle
    if active is not None and active.status == "ACTIVE":
        raise HTTPException(status.HTTP_409_CONFLICT, "Field already has an active crop cycle; close it first")
    cycle = CropCycle(
        id=uuid.uuid4().hex, field_id=field.id, crop_type_id=crop.id, variety=payload.variety,
        planting_date=_naive_utc(datetime.combine(payload.planting_date, datetime.min.time(), tzinfo=timezone.utc)),
        expected_growing_days=payload.expected_growing_days, status="ACTIVE",
        notes=payload.notes, created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(cycle)
    db.commit()
    _audit(db, user, "cycle.create", "crop_cycles", cycle.id, {"field_id": field.id, "crop_type_id": crop.id})
    db.commit()
    return _cycle_payload(cycle, db, field)


@app.patch("/api/cycles/{cycle_id}")
def update_cycle(cycle_id: str, payload: CycleUpdate, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    cycle = get_cycle_or_404(user, cycle_id, db)
    data = payload.model_dump(exclude_unset=True)
    for key in ("variety", "expected_growing_days", "notes", "status"):
        if key in data and data[key] is not None:
            setattr(cycle, key, data[key])
    cycle.updated_at = utcnow()
    db.commit()
    _audit(db, user, "cycle.update", "crop_cycles", cycle.id, data)
    db.commit()
    field = db.get(Field, cycle.field_id)
    return _cycle_payload(cycle, db, field)


@app.delete("/api/cycles/{cycle_id}")
def delete_cycle(cycle_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cycle = get_cycle_or_404(user, cycle_id, db)
    field = db.get(Field, cycle.field_id)
    db.delete(cycle)
    db.commit()
    _audit(db, user, "cycle.delete", "crop_cycles", cycle_id, {})
    db.commit()
    return {"deleted": cycle_id}


@app.post("/api/cycles/{cycle_id}/harvest")
def record_harvest(cycle_id: str, payload: HarvestIn, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    cycle = get_cycle_or_404(user, cycle_id, db)
    if payload.cycle_id != cycle.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cycle_id does not match path")
    if cycle.harvest_date is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Cycle already has a harvest record")
    field = db.get(Field, cycle.field_id)
    cycle.harvest_date = datetime.combine(payload.harvest_date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None)
    cycle.harvest_quantity = payload.quantity
    cycle.harvest_unit = payload.unit
    cycle.status = "HARVESTED"
    cycle.updated_at = utcnow()
    db.add(Activity(
        id=uuid.uuid4().hex, field_id=cycle.field_id, type="harvest",
        date=payload.harvest_date, notes="Harvest recorded from crop cycle",
        quantity=payload.quantity, unit=payload.unit, created_at=utcnow(), updated_at=utcnow(),
    ))
    db.commit()
    _audit(db, user, "harvest.record", "crop_cycles", cycle.id,
           {"quantity": payload.quantity, "unit": payload.unit, "date": payload.harvest_date.isoformat()})
    db.commit()
    return _cycle_payload(cycle, db, field)


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/activities")
def list_activities(field_id: str, limit: int = Query(default=50, ge=1, le=500),
                    offset: int = Query(default=0, ge=0),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    rows = (
        db.query(Activity).filter(Activity.field_id == field.id)
        .order_by(Activity.date.desc(), Activity.created_at.desc())
        .offset(offset).limit(limit).all()
    )
    return [{"id": a.id, "type": a.type, "date": _iso(a.date), "notes": a.notes,
             "quantity": a.quantity, "unit": a.unit, "created_at": _iso(a.created_at)} for a in rows]


@app.post("/api/fields/{field_id}/activities")
def create_activity(field_id: str, payload: ActivityIn, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    activity = Activity(
        id=uuid.uuid4().hex, field_id=field.id, type=payload.type,
        date=datetime.combine(payload.date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None),
        notes=payload.notes, quantity=payload.quantity, unit=payload.unit,
        created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(activity)
    db.commit()
    _audit(db, user, "activity.create", "activities", activity.id, {"type": payload.type})
    db.commit()
    return {"id": activity.id, "type": activity.type, "date": _iso(activity.date)}


@app.patch("/api/activities/{activity_id}")
def update_activity(activity_id: str, payload: dict[str, Any], user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    activity = db.get(Activity, activity_id)
    if activity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Activity not found")
    field = db.get(Field, activity.field_id)
    if field is None or db.get(Farm, field.farm_id) is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Activity not found")
    for key in ("type", "date", "notes", "quantity", "unit"):
        if key in payload and payload[key] is not None:
            setattr(activity, key, payload[key])
    if isinstance(activity.date, str):
        activity.date = _parse_dt(activity.date)
    activity.updated_at = utcnow()
    db.commit()
    _audit(db, user, "activity.update", "activities", activity_id, {})
    db.commit()
    return {"id": activity.id, "updated": True}


@app.delete("/api/activities/{activity_id}")
def delete_activity(activity_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    activity = db.get(Activity, activity_id)
    if activity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Activity not found")
    field = db.get(Field, activity.field_id)
    if field is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Activity not found")
    db.delete(activity)
    db.commit()
    _audit(db, user, "activity.delete", "activities", activity_id, {})
    db.commit()
    return {"deleted": activity_id}


# ---------------------------------------------------------------------------
# Soil observations
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/soil")
def list_soil(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
             limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    field = get_field_or_404(user, field_id, db)
    rows = (
        db.query(SoilObservation).filter(SoilObservation.field_id == field.id)
        .order_by(SoilObservation.sample_date.desc()).all()
    )
    if limit is not None:
        rows = rows[offset:offset + limit]
    return [_soil_out(o) for o in rows]


def _soil_out(o: SoilObservation) -> dict[str, Any]:
    return {
        "id": o.id, "field_id": o.field_id, "sample_date": _iso(o.sample_date),
        "sampling_location": o.sampling_location, "soil_type": o.soil_type, "texture": o.texture,
        "ph": o.ph, "moisture_pct": o.moisture_pct, "moisture_source": o.moisture_source,
        "temperature_c": o.temperature_c, "organic_matter_pct": o.organic_matter_pct,
        "nitrogen_pct": o.nitrogen_pct, "phosphorus_ppm": o.phosphorus_ppm,
        "potassium_ppm": o.potassium_ppm, "measurement_method": o.measurement_method,
        "provenance": o.provenance, "created_at": _iso(o.created_at),
    }


@app.post("/api/fields/{field_id}/soil")
def create_soil(field_id: str, payload: SoilIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    if payload.ph is not None and not 0 <= payload.ph <= 14:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_soil_value", "field": "ph", "message": "pH must be between 0 and 14."})
    if payload.moisture_pct is not None and not 0 <= payload.moisture_pct <= 100:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_soil_value", "field": "moisture_pct",
                                    "message": "Moisture must be between 0 and 100%."})
    observation = SoilObservation(
        id=uuid.uuid4().hex, field_id=field.id, sample_date=_naive_utc(
            datetime.combine(payload.sample_date, datetime.min.time(), tzinfo=timezone.utc)
        ),
        sampling_location=payload.sampling_location, soil_type=payload.soil_type, texture=payload.texture,
        ph=payload.ph, moisture_pct=payload.moisture_pct, moisture_source=payload.moisture_source,
        temperature_c=payload.temperature_c, organic_matter_pct=payload.organic_matter_pct,
        nitrogen_pct=payload.nitrogen_pct, phosphorus_ppm=payload.phosphorus_ppm,
        potassium_ppm=payload.potassium_ppm, measurement_method=payload.measurement_method,
        provenance=payload.provenance, created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(observation)
    db.commit()
    _audit(db, user, "soil.record", "soil_observations", observation.id, {"provenance": payload.provenance})
    db.commit()
    return _soil_out(observation)


@app.delete("/api/soil/{observation_id}")
def delete_soil(observation_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    observation = db.get(SoilObservation, observation_id)
    if observation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Soil observation not found")
    field = db.get(Field, observation.field_id)
    if field is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Soil observation not found")
    db.delete(observation)
    db.commit()
    _audit(db, user, "soil.delete", "soil_observations", observation_id, {})
    db.commit()
    return {"deleted": observation_id}


# ---------------------------------------------------------------------------
# Irrigation
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/irrigation")
def list_irrigation(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
                  limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    field = get_field_or_404(user, field_id, db)
    rows = (
        db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id)
        .order_by(IrrigationRecord.date.desc()).all()
    )
    if limit is not None:
        rows = rows[offset:offset + limit]
    return [{
        "id": r.id, "field_id": r.field_id, "date": _iso(r.date), "method": r.method,
        "volume_m3": r.volume_m3, "duration_min": r.duration_min, "source": r.source,
        "notes": r.notes, "created_at": _iso(r.created_at),
    } for r in rows]


@app.post("/api/fields/{field_id}/irrigation")
def create_irrigation(field_id: str, payload: IrrigationIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    if payload.volume_m3 is not None and payload.volume_m3 < 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_irrigation_value", "field": "volume_m3",
                                    "message": "Volume must be non-negative."})
    if payload.duration_min is not None and payload.duration_min < 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_irrigation_value", "field": "duration_min",
                                    "message": "Duration must be non-negative."})
    record = IrrigationRecord(
        id=uuid.uuid4().hex, field_id=field.id,
        date=datetime.combine(payload.date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None),
        method=payload.method, volume_m3=payload.volume_m3, duration_min=payload.duration_min,
        source=payload.source, notes=payload.notes, created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(record)
    db.commit()
    _audit(db, user, "irrigation.record", "irrigation_records", record.id, {"source": payload.source})
    db.commit()
    return {"id": record.id, "date": _iso(record.date)}


@app.delete("/api/irrigation/{record_id}")
def delete_irrigation(record_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    record = db.get(IrrigationRecord, record_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Irrigation record not found")
    field = db.get(Field, record.field_id)
    if field is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Irrigation record not found")
    db.delete(record)
    db.commit()
    _audit(db, user, "irrigation.delete", "irrigation_records", record_id, {})
    db.commit()
    return {"deleted": record_id}


# ---------------------------------------------------------------------------
# Weather
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/weather")
def field_weather(
    field_id: str,
    days: int = Query(default=7, ge=1, le=30),
    past_days: int = Query(default=0, ge=0, le=92),
    start: str | None = None,
    end: str | None = None,
    include_analysis: bool = True,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    try:
        payload = weather.get_field_weather(db, field, days=days, past_days=past_days)
    except weather.WeatherUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "weather_unavailable", "message": str(exc)},
        )
    active = field.active_cycle
    crop = db.get(CropType, active.crop_type_id) if active else None
    start_date = _parse_date(start) if start else None
    end_date = _parse_date(end) if end else None
    analysis = weather.analyse_period(payload["daily"], crop, start_date, end_date) if include_analysis else None
    return {
        "field_id": field.id,
        "provider": payload.get("provider"),
        "retrieved_at": payload.get("retrieved_at"),
        "cached": bool(payload.get("cached")),
        "stale": bool(payload.get("stale")),
        "timezone": payload.get("timezone"),
        "latitude": payload.get("latitude"),
        "longitude": payload.get("longitude"),
        "current": payload.get("current"),
        "daily": payload.get("daily"),
        "analysis": analysis,
        "provider_note": payload.get("note"),
        "limitations": (analysis or {}).get("limitations", []),
    }


# ---------------------------------------------------------------------------
# Water balance
# ---------------------------------------------------------------------------
@app.get("/api/fields/{field_id}/weather/history")
def field_weather_history(
    field_id: str,
    days: int = Query(default=90, ge=1, le=92),
    force: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    active = field.active_cycle
    crop = db.get(CropType, active.crop_type_id) if active else None
    try:
        return weather.get_field_weather_history(db, field, days=days, crop=crop, force=force)
    except weather.WeatherUnavailable as exc:
        raise HTTPException(status.HTTP_502_BAD_REQUEST, {
            "code": "weather_history_unavailable",
            "message": str(exc),
        }) from exc


@app.get("/api/fields/{field_id}/water-balance")
def water_balance(
    field_id: str,
    days: int = Query(default=14, ge=1, le=60),
    kc: float = Query(default=1.0, ge=0, le=2),
    taw_mm: float = Query(default=100, ge=1, le=1000),
    start: str | None = None,
    end: str | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    try:
        payload = weather.get_field_weather(db, field, days=days, past_days=days)
    except weather.WeatherUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    active = field.active_cycle
    crop = db.get(CropType, active.crop_type_id) if active else None
    start_date = _parse_date(start) or (datetime.now(timezone.utc).date() - timedelta(days=days - 1))
    end_date = _parse_date(end) or datetime.now(timezone.utc).date()
    analysis = weather.analyse_period(payload["daily"], crop, start_date, end_date)
    area_m2 = field.area_m2

    irrigation_by_date: dict[str, float] = {}
    records = (
        db.query(IrrigationRecord)
        .filter(IrrigationRecord.field_id == field.id,
                IrrigationRecord.date >= datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None),
                IrrigationRecord.date <= datetime.combine(end_date, datetime.max.time(), tzinfo=timezone.utc).replace(tzinfo=None))
        .all()
    )
    for record in records:
        if record.source == "ESTIMATED":
            continue  # estimated requirements are not counted as applied water
        if record.volume_m3 is not None:
            key = record.date.date().isoformat()
            irrigation_by_date[key] = irrigation_by_date.get(key, 0.0) + record.volume_m3 * 1000.0 / area_m2

    series = []
    depletion = 0.0
    missing = 0
    for row in sorted(payload["daily"], key=lambda r: r["date"]):
        row_date = _parse_date(row["date"])
        if row_date is None or row_date < start_date or row_date > end_date:
            continue
        et0 = row.get("et0_mm")
        precip = row.get("precip_mm")
        if et0 is None or precip is None:
            missing += 1
            continue
        eff = agri.effective_precipitation(float(precip), float(et0))
        irr_mm = irrigation_by_date.get(row["date"], 0.0)
        result = agri.water_balance(
            depletion_start_mm=depletion, effective_precip_mm=eff, irrigation_mm=irr_mm,
            et0_mm=float(et0), crop_coefficient=kc, total_available_water_mm=taw_mm,
        )
        depletion = float(result["depletion_end_mm"])
        series.append({
            "date": row["date"], "et0_mm": round(float(et0), 3), "precip_mm": round(float(precip), 3),
            "effective_precip_mm": round(eff, 3), "irrigation_mm": round(irr_mm, 3),
            "etc_mm": result["etc_mm"], "depletion_start_mm": round(depletion - result["etc_mm"] + eff + irr_mm, 3),
            "depletion_end_mm": result["depletion_end_mm"], "irrigation_need_mm": result["irrigation_need_mm"],
            "runoff_mm": result["runoff_mm"],
            "is_forecast": bool(row.get("is_forecast")),
        })
    return {
        "field_id": field.id,
        "area_m2": round(area_m2, 2),
        "kc": kc,
        "taw_mm": taw_mm,
        "period": {"start": start_date.isoformat(), "end": end_date.isoformat()},
        "series": series,
        "totals": {
            "et0_mm": round(sum(r["et0_mm"] for r in series), 2),
            "precip_mm": round(sum(r["precip_mm"] for r in series), 2),
            "effective_precip_mm": round(sum(r["effective_precip_mm"] for r in series), 2),
            "irrigation_mm": round(sum(r["irrigation_mm"] for r in series), 2),
            "final_depletion_mm": round(series[-1]["depletion_end_mm"], 2) if series else None,
            "missing_days": missing,
        },
        "assumptions": [
            "Single root-zone bucket, no runoff except when depletion would go below zero, no capillary rise.",
            "ETc = Kc * ET0; ET0 is FAO-56 Penman-Monteith from provider weather.",
            "Irrigation water is measured volume converted to mm (m3 / area). ESTIMATED records are excluded.",
            "Initial depletion assumes field capacity at the start of the period; adjust with soil observations.",
        ],
        "disclaimer": "A model estimate for planning, not a measurement or irrigation prescription.",
    }


# ---------------------------------------------------------------------------
# Yield and finance
# ---------------------------------------------------------------------------
def _harvest_rows(farm_id: str, db: Session) -> list[dict[str, Any]]:
    cycles = (
        db.query(CropCycle)
        .join(Field, CropCycle.field_id == Field.id)
        .filter(Field.farm_id == farm_id, CropCycle.harvest_quantity.is_not(None))
        .all()
    )
    rows = []
    for cycle in cycles:
        field = db.get(Field, cycle.field_id)
        crop = db.get(CropType, cycle.crop_type_id)
        area_ha = field.area_m2 / 10_000 if field else None
        qty_kg = agri.to_kg(cycle.harvest_quantity, cycle.harvest_unit) if (
            cycle.harvest_quantity is not None and cycle.harvest_unit) else None
        rows.append({
            "id": cycle.id, "field_id": cycle.field_id, "crop_type_id": cycle.crop_type_id,
            "crop": crop.name_en if crop else None, "variety": cycle.variety,
            "planting_date": _iso(cycle.planting_date), "harvest_date": _iso(cycle.harvest_date),
            "quantity": cycle.harvest_quantity, "unit": cycle.harvest_unit,
            "quantity_kg": round(qty_kg, 4) if qty_kg is not None else None,
            "field_area_ha": round(area_ha, 6) if area_ha else None,
            "yield_kg_ha": round(qty_kg / area_ha, 4) if qty_kg is not None and area_ha else None,
        })
    return rows


@app.get("/api/farms/{farm_id}/yield")
def farm_yield(farm_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_farm_or_404(user, farm_id, db)
    rows = _harvest_rows(farm_id, db)
    by_crop: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_crop.setdefault(row["crop"] or "Unknown", []).append(row)
    crop_summaries = []
    for crop_name, items in sorted(by_crop.items()):
        summary = agri.summarise_yields(items, value_key="yield_kg_ha")
        estimate = None
        if summary["count"] >= 3 and summary["mean"] is not None:
            estimate = {
                "method": "historical_average",
                "estimate_kg_ha": summary["mean"],
                "data_points": summary["count"],
                "confidence": "medium" if summary["count"] >= 5 else "low",
                "label": "historical average estimate, not a predictive model",
            }
        crop_summaries.append({
            "crop": crop_name, "records": len(items), "summary": summary, "estimate": estimate,
        })
    overall = agri.summarise_yields(rows, value_key="yield_kg_ha")
    return {
        "records": rows,
        "by_crop": crop_summaries,
        "overall": overall,
        "model_status": "descriptive_baseline",
        "note": ("No machine-learning model is trained. With at least three historical harvests a "
                 "crop-level historical average is shown as an estimate; it is not a validated predictor."),
    }


@app.get("/api/farms/{farm_id}/finance")
def farm_finance(farm_id: str, field_id: str | None = None, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    get_farm_or_404(user, farm_id, db)
    costs = (
        db.query(CostRecord).join(Field, CostRecord.field_id == Field.id)
        .filter(Field.farm_id == farm_id)
        .order_by(CostRecord.date.desc()).all()
    )
    revenues = (
        db.query(RevenueRecord).join(Field, RevenueRecord.field_id == Field.id)
        .filter(Field.farm_id == farm_id)
        .order_by(RevenueRecord.date.desc()).all()
    )
    if field_id:
        costs = [c for c in costs if c.field_id == field_id]
        revenues = [r for r in revenues if r.field_id == field_id]
    cost_total = round(sum(c.amount for c in costs), 2)
    revenue_total = round(sum(r.amount for r in revenues), 2)
    by_field: dict[str, dict[str, float]] = {}
    for c in costs:
        bucket = by_field.setdefault(c.field_id, {"cost": 0.0, "revenue": 0.0, "currency": c.currency})
        bucket["cost"] += c.amount
    for r in revenues:
        bucket = by_field.setdefault(r.field_id, {"cost": 0.0, "revenue": 0.0, "currency": r.currency})
        bucket["revenue"] += r.amount
    for bucket in by_field.values():
        bucket["gross_margin"] = round(bucket["revenue"] - bucket["cost"], 2)
    return {
        "costs": [_plain(c) for c in costs],
        "revenues": [_plain(r) for r in revenues],
        "totals": {"cost": cost_total, "revenue": revenue_total,
                   "gross_margin": round(revenue_total - cost_total, 2)},
        "by_field": by_field,
        "caveat": ("Recorded amounts only. Missing costs/revenue and non-included items mean this is not a "
                   "full financial statement or accounting audit."),
    }


@app.post("/api/fields/{field_id}/costs")
def create_cost(field_id: str, payload: CostIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    record = CostRecord(
        id=uuid.uuid4().hex, field_id=field.id, cycle_id=payload.cycle_id,
        date=datetime.combine(payload.date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None),
        category=payload.category, description=payload.description, amount=payload.amount,
        currency=payload.currency, created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(record)
    db.commit()
    _audit(db, user, "cost.create", "cost_records", record.id, {"category": payload.category})
    db.commit()
    return {"id": record.id}


@app.post("/api/fields/{field_id}/revenue")
def create_revenue(field_id: str, payload: RevenueIn, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    if payload.field_id != field.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "field_id does not match path")
    record = RevenueRecord(
        id=uuid.uuid4().hex, field_id=field.id, cycle_id=payload.cycle_id,
        date=datetime.combine(payload.date, datetime.min.time(), tzinfo=timezone.utc).replace(tzinfo=None),
        description=payload.description, amount=payload.amount, currency=payload.currency,
        created_at=utcnow(), updated_at=utcnow(),
    )
    db.add(record)
    db.commit()
    _audit(db, user, "revenue.create", "revenue_records", record.id, {})
    db.commit()
    return {"id": record.id}


# ---------------------------------------------------------------------------
# Recommendations
# ---------------------------------------------------------------------------
def _satellite_series(db: Session, field_id: str) -> list[dict[str, Any]]:
    scenes = (
        db.query(SatelliteScene).filter(SatelliteScene.field_id == field_id)
        .order_by(SatelliteScene.acquired_at.desc()).all()
    )
    series = []
    for scene in scenes:
        indices = {}
        for index in scene.indices:
            indices[index.index_name] = {
                "mean": index.mean, "valid_pixel_fraction": index.valid_pixel_fraction,
                "p50": index.p50,
            }
        series.append({
            "scene_id": scene.id, "acquired_at": _iso(scene.acquired_at),
            "provider": scene.provider, "scene_id": scene.scene_id,
            "indices": indices, "status": scene.status,
        })
    return series


def _recommendation_context(
    field: Field,
    db: Session,
    days: int = 14,
    weather_payload: Mapping[str, Any] | None = None,
):
    active = field.active_cycle
    crop = db.get(CropType, active.crop_type_id) if active else None
    soil = [_soil_out(o) for o in (
        db.query(SoilObservation).filter(SoilObservation.field_id == field.id)
        .order_by(SoilObservation.sample_date.desc()).limit(20).all()
    )]
    irrigation = [
        {"id": r.id, "date": _iso(r.date), "volume_m3": r.volume_m3, "source": r.source}
        for r in db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id)
        .order_by(IrrigationRecord.date.desc()).limit(50).all()
    ]
    weather_error = None
    try:
        if weather_payload is not None:
            payload = weather_payload
            daily = payload.get("daily") or []
            dates = [str(r.get("date")) for r in daily if r.get("date")]
            start = min(dates)[:10] if dates else _today() - timedelta(days=days)
            end = max(dates)[:10] if dates else _today()
        else:
            payload = weather.get_field_weather(db, field, days=days, past_days=days)
            daily = payload["daily"]
            start = (_today() - timedelta(days=days)).isoformat()
            end = _today().isoformat()
        crop_obj = crop
        analysis = weather.analyse_period(
            daily, crop_obj,
            date.fromisoformat(start) if start else None,
            date.fromisoformat(end) if end else None,
        )
        weather_data = {**analysis, "retrieved_at": payload.get("retrieved_at"),
                        "stale": payload.get("stale", False)}
    except weather.WeatherUnavailable as exc:
        weather_error = str(exc)
        weather_data = None
    crop_dict = _cycle_payload(active, db, field) if active else None
    recs = recommendations.recommendations_for_field(
        field={"id": field.id, "name": field.name},
        crop=crop_dict,
        soil_observations=soil,
        weather=weather_data,
        satellite_series=_satellite_series(db, field.id),
        irrigation_records=irrigation,
        today=_today(),
    )
    return recs, weather_data, weather_error, crop_dict


@app.get("/api/fields/{field_id}/recommendations")
def field_recommendations(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    recs, weather_data, weather_error, _crop_dict = _recommendation_context(field, db, days=14)
    return {
        "field_id": field.id,
        "generated_at": _iso(utcnow()),
        "weather_available": weather_data is not None,
        "weather_error": weather_error,
        "recommendations": recs,
        "note": "Rule-based prompts with inputs, timestamps, confidence basis and limitations.",
    }


@app.post("/api/fields/{field_id}/recommendations/run")
def run_field_recommendations(
    field_id: str,
    payload: RecommendationRunIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    days = payload.days if payload else 14
    recs, weather_data, weather_error, _crop_dict = _recommendation_context(field, db, days=days)
    active = field.active_cycle
    soil_count = db.query(SoilObservation).filter(SoilObservation.field_id == field.id).count()
    irrigation_count = db.query(IrrigationRecord).filter(IrrigationRecord.field_id == field.id).count()
    run = RecommendationRun(
        id=uuid.uuid4().hex,
        field_id=field.id,
        cycle_id=active.id if active else None,
        inputs={
            "window_days": days,
            "weather_available": weather_data is not None,
            "weather_error": weather_error,
            "soil_samples": soil_count,
            "irrigation_records": irrigation_count,
            "satellite_scenes": len(_satellite_series(db, field.id)),
        },
        recommendations=recs,
        data_status="provider_unavailable" if weather_data is None else "mixed",
        engine_version="agrova-recipes-2.0",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return {
        "run": {
            "id": run.id,
            "created_at": _iso(run.created_at),
            "cycle_id": run.cycle_id,
            "data_status": run.data_status,
            "engine_version": run.engine_version,
            "inputs": run.inputs,
        },
        "recommendations": recs,
        "weather_error": weather_error,
        "note": "Recommendations and their inputs are stored for later comparison; they are not prescriptions.",
    }


@app.get("/api/fields/{field_id}/recommendations/runs")
def list_recommendation_runs(
    field_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    limit: int | None = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    field = get_field_or_404(user, field_id, db)
    runs = (
        db.query(RecommendationRun)
        .filter(RecommendationRun.field_id == field.id)
        .order_by(RecommendationRun.created_at.desc())
        .all()
    )
    total = len(runs)
    if limit is not None:
        runs = runs[offset:offset + limit]
    return {
        "field_id": field.id,
        "count": total,
        "total": total,
        "limit": limit,
        "offset": offset,
        "runs": [
            {
                "id": r.id,
                "created_at": _iso(r.created_at),
                "cycle_id": r.cycle_id,
                "data_status": r.data_status,
                "engine_version": r.engine_version,
                "recommendation_count": len(r.recommendations),
                "rule_ids": [str(x.get("rule_id")) for x in r.recommendations],
                "inputs": r.inputs,
            }
            for r in runs
        ],
    }


@app.get("/api/fields/{field_id}/recommendations/runs/{run_id}/compare")
def compare_recommendation_runs(
    field_id: str,
    run_id: str,
    previous_run_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    current = db.get(RecommendationRun, run_id)
    if current is None or current.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Recommendation run not found")
    previous = db.get(RecommendationRun, previous_run_id) if previous_run_id else None
    if previous is None:
        previous = (
            db.query(RecommendationRun)
            .filter(RecommendationRun.field_id == field.id, RecommendationRun.created_at < current.created_at)
            .order_by(RecommendationRun.created_at.desc())
            .first()
        )
    if previous is None:
        return {
            "field_id": field.id,
            "current_run_id": current.id,
            "previous_run_id": None,
            "message": "No earlier recommendation run is stored for this field.",
            "added": [],
            "removed": [],
            "changed": [],
            "counts": {"current": len(current.recommendations), "previous": 0},
        }

    def by_rule(run: RecommendationRun) -> dict[str, dict[str, Any]]:
        out = {}
        for rec in run.recommendations:
            key = str(rec.get("rule_id") or rec.get("title") or "")
            out[key] = rec
        return out

    cur, prev = by_rule(current), by_rule(previous)
    added = [cur[k] for k in cur.keys() - prev.keys()]
    removed = [prev[k] for k in prev.keys() - cur.keys()]
    changed = []
    for key in cur.keys() & prev.keys():
        a, b = cur[key], prev[key]
        if a.get("severity") != b.get("severity") or a.get("confidence") != b.get("confidence") \
                or a.get("title") != b.get("title"):
            changed.append({"rule_id": key, "previous": b, "current": a})
    return {
        "field_id": field.id,
        "current_run_id": current.id,
        "previous_run_id": previous.id,
        "counts": {"current": len(current.recommendations), "previous": len(previous.recommendations)},
        "added": added,
        "removed": removed,
        "changed": changed,
        "note": "Rule presence/severity/confidence changes are workflow signals; they are not diagnoses.",
    }


def _cycle_rows_for_report(field: Field, db: Session, scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ndvi_points = analytics.vegetation_trend(scenes, "ndvi")["points"]
    cycles = (
        db.query(CropCycle)
        .filter(CropCycle.field_id == field.id)
        .order_by(CropCycle.planting_date.asc())
        .all()
    )
    rows: list[dict[str, Any]] = []
    for cycle in cycles:
        crop_type = db.get(CropType, cycle.crop_type_id)
        yield_kg_ha = None
        if cycle.harvest_quantity is not None and cycle.harvest_unit and field.area_m2:
            yield_kg_ha = agri.yield_per_hectare(
                cycle.harvest_quantity, cycle.harvest_unit, field.area_m2 / 10000.0
            )
        start = cycle.planting_date.date().isoformat() if cycle.planting_date else None
        end = cycle.harvest_date.date().isoformat() if cycle.harvest_date else None
        means = [
            float(p["mean"]) for p in ndvi_points
            if (not start or p["date"] >= start) and (not end or p["date"] <= end)
        ]
        rows.append({
            "cycle_id": cycle.id,
            "crop_name": crop_type.name_en if crop_type else None,
            "crop": crop_type.name_en if crop_type else None,
            "variety": cycle.variety,
            "start_date": start,
            "end_date": end,
            "status": cycle.status,
            "total_yield_kg": cycle.harvest_quantity,
            "yield_unit": cycle.harvest_unit,
            "yield_kg_ha": round(float(yield_kg_ha), 4) if yield_kg_ha is not None else None,
            "mean_ndvi": round(sum(means) / len(means), 6) if means else None,
            "ndvi_scenes": len(means),
            "notes": cycle.notes,
        })
    return rows


def _build_field_report(field: Field, db: Session, days: int = 90) -> dict[str, Any]:
    active = field.active_cycle
    crop_type = db.get(CropType, active.crop_type_id) if active else None
    scenes = _satellite_series(db, field.id)
    history = None
    try:
        history = weather.get_field_weather_history(db, field, days=days, crop=crop_type)
    except weather.WeatherUnavailable:
        history = None
    weather_payload = None
    if history is not None:
        weather_payload = {
            "daily": history.get("daily"),
            "retrieved_at": history.get("retrieved_at"),
            "stale": history.get("stale"),
        }
    recs, weather_data, weather_error, crop_dict = _recommendation_context(
        field, db, days=min(30, max(7, days)), weather_payload=weather_payload
    )
    cycles = _cycle_rows_for_report(field, db, scenes)
    weather_section = None
    if history is not None:
        weather_section = {
            "provider": history.get("provider"),
            "retrieved_at": history.get("retrieved_at"),
            "stale": history.get("stale"),
            "daily": history.get("daily"),
            "analysis": weather_data,
            "provenance_summary": history.get("provenance_summary"),
            "note": history.get("note"),
        }
    report = analytics.build_field_report(
        field={
            "id": field.id,
            "name": field.name,
            "area_ha": float(getattr(field, "area_ha", 0.0) or (field.area_m2 / 10000.0)),
            "geometry": field.geometry,
        },
        cycles=cycles,
        scenes=scenes,
        weather=weather_section,
        recommendations=recs,
        water_balance=None,
        crop=crop_dict,
    )
    if weather_error:
        report["weather_error"] = weather_error
    if history is None:
        report["weather"]["note"] = "Weather history is unavailable for this report."
    return report


@app.get("/api/fields/{field_id}/analytics")
def field_analytics(
    field_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    active = field.active_cycle
    crop_type = db.get(CropType, active.crop_type_id) if active else None
    scenes = _satellite_series(db, field.id)
    history = None
    try:
        history = weather.get_field_weather_history(db, field, days=90, crop=crop_type)
    except weather.WeatherUnavailable:
        history = None
    weather_payload = (
        {"daily": history.get("daily"), "retrieved_at": history.get("retrieved_at"),
         "stale": history.get("stale")}
        if history is not None else None
    )
    recs, weather_data, weather_error, _ = _recommendation_context(
        field, db, days=30, weather_payload=weather_payload
    )
    cycles = _cycle_rows_for_report(field, db, scenes)
    ndvi = analytics.vegetation_trend(scenes, "ndvi")
    ndwi = analytics.vegetation_trend(scenes, "ndwi")
    soil_rows = db.query(SoilObservation).filter(SoilObservation.field_id == field.id).all()
    soil_moisture = [
        {"date": _iso(o.sample_date), "moisture_pct": o.moisture_pct}
        for o in sorted(soil_rows, key=lambda x: x.sample_date) if o.moisture_pct is not None
    ]
    weather_for_moisture = {"daily": history.get("daily")} if history is not None else None
    return {
        "field_id": field.id,
        "vegetation": {"ndvi": ndvi, "ndwi": ndwi},
        "moisture": analytics.moisture_trend(weather_for_moisture, ndwi.get("points"), soil_moisture),
        "seasonal_comparison": analytics.seasonal_comparison(scenes, "ndvi"),
        "crop_cycle_comparisons": analytics.crop_cycle_comparisons(cycles),
        "recommendations": recs,
        "weather_error": weather_error,
        "data_status": "mixed",
        "limitations": [
            "Analytics describe stored observations and weather model output; they are not diagnoses or yield forecasts.",
            "Satellite points require ingested scenes; missing acquisitions stay missing.",
        ],
    }


@app.post("/api/fields/{field_id}/reports")
def create_field_report(
    field_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    report = _build_field_report(field, db)
    stored = FieldReport(
        id=uuid.uuid4().hex,
        field_id=field.id,
        report_type="field_report",
        format="json",
        title=f"Field report — {field.name}",
        payload=report,
        size_bytes=len(json.dumps(report, default=str).encode("utf-8")),
        content_type="application/json",
    )
    db.add(stored)
    db.commit()
    db.refresh(stored)
    return {
        "report_id": stored.id,
        "created_at": _iso(stored.created_at),
        "report": report,
        "note": "Snapshot of stored observations, weather model output and rule-based recommendations.",
    }


@app.get("/api/fields/{field_id}/reports")
def list_field_reports(
    field_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    limit: int | None = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    field = get_field_or_404(user, field_id, db)
    reports = (
        db.query(FieldReport)
        .filter(FieldReport.field_id == field.id)
        .order_by(FieldReport.created_at.desc())
        .all()
    )
    total = len(reports)
    if limit is not None:
        reports = reports[offset:offset + limit]
    return {
        "field_id": field.id,
        "count": total,
        "total": total,
        "limit": limit,
        "offset": offset,
        "reports": [
            {
                "id": r.id,
                "report_type": r.report_type,
                "title": r.title,
                "created_at": _iso(r.created_at),
                "size_bytes": r.size_bytes,
            }
            for r in reports
        ],
    }


@app.get("/api/fields/{field_id}/reports/{report_id}")
def get_field_report(
    field_id: str,
    report_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    report = db.get(FieldReport, report_id)
    if report is None or report.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    return report.payload


@app.get("/api/fields/{field_id}/reports/{report_id}/export")
def export_field_report(
    field_id: str,
    report_id: str,
    format: str = Query(default="json", pattern="^(json|csv)$"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    report = db.get(FieldReport, report_id)
    if report is None or report.field_id != field.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found")
    if format == "json":
        return JSONResponse(report.payload, headers={"Content-Disposition": f'attachment; filename="{field.id}-report.json"'})
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["section", "item", "value", "unit", "note"])

    def add(section: str, item: str, value: Any, unit: str = "", note: str = "") -> None:
        writer.writerow([section, item, json.dumps(value, default=str) if isinstance(value, (dict, list)) else value, unit, note])

    add("field", "name", field.name)
    add("field", "area_ha", float(getattr(field, "area_ha", 0.0) or (field.area_m2 / 10000.0)), "ha")
    for cycle in report.payload.get("cycles", []):
        add("cycle", cycle.get("cycle_id"), cycle.get("crop_name"))
        add("cycle", f"{cycle.get('cycle_id')} yield_kg_ha", cycle.get("yield_kg_ha"), "kg/ha")
        add("cycle", f"{cycle.get('cycle_id')} mean_ndvi", cycle.get("mean_ndvi"), "")
    for key in ("ndvi", "ndwi"):
        trend = report.payload.get("vegetation", {}).get(key, {}).get("trend", {})
        add("vegetation", key, trend.get("direction"), "")
        add("vegetation", f"{key} slope_per_day", trend.get("slope_per_day"), "")
    moisture = report.payload.get("moisture", {})
    add("moisture", "precipitation_mm", moisture.get("precipitation_mm"), "mm")
    add("moisture", "et0_mm", moisture.get("et0_mm"), "mm")
    add("moisture", "effective_precipitation_mm", moisture.get("effective_precipitation_mm"), "mm")
    for rec in report.payload.get("recommendations", []):
        add("recommendation", rec.get("rule_id"), rec.get("severity"), "", str(rec.get("title")))
        add("recommendation", f"{rec.get('rule_id')} confidence", rec.get("confidence"), "")
    add("data_status", "report_status", report.payload.get("data_status"))
    for note in report.payload.get("limitations", []):
        add("limitations", "note", note)
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{field.id}-report.csv"'},
    )


@app.get("/api/farms/{farm_id}/recommendations")
def farm_recommendations(farm_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    farm = get_farm_or_404(user, farm_id, db)
    fields = db.query(Field).filter(Field.farm_id == farm.id).all()
    all_recs = []
    for field in fields:
        detail = field_recommendations(field.id, user, db)
        for rec in detail["recommendations"]:
            rec["field_name"] = field.name
        all_recs.extend(detail["recommendations"])
    return recommendations.farm_summary_recommendations(farm_name=farm.name, field_recommendations=all_recs)


# ---------------------------------------------------------------------------
# Satellite
# ---------------------------------------------------------------------------
def _satellite_status() -> dict[str, Any]:
    return {
        "auto_download": False,
        "rasterio_available": satellite.rasterio is not None,
        "providers": [
            "Earth Search / AWS Open Data (Sentinel-2 L2A, public STAC, no API key)",
            "Copernicus Data Space / Sentinel Hub (optional, credentials required)",
        ],
        "ingestion": "Sentinel-2 STAC search/window processing; GeoTIFF upload (rasterio optional)",
        "note": "Real imagery is read from the provider and cached locally. If the provider fails or no valid pixels remain, the API returns an error/unavailable state rather than synthetic data.",
    }


def _meta_utc(value: Any) -> datetime | None:
    dt = _parse_dt(value)
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _store_stac_scene(db: Session, field: Field, meta: dict[str, Any]) -> SatelliteScene:
    scene_id = str(meta.get("scene_id") or "")
    scene = (
        db.query(SatelliteScene)
        .filter(SatelliteScene.field_id == field.id, SatelliteScene.scene_id == scene_id)
        .first()
    )
    if scene is None:
        scene = SatelliteScene(id=uuid.uuid4().hex, field_id=field.id)
        db.add(scene)
    scene.provider = "earth-search"
    scene.scene_id = scene_id
    scene.acquired_at = _meta_utc(meta.get("acquired_at")) or utcnow().replace(tzinfo=None)
    cloud = meta.get("cloud_cover_pct")
    scene.cloud_cover_pct = float(cloud) if cloud is not None else None
    scene.crs = str(meta.get("crs") or "")
    scene.resolution_m = 10.0
    scene.bands = list(meta.get("bands") or [])
    scene.status = "AVAILABLE"
    scene.error = ""
    scene.provider_url = (
        f"https://earth-search.aws.element84.com/v1/collections/{stac.COLLECTION}/items/{scene_id}"
    )
    scene.processing = str(meta.get("processing") or "")
    scene.scene_metadata = meta
    scene.data_status = str(meta.get("data_status") or "AVAILABLE")
    db.query(SatelliteIndex).filter(SatelliteIndex.scene_id == scene.id).delete(
        synchronize_session=False
    )
    for name, stats in (meta.get("indices") or {}).items():
        db.add(
            SatelliteIndex(
                id=uuid.uuid4().hex,
                scene_id=scene.id,
                index_name=name,
                formula=str(stats.get("formula") or ""),
                valid_pixel_fraction=float(stats.get("valid_pixel_fraction") or 0.0),
                mean=stats.get("mean"),
                p10=stats.get("p10"),
                p50=stats.get("p50"),
                p90=stats.get("p90"),
                vmin=stats.get("min"),
                vmax=stats.get("max"),
            )
        )
    db.commit()
    db.refresh(scene)
    return scene


def _scene_public(scene: SatelliteScene, db: Session) -> dict[str, Any]:
    meta = dict(scene.scene_metadata or {})
    indices: dict[str, Any] = {}
    for index in scene.indices:
        indices[index.index_name] = {
            "formula": index.formula,
            "mean": index.mean,
            "p10": index.p10,
            "p50": index.p50,
            "p90": index.p90,
            "min": index.vmin,
            "max": index.vmax,
            "valid_pixel_fraction": index.valid_pixel_fraction,
            "image_url": f"/api/satellite/scenes/{scene.id}/image?index={index.index_name}",
        }
    images = {
        name: f"/api/satellite/scenes/{scene.id}/image?index={name}"
        for name in (meta.get("images") or {}).keys() or indices.keys()
    }
    return {
        "id": scene.id,
        "provider": scene.provider,
        "provider_scene_id": scene.scene_id,
        "acquired_at": _iso(scene.acquired_at),
        "cloud_cover_pct": scene.cloud_cover_pct,
        "crs": scene.crs,
        "resolution_m": scene.resolution_m,
        "bands": scene.bands,
        "status": scene.status,
        "error": scene.error,
        "data_status": scene.data_status,
        "processing": scene.processing,
        "provider_url": scene.provider_url,
        "metadata": meta,
        "indices": indices,
        "images": images,
        "image_bounds_wgs84": meta.get("image_bounds_wgs84"),
        "valid_pixel_fraction": meta.get("valid_pixel_fraction"),
        "mask_source": meta.get("mask_source"),
        "limitations": meta.get("limitations") or [],
        "retrieved_at": meta.get("retrieved_at"),
        "preview_url": f"/api/satellite/scenes/{scene.id}/image?index=ndvi",
    }


def _get_owned_scene(db: Session, scene_id: str, user: User) -> SatelliteScene:
    scene = db.get(SatelliteScene, scene_id)
    if scene is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Scene not found")
    field = db.get(Field, scene.field_id)
    farm = db.get(Farm, field.farm_id) if field else None
    if field is None or farm is None or farm.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Scene not found")
    return scene


@app.get("/api/fields/{field_id}/satellite")
def get_satellite(field_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    field = get_field_or_404(user, field_id, db)
    scenes = (
        db.query(SatelliteScene).filter(SatelliteScene.field_id == field.id)
        .order_by(SatelliteScene.acquired_at.desc()).all()
    )
    series = []
    for scene in scenes:
        indices = {}
        for index in scene.indices:
            indices[index.index_name] = {
                "formula": index.formula, "mean": index.mean, "p10": index.p10, "p50": index.p50,
                "p90": index.p90, "valid_pixel_fraction": index.valid_pixel_fraction,
            }
        series.append({
            "scene_id": scene.id, "provider_scene_id": scene.scene_id, "provider": scene.provider,
            "acquired_at": _iso(scene.acquired_at), "cloud_cover_pct": scene.cloud_cover_pct,
            "resolution_m": scene.resolution_m, "crs": scene.crs, "bands": scene.bands,
            "status": scene.status, "error": scene.error, "indices": indices,
        })
    comparison = None
    if len(series) >= 2:
        from .satellite import compare_index

        current = series[0]["indices"]
        previous = series[1]["indices"]
        comparison = {}
        for name in current:
            if name in previous:
                comparison[name] = compare_index(
                    {"indices": current, "acquired_at": series[0]["acquired_at"]},
                    {"indices": previous, "acquired_at": series[1]["acquired_at"]},
                    name,
                )
    return {
        "field_id": field.id,
        "status": _satellite_status(),
        "scenes": series,
        "latest_comparison": comparison or None,
        "available": bool(scenes),
        "message": ("No satellite scenes for this field yet. Upload a GeoTIFF with the required bands "
                    "or configure a provider; AGROVA will not show imagery it does not have.")
        if not scenes else None,
    }


@app.get("/api/fields/{field_id}/satellite/search")
def search_satellite_scenes(
    field_id: str,
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    max_cloud_cover: float | None = Query(default=None, ge=0, le=100),
    limit: int = Query(default=24, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    bounds = geo.geometry_bounds(field.geometry)
    bbox = [bounds["min_lon"], bounds["min_lat"], bounds["max_lon"], bounds["max_lat"]]
    start_iso = start.isoformat() + "T00:00:00Z" if start else None
    end_iso = end.isoformat() + "T23:59:59Z" if end else None
    try:
        scenes = stac.search_scenes(bbox, start_iso, end_iso, max_cloud_cover, limit=limit)
    except stac.SatelliteUnavailable as exc:
        raise HTTPException(status.HTTP_502_BAD_REQUEST, {
            "code": "satellite_provider_unavailable",
            "message": str(exc),
        }) from exc
    loaded = {
        s.scene_id
        for s in db.query(SatelliteScene)
        .filter(SatelliteScene.field_id == field.id, SatelliteScene.provider == "earth-search")
        .all()
    }
    for scene in scenes:
        scene["already_loaded"] = scene.get("scene_id") in loaded
    return {
        "field_id": field.id,
        "provider": "earth-search",
        "provider_name": "Earth Search / AWS Open Data (Sentinel-2 L2A)",
        "search": {
            "bbox": bbox,
            "start": start_iso,
            "end": end_iso,
            "max_cloud_cover": max_cloud_cover,
            "limit": limit,
        },
        "count": len(scenes),
        "scenes": scenes,
        "limitations": [
            "Search results are catalog metadata; indices are computed only when a scene is loaded.",
            "Cloud cover is the provider's scene-level value; the valid-pixel fraction after field-window masking may differ.",
            "The provider archive and processing baseline may change; scene metadata is stored with each load.",
        ],
    }


@app.post("/api/fields/{field_id}/satellite/load")
async def load_satellite_scene(
    field_id: str,
    payload: SatelliteLoadIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    bounds = geo.geometry_bounds(field.geometry)
    bbox = [bounds["min_lon"], bounds["min_lat"], bounds["max_lon"], bounds["max_lat"]]
    start_iso = payload.start.isoformat() + "T00:00:00Z" if payload.start else None
    end_iso = payload.end.isoformat() + "T23:59:59Z" if payload.end else None
    try:
        scenes = stac.search_scenes(
            bbox, start_iso, end_iso, payload.max_cloud_cover, limit=100
        )
        match = next((s for s in scenes if s.get("scene_id") == payload.scene_id), None)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Scene not found in the requested search")
        meta = await run_in_threadpool(stac.process_scene_window, field.geometry, match)
        scene = _store_stac_scene(db, field, meta)
        return {
            "scene": _scene_public(scene, db),
            "metadata": meta,
            "note": "Real Sentinel-2 L2A window processed from Earth Search; SCL cloud/shadow/snow pixels excluded.",
        }
    except HTTPException:
        raise
    except stac.SatelliteUnavailable as exc:
        raise HTTPException(status.HTTP_502_BAD_REQUEST, {
            "code": "satellite_processing_failed",
            "message": str(exc),
        }) from exc
    except satellite.RasterioUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {
            "code": "rasterio_unavailable",
            "message": str(exc),
        }) from exc
    except satellite.NoValidPixels as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, {
            "code": "no_valid_pixels",
            "message": str(exc),
        }) from exc
    except satellite.MissingBands as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, {
            "code": "missing_bands",
            "missing": exc.missing,
            "message": str(exc),
        }) from exc


@app.get("/api/fields/{field_id}/satellite/scenes")
def list_stac_scenes(
    field_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    limit: int | None = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    get_field_or_404(user, field_id, db)
    scenes = (
        db.query(SatelliteScene)
        .filter(SatelliteScene.field_id == field_id)
        .order_by(SatelliteScene.acquired_at.desc())
        .all()
    )
    total = len(scenes)
    if limit is not None:
        scenes = scenes[offset:offset + limit]
    return {"field_id": field_id, "count": total, "total": total, "limit": limit,
            "offset": offset, "scenes": [_scene_public(s, db) for s in scenes]}


@app.get("/api/satellite/scenes/{scene_id}/image")
def satellite_scene_image(
    scene_id: str,
    index: str = Query(default="ndvi"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scene = _get_owned_scene(db, scene_id, user)
    meta = scene.scene_metadata or {}
    if scene.provider == "earth-search" and meta.get("images"):
        filename = (meta.get("images") or {}).get(index)
        if filename:
            path = stac._cache_dir(scene.scene_id) / filename
            if path.exists():
                return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
    if index == "ndvi":
        path = settings.satellite_preview_dir / f"{scene.id}_ndvi.png"
        if path.exists():
            return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Image not available for this index")


@app.get("/api/fields/{field_id}/satellite/compare")
def compare_satellite_scenes(
    field_id: str,
    scene_a: str,
    scene_b: str,
    index: str = Query(default="ndvi"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_field_or_404(user, field_id, db)
    scenes = {
        s.id: s
        for s in db.query(SatelliteScene)
        .filter(SatelliteScene.field_id == field_id, SatelliteScene.id.in_([scene_a, scene_b]))
        .all()
    }
    if scene_a not in scenes or scene_b not in scenes:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "One or both scenes were not found for this field")
    current, previous = scenes[scene_a], scenes[scene_b]
    current_stats = next((i for i in current.indices if i.index_name == index), None)
    previous_stats = next((i for i in previous.indices if i.index_name == index), None)
    if current_stats is None or previous_stats is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Index {index} is not available for both scenes")
    delta = round(float(current_stats.mean) - float(previous_stats.mean), 6)
    relative = round(delta / abs(float(previous_stats.mean)), 6) if previous_stats.mean not in (None, 0) else None
    return {
        "index_name": index,
        "current": {
            "scene_id": current.id,
            "provider_scene_id": current.scene_id,
            "acquired_at": _iso(current.acquired_at),
            "mean": current_stats.mean,
            "valid_pixel_fraction": current_stats.valid_pixel_fraction,
        },
        "previous": {
            "scene_id": previous.id,
            "provider_scene_id": previous.scene_id,
            "acquired_at": _iso(previous.acquired_at),
            "mean": previous_stats.mean,
            "valid_pixel_fraction": previous_stats.valid_pixel_fraction,
        },
        "absolute_change": delta,
        "relative_change": relative,
        "note": "A change is a signal for field inspection, not a diagnosis of disease, nutrient deficiency or irrigation need.",
    }


@app.get("/api/satellite/status")
def satellite_status(user: User = Depends(get_current_user)):
    return _satellite_status()


@app.post("/api/fields/{field_id}/satellite/ingest-tif")
async def ingest_satellite_tif(
    field_id: str,
    file: UploadFile = File(...),
    provider: str = Form(default="manual-upload"),
    provider_scene_id: str = Form(default=""),
    acquired_at: str | None = Form(default=None),
    cloud_cover: float | None = Form(default=None),
    sidecar: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    field = get_field_or_404(user, field_id, db)
    if satellite.rasterio is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail={"code": "rasterio_unavailable",
                                    "message": "Raster processing is unavailable."})
    filename = file.filename or ""
    if not filename.lower().endswith((".tif", ".tiff")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "GeoTIFF upload must be a .tif/.tiff file")
    scene_id = uuid.uuid4().hex
    scene_dir = settings.satellite_storage_dir / scene_id
    scene_dir.mkdir(parents=True, exist_ok=True)
    destination = scene_dir / Path(filename).name
    size = 0
    with destination.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Upload too large")
            out.write(chunk)
    with destination.open("rb") as fh:
        header = fh.read(8)
    if size < 64 or header[:4] not in (b"II*\x00", b"MM\x00*"):
        destination.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "invalid_raster", "message": "Upload is not a TIFF (missing TIFF magic or too small)."})
    if acquired_at:
        try:
            acquired_dt = datetime.fromisoformat(acquired_at.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            acquired_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    else:
        acquired_dt = datetime.now(timezone.utc).replace(tzinfo=None)

    sidecar_dict: dict[str, Any] = {}
    if sidecar:
        try:
            sidecar_dict = json.loads(sidecar)
        except json.JSONDecodeError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "sidecar must be valid JSON")
    sidecar_path = scene_dir / "metadata.json"
    sidecar_path.write_text(json.dumps({**sidecar_dict, "acquired_at": acquired_dt.isoformat(),
                                       "cloud_cover_pct": cloud_cover}), encoding="utf-8")

    try:
        grid = satellite.read_geotiff(str(destination), sidecar_dict)
        names = satellite.computable_indices(grid.bands)
        if not names:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail={"code": "missing_bands", "missing": ["B04", "B08"],
                        "message": "The raster does not contain enough bands for any supported index."},
            )
        result = satellite.process_scene(
            grid.bands, nodata=grid.nodata, include_arrays=True, names=names
        )
    except satellite.MissingBands as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail={"code": "missing_bands", "missing": exc.missing, "index": exc.index_name})
    except satellite.RasterioUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail={"code": "rasterio_unavailable", "message": str(exc)})
    except satellite.NoValidPixels as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail={"code": "no_valid_pixels", "message": str(exc)})
    except Exception as exc:
        if type(exc).__module__.startswith("rasterio"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                detail={"code": "invalid_raster", "message": str(exc)})
        raise
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail={"code": "invalid_raster", "message": str(exc)})

    scene = SatelliteScene(
        id=uuid.uuid4().hex, field_id=field.id, provider=provider,
        scene_id=provider_scene_id or f"upload-{scene_id}", acquired_at=acquired_dt,
        cloud_cover_pct=cloud_cover, crs=grid.crs or "", resolution_m=grid.resolution_m,
        bands=sorted(grid.bands.keys()), status="AVAILABLE", error="", created_at=utcnow(),
    )
    db.add(scene)
    db.flush()
    for name, stats in result["indices"].items():
        db.add(SatelliteIndex(
            id=uuid.uuid4().hex, scene_id=scene.id, index_name=name, formula=stats["formula"],
            valid_pixel_fraction=stats["valid_pixel_fraction"], mean=stats["mean"], p10=stats["p10"],
            p50=stats["p50"], p90=stats["p90"], vmin=stats["min"], vmax=stats["max"],
        ))
    ndvi = result["arrays"].get("ndvi")
    preview_path = None
    if ndvi is not None:
        preview_path = settings.satellite_preview_dir / f"{scene.id}_ndvi.png"
        satellite.preview_from_results(result["arrays"], str(preview_path), "ndvi")
    db.commit()

    previous = (
        db.query(SatelliteScene).filter(SatelliteScene.field_id == field.id, SatelliteScene.id != scene.id)
        .order_by(SatelliteScene.acquired_at.desc()).first()
    )
    comparison = None
    if previous is not None:
        prev_stats = {i.index_name: i for i in previous.indices}
        comp = {}
        for name, stats in result["indices"].items():
            if name in prev_stats and prev_stats[name].mean is not None and stats["mean"] is not None:
                delta = round(stats["mean"] - prev_stats[name].mean, 6)
                comp[name] = {"previous_mean": prev_stats[name].mean, "current_mean": stats["mean"],
                              "delta": delta, "note": "Signal for inspection, not a diagnosis."}
        comparison = comp or None

    return {
        "scene_id": scene.id,
        "provider_scene_id": scene.scene_id,
        "acquired_at": _iso(scene.acquired_at),
        "cloud_cover_pct": scene.cloud_cover_pct,
        "bands": scene.bands,
        "resolution_m": scene.resolution_m,
        "valid_pixel_fraction": result["valid_pixel_fraction"],
        "cloud_mask": result["cloud_mask"],
        "mask_source": result["mask_source"],
        "indices": result["indices"],
        "preview_url": f"/api/satellite/scenes/{scene.id}/preview.png" if preview_path and preview_path.exists() else None,
        "previous_scene_comparison": comparison,
        "note": "Derived from the uploaded raster values. Invalid/cloud-masked pixels are excluded.",
    }


@app.get("/api/satellite/scenes/{scene_id}/preview.png")
def satellite_preview(scene_id: str, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    scene = db.get(SatelliteScene, scene_id)
    if scene is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Scene not found")
    field = db.get(Field, scene.field_id)
    if field is None or db.get(Farm, field.farm_id) is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Scene not found")
    path = settings.satellite_preview_dir / f"{scene.id}_ndvi.png"
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Preview not available")
    etag = '"' + hashlib.sha256(path.read_bytes()).hexdigest()[:32] + '"'
    last_modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    headers = {
        "ETag": etag,
        "Last-Modified": last_modified,
        "Cache-Control": "private, max-age=3600, immutable",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(path.read_bytes(), media_type="image/png", headers=headers)


# ---------------------------------------------------------------------------
# Offline synchronization
# ---------------------------------------------------------------------------
def _sync_datetime(value: Any) -> datetime | None:
    return _parse_dt(value)


def _field_payload(field: Field) -> dict[str, Any]:
    return {
        "id": field.id, "farm_id": field.farm_id, "name": field.name,
        "description": field.description, "geometry": field.geometry,
        "area_m2": field.area_m2, "centroid_lat": field.centroid_lat,
        "centroid_lon": field.centroid_lon, "updated_at": _iso(field.updated_at),
    }


def _activity_payload(activity: Activity) -> dict[str, Any]:
    return {"id": activity.id, "field_id": activity.field_id, "type": activity.type,
            "date": _iso(activity.date), "notes": activity.notes, "quantity": activity.quantity,
            "unit": activity.unit, "updated_at": _iso(activity.updated_at)}


def _soil_payload(o: SoilObservation) -> dict[str, Any]:
    return {"id": o.id, "field_id": o.field_id, "sample_date": _iso(o.sample_date),
            "sampling_location": o.sampling_location, "soil_type": o.soil_type, "texture": o.texture,
            "ph": o.ph, "moisture_pct": o.moisture_pct, "moisture_source": o.moisture_source,
            "temperature_c": o.temperature_c, "organic_matter_pct": o.organic_matter_pct,
            "nitrogen_pct": o.nitrogen_pct, "phosphorus_ppm": o.phosphorus_ppm,
            "potassium_ppm": o.potassium_ppm, "measurement_method": o.measurement_method,
            "provenance": o.provenance, "updated_at": _iso(o.updated_at)}


def _irrigation_payload(r: IrrigationRecord) -> dict[str, Any]:
    return {"id": r.id, "field_id": r.field_id, "date": _iso(r.date), "method": r.method,
            "volume_m3": r.volume_m3, "duration_min": r.duration_min, "source": r.source,
            "notes": r.notes, "updated_at": _iso(r.updated_at)}


def _cycle_payload_sync(c: CropCycle, db: Session) -> dict[str, Any]:
    field = db.get(Field, c.field_id)
    return {
        "id": c.id, "field_id": c.field_id, "crop_type_id": c.crop_type_id,
        "variety": c.variety, "planting_date": _iso(c.planting_date),
        "expected_growing_days": c.expected_growing_days, "status": c.status,
        "harvest_date": _iso(c.harvest_date), "harvest_quantity": c.harvest_quantity,
        "harvest_unit": c.harvest_unit, "notes": c.notes,
        "updated_at": _iso(c.updated_at),
    }


SYNC_ENTITIES = {
    "fields": _field_payload,
    "activities": _activity_payload,
    "soil_observations": _soil_payload,
    "irrigation_records": _irrigation_payload,
    "crop_cycles": _cycle_payload_sync,
}


def _assert_field_access(user: User, field_id: str, db: Session) -> Field:
    field = db.get(Field, field_id)
    if field is None or db.get(Farm, field.farm_id) is None or db.get(Farm, field.farm_id).owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Field not found")
    return field


@app.get("/api/sync/pull")
def sync_pull(since: str = "1970-01-01T00:00:00Z", user: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    since_dt = _parse_dt(since)
    if since_dt is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid since timestamp")
    # Stored timestamps are naive UTC; compare with naive UTC.
    since_naive = since_dt.replace(tzinfo=None) if since_dt.tzinfo else since_dt
    out: dict[str, list[dict[str, Any]]] = {}
    for entity, serializer in SYNC_ENTITIES.items():
        if entity == "fields":
            rows = db.query(Field).join(Farm, Field.farm_id == Farm.id).filter(
                Farm.owner_id == user.id, Field.updated_at > since_naive
            ).all()
        elif entity == "crop_cycles":
            rows = (
                db.query(CropCycle).join(Field, CropCycle.field_id == Field.id)
                .filter(Field.farm_id.in_(db.query(Farm.id).filter(Farm.owner_id == user.id)),
                        CropCycle.updated_at > since_naive)
                .all()
            )
        else:
            model = {"activities": Activity, "soil_observations": SoilObservation,
                     "irrigation_records": IrrigationRecord}[entity]
            rows = (
                db.query(model).join(Field, getattr(model, "field_id") == Field.id)
                .filter(Field.farm_id.in_(db.query(Farm.id).filter(Farm.owner_id == user.id)),
                        getattr(model, "updated_at") > since_naive)
                .all()
            )
        out[entity] = [serializer(row, db) if entity == "crop_cycles" else serializer(row) for row in rows]
    return {"server_time": _iso(utcnow()), "since": since, "entities": out}


@app.post("/api/sync/push")
@_idempotent
def sync_push(payload: SyncPushIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    applied: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for change in payload.changes:
        client_ts = _parse_dt(change.client_updated_at)
        if client_ts is None:
            conflicts.append({"entity": change.entity, "id": change.record_id,
                              "reason": "invalid_client_timestamp"})
            continue
        try:
            if change.entity == "fields":
                obj = db.get(Field, change.record_id)
                if obj is not None:
                    server_ts = _naive_utc(obj.updated_at)
                    if client_ts.replace(tzinfo=None) < server_ts - timedelta(seconds=1):
                        conflicts.append({"entity": change.entity, "id": change.record_id,
                                         "reason": "conflict", "server_updated_at": _iso(obj.updated_at)})
                        continue
                    for key in ("name", "description", "geometry", "farm_id"):
                        if key in change.payload:
                            setattr(obj, key, change.payload[key])
                    if "geometry" in change.payload:
                        info = geo.describe_geometry(geo.validate_geometry(change.payload["geometry"]))
                        obj.area_m2 = info["area_m2"]
                        obj.centroid_lat = info["centroid_lat"]
                        obj.centroid_lon = info["centroid_lon"]
                    obj.updated_at = client_ts.replace(tzinfo=None)
                else:
                    if db.get(Farm, change.payload.get("farm_id")) is None:
                        conflicts.append({"entity": change.entity, "id": change.record_id,
                                         "reason": "unknown_farm"})
                        continue
                    obj = Field(
                        id=change.record_id, farm_id=change.payload["farm_id"],
                        name=str(change.payload.get("name", "Field"))[:160],
                        description=str(change.payload.get("description", ""))[:1000],
                        geometry=change.payload["geometry"], created_at=client_ts.replace(tzinfo=None),
                        updated_at=client_ts.replace(tzinfo=None),
                    )
                    info = geo.describe_geometry(geo.validate_geometry(change.payload["geometry"]))
                    obj.area_m2 = info["area_m2"]
                    obj.centroid_lat = info["centroid_lat"]
                    obj.centroid_lon = info["centroid_lon"]
                    db.add(obj)
                applied.append(f"fields:{change.record_id}")

            elif change.entity in {"activities", "soil_observations", "irrigation_records"}:
                model = {"activities": Activity, "soil_observations": SoilObservation,
                         "irrigation_records": IrrigationRecord}[change.entity]
                obj = db.get(model, change.record_id)
                if obj is not None:
                    if client_ts.replace(tzinfo=None) < _naive_utc(obj.updated_at) - timedelta(seconds=1):
                        conflicts.append({"entity": change.entity, "id": change.record_id,
                                         "reason": "conflict", "server_updated_at": _iso(obj.updated_at)})
                        continue
                else:
                    _assert_field_access(user, change.payload["field_id"], db)
                    obj = model(id=change.record_id, field_id=change.payload["field_id"],
                                created_at=client_ts.replace(tzinfo=None))
                    db.add(obj)
                for key, value in change.payload.items():
                    if key in {"id", "field_id", "created_at", "updated_at"}:
                        continue
                    if key == "date":
                        setattr(obj, key, _parse_dt(value))
                    elif key in {"ph", "moisture_pct", "temperature_c", "organic_matter_pct",
                                 "nitrogen_pct", "phosphorus_ppm", "potassium_ppm", "quantity",
                                 "volume_m3", "duration_min"}:
                        setattr(obj, key, float(value) if value is not None else None)
                    elif key in {"provenance", "moisture_source", "source", "method", "type", "unit"}:
                        setattr(obj, key, value)
                    elif key == "geometry":
                        setattr(obj, key, value)
                    else:
                        setattr(obj, key, value)
                obj.updated_at = client_ts.replace(tzinfo=None)

            elif change.entity == "crop_cycles":
                obj = db.get(CropCycle, change.record_id)
                if obj is not None:
                    if client_ts.replace(tzinfo=None) < _naive_utc(obj.updated_at) - timedelta(seconds=1):
                        conflicts.append({"entity": change.entity, "id": change.record_id,
                                         "reason": "conflict", "server_updated_at": _iso(obj.updated_at)})
                        continue
                else:
                    _assert_field_access(user, change.payload["field_id"], db)
                    obj = CropCycle(id=change.record_id, field_id=change.payload["field_id"],
                                    crop_type_id=change.payload["crop_type_id"],
                                    created_at=client_ts.replace(tzinfo=None))
                    db.add(obj)
                for key, value in change.payload.items():
                    if key in {"id", "field_id", "created_at", "updated_at"}:
                        continue
                    if key in {"planting_date", "harvest_date"}:
                        setattr(obj, key, _parse_dt(value))
                    elif key in {"harvest_quantity", "expected_growing_days"}:
                        setattr(obj, key, int(value) if key == "expected_growing_days" else float(value))
                    else:
                        setattr(obj, key, value)
                obj.updated_at = client_ts.replace(tzinfo=None)
                if obj.status == "ACTIVE":
                    field = db.get(Field, obj.field_id)
                    if field is not None:
                        other_active = db.query(CropCycle).filter(
                            CropCycle.field_id == field.id, CropCycle.status == "ACTIVE",
                            CropCycle.id != obj.id,
                        ).first()
                        if other_active is not None:
                            # Keep the invariant: the synced cycle is not active if
                            # another ACTIVE cycle already exists for the field.
                            obj.status = "SUPERSEDED"
                            obj.updated_at = client_ts.replace(tzinfo=None)
                # refresh field timestamp so related pull sees the change
                field = db.get(Field, obj.field_id)
                if field is not None:
                    field.updated_at = max(field.updated_at, obj.updated_at)

            else:
                conflicts.append({"entity": change.entity, "id": change.record_id,
                                 "reason": "unsupported_entity"})
            if not conflicts or conflicts[-1]["id"] != change.record_id:
                applied.append(f"{change.entity}:{change.record_id}")
            db.flush()
        except Exception as exc:  # keep the batch going; report per-change
            conflicts.append({"entity": change.entity, "id": change.record_id,
                             "reason": "apply_error", "message": str(exc)})
    db.commit()
    _audit(db, user, "sync.push", "sync", payload.device_id, {"changes": len(payload.changes)})
    db.commit()
    return {"applied": applied, "conflicts": conflicts, "server_time": _iso(utcnow())}


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------
def _farm_export_rows(farm_id: str, db: Session) -> dict[str, list[dict[str, Any]]]:
    fields = db.query(Field).filter(Field.farm_id == farm_id).order_by(Field.created_at).all()
    field_ids = [f.id for f in fields]
    activities = db.query(Activity).filter(Activity.field_id.in_(field_ids)).all() if field_ids else []
    soil = db.query(SoilObservation).filter(SoilObservation.field_id.in_(field_ids)).all() if field_ids else []
    irrigation = db.query(IrrigationRecord).filter(IrrigationRecord.field_id.in_(field_ids)).all() if field_ids else []
    cycles = (
        db.query(CropCycle).join(Field, CropCycle.field_id == Field.id)
        .filter(Field.farm_id == farm_id).all()
    )
    costs = db.query(CostRecord).filter(CostRecord.field_id.in_(field_ids)).all() if field_ids else []
    revenues = db.query(RevenueRecord).filter(RevenueRecord.field_id.in_(field_ids)).all() if field_ids else []
    return {
        "fields": [_field_out(f) for f in fields],
        "activities": [_plain(a) for a in activities],
        "soil_observations": [_soil_out(o) for o in soil],
        "irrigation_records": [_plain(r) for r in irrigation],
        "crop_cycles": [_cycle_payload(c, db, db.get(Field, c.field_id)) for c in cycles],
        "cost_records": [_plain(c) for c in costs],
        "revenue_records": [_plain(r) for r in revenues],
    }


@app.get("/api/farms/{farm_id}/export")
def export_farm(farm_id: str, entity: str = "all", format: str = "json",
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_farm_or_404(user, farm_id, db)
    farm = db.get(Farm, farm_id)
    data = _farm_export_rows(farm_id, db)
    if entity not in {"all", "fields", "activities", "soil", "irrigation", "harvests", "costs_revenue"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown export entity")
    if format not in {"json", "csv"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "format must be json or csv")

    if entity == "all" and format == "json":
        payload = {
            "export": "AGROVA farm bundle",
            "generated_at": _iso(utcnow()),
            "farm": {"id": farm.id, "name": farm.name, "region": farm.region, "country": farm.country},
            "data_provenance": "User-entered records; satellite/weather values carry their own source metadata.",
            "data": data,
        }
        return Response(
            content=json.dumps(payload, ensure_ascii=False, default=str),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="agrova-{farm_id}.json"'},
        )

    if entity == "harvests":
        rows = [{**r, "provenance": "USER_RECORDED"} for r in _harvest_rows(farm_id, db)]
        columns = exports.CSV_COLUMNS["harvests"]
    elif entity == "costs_revenue":
        rows = exports.costs_revenue_rows(data["cost_records"], data["revenue_records"])
        columns = exports.CSV_COLUMNS["costs_revenue"]
    else:
        mapping = {
            "fields": ("fields", exports.fields_rows(data["fields"])),
            "activities": ("activities", exports.activities_rows(data["activities"])),
            "soil": ("soil", exports.soil_rows(data["soil_observations"])),
            "irrigation": ("irrigation", exports.irrigation_rows(data["irrigation_records"])),
        }
        if entity not in mapping:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Entity requires JSON export")
        _, rows = mapping[entity]
        columns = exports.CSV_COLUMNS[entity]
    csv_text = exports.rows_to_csv(columns, rows)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="agrova-{farm_id}-{entity}.{format}"'},
    )


# ---------------------------------------------------------------------------
# Static frontend (production build) if present
# ---------------------------------------------------------------------------
_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _DIST.exists():
    from fastapi.staticfiles import StaticFiles

    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/")
    def _serve_index():
        return FileResponse(_DIST / "index.html")


    @app.get("/{full_path:path}")
    def _spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
        candidate = (_DIST / full_path).resolve()
        if candidate.is_file() and _DIST in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(_DIST / "index.html")


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)