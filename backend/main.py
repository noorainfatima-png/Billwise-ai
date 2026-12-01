from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import Base, engine, get_db
from app.history import list_bill_records, save_bill_record
from app.ocr_service import scan_electricity_bill
from app.tariff_engine import (
    calculate_bill_breakdown,
    forecast_monthly_bill,
    get_slab_information,
)

Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="BillWise AI Backend",
    version="2.0.0",
    description="Electricity Bill Estimation and Prediction API"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_origin_regex=r"^http://192\.168\.\d+\.\d+:(5173|5174|3000)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------------------
# REQUEST AND RESPONSE MODELS
# -------------------------------

class BillEstimateRequest(BaseModel):
    units: float = Field(..., ge=0)
    connected_load_kw: float | None = Field(default=None, ge=0)


class BillForecastRequest(BaseModel):
    units_used_so_far: float = Field(..., ge=0)
    days_elapsed: int = Field(..., ge=1, le=31)
    billing_cycle_days: int = Field(default=30, ge=28, le=31)
    connected_load_kw: float | None = Field(default=None, ge=0)


class BillHistoryCreate(BaseModel):
    month_label: str = Field(..., min_length=1)
    units: float = Field(..., ge=0)


class BillHistoryItem(BaseModel):
    id: int
    month_label: str
    units: float
    energy_charges: float
    fixed_charges: float
    applicable_fees: float
    total_bill: float
    currency: str = "INR"


# -------------------------------
# FRONTEND BREAKDOWN FORMATTER
# -------------------------------

def _build_frontend_tariff_breakdown(
    units: float,
    connected_load_kw: float | None = None
) -> dict:

    breakdown = calculate_bill_breakdown(
        units,
        connected_load_kw
    )

    slab = get_slab_information(units)

    return {
        "units_kwh": round(units, 2),
        "energy_charges": breakdown["energy_charges"],
        "fixed_charges": breakdown["fixed_charges"],
        "customer_charges": breakdown["customer_charges"],
        "demand_charges": breakdown["demand_charges"],
        "duty_charges": 0.0,
        "electricity_duty": None,
        "fuel_adjustment": None,
        "applicable_fees": 0.0,
        "total_bill": breakdown["total_bill"],
        "estimate_is_partial": True,
        "current_slab_label": slab["current_slab_label"],
        "next_slab_threshold": slab["next_slab_threshold"],
        "units_to_next_slab": slab["units_to_next_slab"],
    }


# -------------------------------
# HOME AND HEALTH
# -------------------------------

@app.get("/")
def home():
    return {
        "message": "BillWise AI Backend is running",
        "version": "2.0.0"
    }


@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "service": "BillWise AI Backend"
    }


# -------------------------------
# BILL ESTIMATION
# -------------------------------

@app.post("/api/bill/estimate")
def estimate_bill(payload: BillEstimateRequest):

    try:
        breakdown = calculate_bill_breakdown(
            payload.units,
            payload.connected_load_kw
        )

        return {
            **breakdown,
            "estimated_bill": breakdown["total_bill"],
        }

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/calculate-bill")
def calculate_bill_for_frontend(payload: dict):

    try:
        units = float(payload.get("units_kwh", -1))

        connected_load = payload.get("connected_load_kw")

        if units < 0:
            raise ValueError("Units cannot be negative")

        return _build_frontend_tariff_breakdown(
            units,
            connected_load
        )

    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# -------------------------------
# BILL FORECAST
# -------------------------------

@app.post("/api/bill/forecast")
def forecast_bill(payload: BillForecastRequest):

    try:
        forecast = forecast_monthly_bill(
            units_used_so_far=payload.units_used_so_far,
            days_elapsed=payload.days_elapsed,
            billing_cycle_days=payload.billing_cycle_days,
            connected_load_kw=payload.connected_load_kw,
        )

        return {**forecast, "currency": "INR"}

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# -------------------------------
# OCR BILL SCANNER
# -------------------------------

@app.post("/api/scan-bill")
async def scan_bill(file: UploadFile = File(...)):
    allowed_extensions = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf"}
    filename = file.filename or ""
    extension = Path(filename).suffix.lower()

    if extension not in allowed_extensions:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file. Upload an image or PDF.",
        )

    try:
        file_bytes = await file.read()
        return scan_electricity_bill(file_bytes, filename)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to scan bill: {error}",
        )


# -------------------------------
# SAVE BILL HISTORY
# -------------------------------

@app.post(
    "/api/bill/history",
    response_model=BillHistoryItem
)
def create_bill_history(
    payload: BillHistoryCreate,
    db: Session = Depends(get_db)
):

    try:
        breakdown = calculate_bill_breakdown(payload.units)

        record = save_bill_record(
            db=db,
            month_label=payload.month_label,
            units=payload.units,
            energy_charges=breakdown["energy_charges"],
            fixed_charges=breakdown["fixed_charges"],
            applicable_fees=breakdown["applicable_fees"],
            total_bill=breakdown["total_bill"],
        )

        return BillHistoryItem(
            id=record.id,
            month_label=record.month_label,
            units=record.units,
            energy_charges=record.energy_charges,
            fixed_charges=record.fixed_charges,
            applicable_fees=record.applicable_fees,
            total_bill=record.total_bill,
        )

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# -------------------------------
# GET BILL HISTORY
# -------------------------------

@app.get(
    "/api/bill/history",
    response_model=list[BillHistoryItem]
)
def get_bill_history(
    limit: int = 20,
    db: Session = Depends(get_db)
):

    if not 1 <= limit <= 100:
        raise HTTPException(
            status_code=400,
            detail="Limit must be between 1 and 100"
        )

    records = list_bill_records(db=db, limit=limit)

    return [
        BillHistoryItem(
            id=r.id,
            month_label=r.month_label,
            units=r.units,
            energy_charges=r.energy_charges,
            fixed_charges=r.fixed_charges,
            applicable_fees=r.applicable_fees,
            total_bill=r.total_bill,
        )
        for r in records
    ]


# -------------------------------
# BILL PREDICTION
# -------------------------------

@app.post("/api/bill/predict")
def predict_bill_for_frontend(payload: dict):

    try:
        history = payload.get("history", [])
        appliances = payload.get("appliances", {})

        if not isinstance(history, list):
            raise ValueError("History must be a list")

        if not isinstance(appliances, dict):
            raise ValueError("Appliances must be an object")

        latest_kwh = (
            float(history[0].get("units_kwh", 374))
            if history else 374.0
        )

        recent_units = [
            float(item.get("units_kwh", latest_kwh))
            for item in history[:6]
            if isinstance(item, dict)
        ]

        if latest_kwh < 0 or any(u < 0 for u in recent_units):
            raise ValueError("Historical units cannot be negative")

        baseline_kwh = (
            sum(recent_units) / len(recent_units)
            if recent_units else latest_kwh
        )

        ac_tonnage = float(appliances.get("ac_tonnage", 1.5))
        ac_star_rating = float(appliances.get("ac_star_rating", 4))
        ac_hours = float(appliances.get("ac_hours_per_day", 6))
        ac_temp = float(appliances.get("ac_temp_celsius", 23))
        heater_minutes = float(
            appliances.get("water_heater_mins_per_day", 25)
        )
        fridge_litres = float(appliances.get("fridge_litres", 260))
        washer_loads = float(
            appliances.get("washing_machine_loads_per_week", 4)
        )
        fans_hours = float(
            appliances.get("fans_lights_hours_per_day", 8)
        )

        if not 16 <= ac_temp <= 30:
            raise ValueError("Invalid AC temperature")

        if any(not 0 <= value <= 24 for value in [ac_hours, fans_hours]):
            raise ValueError("Invalid appliance operating hours")

        if any(value < 0 for value in [
            ac_tonnage,
            ac_star_rating,
            heater_minutes,
            fridge_litres,
            washer_loads
        ]):
            raise ValueError("Appliance values cannot be negative")

        star_factor = max(0.75, 1.25 - ac_star_rating * 0.08)

        temp_factor = 1.0 + max(
            0.0, (24 - ac_temp) * 0.06
        )

        ac_delta = (
            (ac_hours - 6) * 30 *
            (ac_tonnage * 1.1) *
            star_factor * temp_factor
        )

        heater_delta = (
            ((heater_minutes - 25) / 60) * 30 * 2
        )

        fridge_delta = (
            ((fridge_litres - 260) / 100) * 12
        )

        washer_delta = (washer_loads - 4) * 4.2

        fans_delta = (fans_hours - 8) * 30 * 0.18

        predicted_kwh = round(
            max(
                30,
                baseline_kwh + ac_delta + heater_delta +
                fridge_delta + washer_delta + fans_delta
            ),
            1
        )

        tariff = _build_frontend_tariff_breakdown(predicted_kwh)

        predicted_bill = tariff["total_bill"]

        slab = get_slab_information(predicted_kwh)

        slab_warning = (
            slab["units_to_next_slab"] is not None
            and slab["units_to_next_slab"] <= 30
        )

        recommendations = []

        def add_recommendation(
            recommendation_id,
            title,
            action,
            saved_kwh
        ):
            new_bill = calculate_bill_breakdown(
                max(0, predicted_kwh - saved_kwh)
            )["total_bill"]

            recommendations.append({
                "id": recommendation_id,
                "title": title,
                "action": action,
                "kwh_saved": saved_kwh,
                "rupees_saved": round(
                    max(0, predicted_bill - new_bill), 2
                ),
            })

        if ac_temp < 24 and ac_hours > 0:
            saved = round(ac_hours * 30 * ac_tonnage * 0.12, 1)

            add_recommendation(
                "rec-ac-temp",
                "Raise AC temperature to 24°C",
                "Increase AC thermostat to 24°C.",
                saved
            )

        if ac_hours > 5:
            saved = round(
                30 * (ac_tonnage * 1.1) * star_factor, 1
            )

            add_recommendation(
                "rec-ac-hours",
                "Reduce daily AC usage by one hour",
                "Use timer mode or pair AC with a ceiling fan.",
                saved
            )

        if heater_minutes > 15:
            saved = round(10 / 60 * 30 * 2, 1)

            add_recommendation(
                "rec-heater",
                "Reduce water heater runtime",
                "Switch off the heater after use.",
                saved
            )

        return {
            "predicted_kwh": predicted_kwh,
            "predicted_bill": predicted_bill,
            "confidence_range": {
                "lower": round(predicted_kwh * 0.92, 1),
                "upper": round(predicted_kwh * 1.08, 1),
            },
            "slab_warning": slab_warning,
            "slab_warning_message": (
                f"Within {slab['units_to_next_slab']} units "
                f"of the {slab['next_slab_threshold']} unit threshold."
                if slab_warning else None
            ),
            "savings_recommendations": recommendations,
            "tariff_breakdown": tariff,
        }

    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))