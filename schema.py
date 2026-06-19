"""Pydantic models describing the data we extract from an offering memorandum."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class RentRollUnit(BaseModel):
    """A single unit (or unit-type row) from the rent roll."""

    unit_number: Optional[str] = Field(
        default=None, description="Unit identifier, e.g. '101' or 'A-2'."
    )
    unit_type: Optional[str] = Field(
        default=None, description="Floor plan / type, e.g. '2BR/1BA'."
    )
    asset_type: Optional[str] = Field(
        default=None, description="Asset type for this unit, e.g. 'residential' or 'retail'."
    )
    bedrooms: Optional[float] = Field(default=None, description="Number of bedrooms.")
    bathrooms: Optional[float] = Field(default=None, description="Number of bathrooms.")
    square_feet: Optional[float] = Field(
        default=None, description="Unit size in square feet."
    )
    base_rent: Optional[float] = Field(
        default=None, description="Base monthly rent before RUBS, in dollars."
    )
    current_rent: Optional[float] = Field(
        default=None, description="Current monthly rent in dollars."
    )
    rubs: Optional[float] = Field(
        default=None,
        description="Monthly utility reimbursement (RUBS) billed to the tenant, "
        "separate from base rent.",
    )
    market_rent: Optional[float] = Field(
        default=None, description="Market / pro-forma monthly rent in dollars."
    )
    lease_expiration: Optional[str] = Field(
        default=None, description="Lease end date."
    )
    tenant_name: Optional[str] = Field(
        default=None, description="Named tenant, where disclosed."
    )
    tenant_status: Optional[str] = Field(
        default=None,
        description="Regulatory status on NYC-style deals, e.g. 'FM', 'RS', 'RC'.",
    )
    occupied: Optional[bool] = Field(
        default=None, description="Whether the unit is currently occupied."
    )


class OperatingLineItem(BaseModel):
    """A single line item from the operating statement (income or expense)."""

    name: str = Field(description="Line item label, e.g. 'Gross Potential Rent'.")
    category: Optional[str] = Field(
        default=None,
        description="One of 'income', 'expense', or a subtotal label.",
    )
    annual_amount: Optional[float] = Field(
        default=None, description="Annual dollar amount."
    )


class OperatingStatement(BaseModel):
    """The property's operating statement / T-12 summary."""

    period: Optional[str] = Field(
        default=None, description="Reporting period, e.g. 'T-12 ending 2025-12'."
    )
    period_basis: Optional[str] = Field(
        default=None,
        description="Basis of the figures, e.g. 'T-12 actuals', 'Year One "
        "projection', or 'Year Two projection'.",
    )
    line_items: list[OperatingLineItem] = Field(default_factory=list)
    gross_potential_rent: Optional[float] = None
    loss_to_lease: Optional[float] = None
    vacancy_loss: Optional[float] = None
    bad_debt: Optional[float] = None
    total_rental_income: Optional[float] = None
    rubs_income: Optional[float] = None
    other_income: Optional[float] = None
    effective_gross_income: Optional[float] = None
    total_operating_expenses: Optional[float] = None
    net_operating_income: Optional[float] = None
    noi: Optional[float] = Field(
        default=None, description="Net operating income (alias for net_operating_income)."
    )
    debt_service: Optional[float] = None
    net_cash_flow: Optional[float] = None


class PropertyInfo(BaseModel):
    """Top-level identifying details for the property."""

    name: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    total_units: Optional[int] = None
    year_built: Optional[int] = None
    year_renovated: Optional[int] = None
    asking_price: Optional[float] = None
    price_per_unit: Optional[float] = None
    total_rentable_sf: Optional[float] = None
    cap_rate: Optional[float] = None


class OfferingMemorandum(BaseModel):
    """Full extraction result for one offering memorandum PDF."""

    property: PropertyInfo = Field(default_factory=PropertyInfo)
    rent_roll: list[RentRollUnit] = Field(default_factory=list)
    operating_statement: OperatingStatement = Field(default_factory=OperatingStatement)
