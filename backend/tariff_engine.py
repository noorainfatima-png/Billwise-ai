
"""
BillWise AI - Telangana Domestic Tariff Engine
FY 2026-27

Energy charges are calculated using progressive slabs.
Customer charges and demand charges are separate.
Unknown electricity duty and FSA are not fabricated.
"""

from math import isfinite


def validate_units(units: float) -> float:
    units = float(units)

    if not isfinite(units) or units < 0:
        raise ValueError("Units must be a valid non-negative number")

    return units


def calculate_bill(units: float) -> float:
    """Calculate progressive energy charges."""

    units = validate_units(units)

    if units <= 100:
        slabs = [
            (50, 1.95),
            (50, 3.10),
        ]

    elif units <= 200:
        slabs = [
            (100, 3.40),
            (100, 4.80),
        ]

    else:
        slabs = [
            (200, 5.10),
            (100, 7.70),
            (100, 9.00),
            (400, 9.50),
            (float("inf"), 10.00),
        ]

    remaining = units
    total = 0.0

    for capacity, rate in slabs:
        if remaining <= 0:
            break

        consumed = min(remaining, capacity)
        total += consumed * rate
        remaining -= consumed

    return round(total, 2)


def calculate_customer_charge(units: float) -> float:
    """Calculate customer charge."""

    units = validate_units(units)

    if units <= 50:
        return 40.0
    elif units <= 100:
        return 70.0
    elif units <= 200:
        return 90.0
    elif units <= 300:
        return 100.0
    elif units <= 400:
        return 120.0
    elif units <= 800:
        return 140.0
    else:
        return 160.0


def calculate_demand_charge(
    units: float,
    connected_load_kw: float | None = None
) -> float | None:

    units = validate_units(units)

    if connected_load_kw is None:
        return None

    load = float(connected_load_kw)

    if not isfinite(load) or load < 0:
        raise ValueError("Connected load must be non-negative")

    rate = 50.0 if units > 800 else 10.0

    return round(load * rate, 2)


def calculate_bill_breakdown(
    units: float,
    connected_load_kw: float | None = None
) -> dict:

    units = validate_units(units)

    energy = calculate_bill(units)
    customer = calculate_customer_charge(units)

    demand = calculate_demand_charge(
        units,
        connected_load_kw
    )

    known_demand = demand if demand is not None else 0.0

    fixed_charges = round(customer + known_demand, 2)

    subtotal = round(energy + fixed_charges, 2)

    return {
        "units": round(units, 2),
        "energy_charges": energy,
        "customer_charges": customer,
        "demand_charges": demand,
        "fixed_charges": fixed_charges,
        "electricity_duty": None,
        "fuel_adjustment": None,
        "applicable_fees": 0.0,
        "known_subtotal": subtotal,
        "total_bill": subtotal,
        "estimate_is_partial": True,
        "currency": "INR",
    }


def get_slab_information(units: float) -> dict:

    units = validate_units(units)

    if units <= 100:
        label, threshold = "0-100 units", 100
    elif units <= 200:
        label, threshold = "101-200 units", 200
    elif units <= 300:
        label, threshold = "201-300 units", 300
    elif units <= 400:
        label, threshold = "301-400 units", 400
    elif units <= 800:
        label, threshold = "401-800 units", 800
    else:
        label, threshold = "Above 800 units", None

    return {
        "current_slab_label": label,
        "next_slab_threshold": threshold,
        "units_to_next_slab": (
            round(threshold - units, 1)
            if threshold is not None else None
        ),
    }


def forecast_monthly_bill(
    units_used_so_far: float,
    days_elapsed: int,
    billing_cycle_days: int = 30,
    connected_load_kw: float | None = None
) -> dict:

    units_used_so_far = validate_units(units_used_so_far)

    if not 28 <= billing_cycle_days <= 31:
        raise ValueError("Billing cycle must be between 28 and 31 days")

    if not 1 <= days_elapsed <= billing_cycle_days:
        raise ValueError("Invalid days elapsed")

    daily_average = round(
        units_used_so_far / days_elapsed, 2
    )

    projected_units = round(
        daily_average * billing_cycle_days, 2
    )

    current = calculate_bill_breakdown(
        units_used_so_far, connected_load_kw
    )

    projected = calculate_bill_breakdown(
        projected_units, connected_load_kw
    )

    slab = get_slab_information(projected_units)

    return {
        "units_used_so_far": units_used_so_far,
        "days_elapsed": days_elapsed,
        "billing_cycle_days": billing_cycle_days,
        "daily_average_units": daily_average,
        "projected_units": projected_units,
        "current_bill_so_far": current["total_bill"],
        "projected_total_bill": projected["total_bill"],
        "projected_breakdown": projected,
        "slab_alert": (
            f"Projected consumption falls in "
            f"{slab['current_slab_label']} category."
        ),
        "estimate_is_partial": True,
    }
