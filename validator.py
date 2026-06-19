"""Validation engine for extracted OfferingMemorandum data.

Each check returns a CheckResult carrying a status (pass / warn / fail / skip),
a human-readable message, and the underlying numbers it used — so an analyst can
see exactly how each verdict was reached. ``validate`` runs every check and
returns a ``ValidationReport`` whose overall status is the worst of its checks.

A check returns SKIP (rather than pass/fail) when the inputs it needs are
missing, so "couldn't verify" is never silently reported as "passed".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from schema import OfferingMemorandum

# Money recompute tolerances, relative to the stated figure. A few dollars of
# rounding is normal in OMs; a couple percent is suspect; beyond that is wrong.
MONEY_PASS_REL = 0.005   # within 0.5% (or $1) is a clean tie
MONEY_WARN_REL = 0.02    # within 2% warns; beyond that fails
MONEY_ABS_FLOOR = 1.0    # always tolerate $1 of rounding noise

# Operating expense ratio sanity band (OpEx / EGI).
EXPENSE_RATIO_LOW = 0.30
EXPENSE_RATIO_HIGH = 0.60

# Above this rental-income-tie gap, treat the mismatch as a likely methodology
# difference (market vs in-place rents) to investigate, not a hard data error.
RENTAL_INCOME_TIE_INVESTIGATE_REL = 0.10

# Management fee tolerances, relative to the expected fee (pct * EGI).
MGMT_FEE_PASS_REL = 0.10
MGMT_FEE_WARN_REL = 0.25

# Rent-roll-to-GPR tie tolerance. Loose, because OMs sometimes build GPR off
# market rent rather than in-place base rent.
RENT_ROLL_GPR_REL = 0.05

# Operating expense per unit sanity bands for multifamily.
EXPENSE_PER_UNIT_WARN_LOW = 3_000.0
EXPENSE_PER_UNIT_WARN_HIGH = 20_000.0
EXPENSE_PER_UNIT_FAIL_LOW = 1_500.0

_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


class Status(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"  # inputs missing; check could not be run


@dataclass
class CheckResult:
    name: str
    status: Status
    message: str
    values: "dict[str, float | int | None]" = field(default_factory=dict)


@dataclass
class ValidationReport:
    checks: "list[CheckResult]" = field(default_factory=list)

    @property
    def status(self) -> Status:
        """Worst status across all checks (FAIL > WARN > PASS).

        If every check skipped, the extraction is wholly unverified, so the
        overall status is SKIP rather than PASS — it should never look green.
        """
        statuses = {c.status for c in self.checks}
        if Status.FAIL in statuses:
            return Status.FAIL
        if Status.WARN in statuses:
            return Status.WARN
        if statuses == {Status.SKIP}:
            return Status.SKIP
        return Status.PASS

    def __iter__(self):
        return iter(self.checks)


def validate(om: OfferingMemorandum) -> ValidationReport:
    """Run every check and return a structured report."""
    return ValidationReport(
        checks=[
            _check_unit_count(om),
            _check_noi_recompute(om),
            _check_egi_recompute(om),
            _check_rental_income_tie(om),
            _check_expense_ratio(om),
            _check_management_fee(om),
            _check_rent_roll_gpr_tie(om),
            _check_expense_per_unit_sanity(om),
        ]
    )


def _money_status(expected: float, stated: float) -> Status:
    """Grade how close a recomputed figure is to the stated one."""
    diff = abs(expected - stated)
    tol_pass = max(MONEY_ABS_FLOOR, MONEY_PASS_REL * abs(stated))
    tol_warn = max(MONEY_ABS_FLOOR, MONEY_WARN_REL * abs(stated))
    if diff <= tol_pass:
        return Status.PASS
    if diff <= tol_warn:
        return Status.WARN
    return Status.FAIL


def _check_unit_count(om: OfferingMemorandum) -> CheckResult:
    """Stated total_units must equal the number of rent roll rows."""
    name = "unit_count_tie"
    stated = om.property.total_units
    actual = len(om.rent_roll)
    values: "dict[str, float | int | None]" = {
        "stated_total_units": stated,
        "rent_roll_rows": actual,
    }
    if stated is None:
        return CheckResult(name, Status.SKIP,
            "Property total_units not stated; cannot compare to rent roll.", values)
    if actual == 0:
        return CheckResult(name, Status.SKIP,
            "Rent roll is empty; cannot compare to stated unit count.", values)
    if stated == actual:
        return CheckResult(name, Status.PASS,
            f"Stated unit count ({stated}) matches rent roll rows ({actual}).", values)
    return CheckResult(name, Status.FAIL,
        f"Stated unit count ({stated}) does not match rent roll rows ({actual}).", values)


def _check_noi_recompute(om: OfferingMemorandum) -> CheckResult:
    """EGI minus total operating expenses must equal the stated NOI."""
    name = "noi_recompute"
    s = om.operating_statement
    egi = s.effective_gross_income
    opex = s.total_operating_expenses
    stated_noi = s.net_operating_income if s.net_operating_income is not None else s.noi
    values: "dict[str, float | int | None]" = {
        "effective_gross_income": egi,
        "total_operating_expenses": opex,
        "stated_noi": stated_noi,
    }
    if egi is None or opex is None or stated_noi is None:
        return CheckResult(name, Status.SKIP,
            "Need EGI, total operating expenses, and stated NOI to recompute.", values)
    computed = egi - opex
    values["computed_noi"] = computed
    values["difference"] = computed - stated_noi
    return CheckResult(name, _money_status(computed, stated_noi),
        f"EGI - OpEx = {computed:,.0f}; stated NOI = {stated_noi:,.0f} "
        f"(diff {computed - stated_noi:,.0f}).", values)


def _check_egi_recompute(om: OfferingMemorandum) -> CheckResult:
    """Recompute EGI from its components and compare to the stated figure.

    Two formulas, depending on what the statement reports:
      * Default (from gross): EGI = GPR - loss_to_lease - vacancy_loss
                                       - bad_debt + rubs_income + other_income.
      * Fallback (already-netted): if total_rental_income is present — i.e. the
        OM nets vacancy/loss into a rental income line before EGI, like the
        Everett deal — EGI = total_rental_income + rubs_income + other_income.

    The fallback takes precedence when total_rental_income is available, since
    that figure already reflects the deductions. Missing components are treated
    as 0 and reported in ``values`` so the basis is visible.
    """
    name = "egi_recompute"
    s = om.operating_statement
    stated_egi = s.effective_gross_income
    gpr = s.gross_potential_rent
    tri = s.total_rental_income
    values: "dict[str, float | int | None]" = {
        "stated_egi": stated_egi,
        "gross_potential_rent": gpr,
        "total_rental_income": tri,
        "loss_to_lease": s.loss_to_lease,
        "vacancy_loss": s.vacancy_loss,
        "bad_debt": s.bad_debt,
        "rubs_income": s.rubs_income,
        "other_income": s.other_income,
    }
    if stated_egi is None:
        return CheckResult(name, Status.SKIP,
            "Effective gross income not stated; nothing to verify against.", values)
    if tri is not None:
        basis = "total_rental_income (vacancy already netted)"
        computed = tri + (s.rubs_income or 0.0) + (s.other_income or 0.0)
    elif gpr is not None:
        basis = "gross potential rent less deductions"
        computed = (
            gpr
            - (s.loss_to_lease or 0.0)
            - (s.vacancy_loss or 0.0)
            - (s.bad_debt or 0.0)
            + (s.rubs_income or 0.0)
            + (s.other_income or 0.0)
        )
    else:
        return CheckResult(name, Status.SKIP,
            "Neither total rental income nor gross potential rent stated; "
            "cannot recompute EGI.", values)
    values["computed_egi"] = computed
    values["difference"] = computed - stated_egi
    return CheckResult(name, _money_status(computed, stated_egi),
        f"Recomputed EGI = {computed:,.0f} (from {basis}); "
        f"stated EGI = {stated_egi:,.0f} (diff {computed - stated_egi:,.0f}).", values)


def _check_rental_income_tie(om: OfferingMemorandum) -> CheckResult:
    """Verify the netting step: GPR - loss - vacancy - bad_debt == total_rental_income.

    This catches errors between gross potential rent and the netted rental income
    line itself — the step the EGI recompute's fallback otherwise trusts blindly.
    Within 10% it uses the same money tolerance as the NOI check. Beyond 10% the
    gap is more likely a methodology difference (broker built GPR off market
    rents rather than in-place rents) than a data error, so it downgrades to WARN
    with a note telling the analyst to investigate rather than reject the data.
    SKIP if either side is absent.
    """
    name = "rental_income_tie"
    s = om.operating_statement
    gpr = s.gross_potential_rent
    tri = s.total_rental_income
    values: "dict[str, float | int | None]" = {
        "gross_potential_rent": gpr,
        "loss_to_lease": s.loss_to_lease,
        "vacancy_loss": s.vacancy_loss,
        "bad_debt": s.bad_debt,
        "total_rental_income": tri,
    }
    if gpr is None or tri is None:
        return CheckResult(name, Status.SKIP,
            "Need both gross potential rent and total rental income to verify "
            "the netting step.", values)
    computed = (
        gpr
        - (s.loss_to_lease or 0.0)
        - (s.vacancy_loss or 0.0)
        - (s.bad_debt or 0.0)
    )
    values["computed_rental_income"] = computed
    values["difference"] = computed - tri
    diff_rel = abs(computed - tri) / max(abs(tri), 1.0)
    message = (
        f"GPR less deductions = {computed:,.0f}; stated total rental income = "
        f"{tri:,.0f} (diff {computed - tri:,.0f})."
    )
    if diff_rel > RENTAL_INCOME_TIE_INVESTIGATE_REL:
        message += (
            f" Gap is {diff_rel:.1%} — this may indicate the broker used market "
            "rents as GPR rather than in-place rents; investigate before treating "
            "it as a data error."
        )
        return CheckResult(name, Status.WARN, message, values)
    return CheckResult(name, _money_status(computed, tri), message, values)


def _check_expense_ratio(om: OfferingMemorandum) -> CheckResult:
    """OpEx / EGI should land in a plausible 30-60% band for multifamily."""
    name = "expense_ratio"
    s = om.operating_statement
    egi = s.effective_gross_income
    opex = s.total_operating_expenses
    values: "dict[str, float | int | None]" = {
        "total_operating_expenses": opex,
        "effective_gross_income": egi,
        "expense_ratio": None,
    }
    if egi is None or opex is None:
        return CheckResult(name, Status.SKIP,
            "Need EGI and total operating expenses to compute the expense ratio.", values)
    if egi == 0:
        return CheckResult(name, Status.SKIP,
            "EGI is zero; expense ratio is undefined.", values)
    ratio = opex / egi
    values["expense_ratio"] = ratio
    if EXPENSE_RATIO_LOW <= ratio <= EXPENSE_RATIO_HIGH:
        return CheckResult(name, Status.PASS,
            f"Expense ratio {ratio:.1%} is within the {EXPENSE_RATIO_LOW:.0%}-"
            f"{EXPENSE_RATIO_HIGH:.0%} band.", values)
    return CheckResult(name, Status.WARN,
        f"Expense ratio {ratio:.1%} is outside the {EXPENSE_RATIO_LOW:.0%}-"
        f"{EXPENSE_RATIO_HIGH:.0%} band.", values)


def _check_management_fee(om: OfferingMemorandum) -> CheckResult:
    """A stated management fee should approximate its stated percentage of EGI."""
    name = "management_fee"
    s = om.operating_statement
    egi = s.effective_gross_income
    item = _find_line_item(om, "management", "mngmt", "mgmt")
    stated_fee = item.annual_amount if item else None
    pct = _parse_percent(item.name) if item else None
    if pct is None and item is not None:
        pct = _parse_percent(item.category or "")
    values: "dict[str, float | int | None]" = {
        "effective_gross_income": egi,
        "stated_fee": stated_fee,
        "stated_pct": pct,
    }
    if item is None or stated_fee is None:
        return CheckResult(name, Status.SKIP,
            "No management fee line item with an amount found.", values)
    if pct is None:
        return CheckResult(name, Status.SKIP,
            "Management fee has no stated percentage to check against.", values)
    if egi is None:
        return CheckResult(name, Status.SKIP,
            "EGI not stated; cannot verify management fee against a percentage.", values)
    expected = pct * egi
    values["expected_fee"] = expected
    values["difference"] = stated_fee - expected
    diff = abs(stated_fee - expected)
    if diff <= max(MONEY_ABS_FLOOR, MGMT_FEE_PASS_REL * expected):
        status = Status.PASS
    elif diff <= MGMT_FEE_WARN_REL * expected:
        status = Status.WARN
    else:
        status = Status.FAIL
    return CheckResult(name, status,
        f"Stated fee {stated_fee:,.0f} vs {pct:.2%} x EGI = {expected:,.0f} "
        f"(diff {stated_fee - expected:,.0f}).", values)


def _check_rent_roll_gpr_tie(om: OfferingMemorandum) -> CheckResult:
    """Sum of unit base rents x 12 should tie to stated gross potential rent.

    This catches the most common broker manipulation — a GPR that doesn't
    reconcile to the actual rent roll. Each unit contributes its base_rent, or
    current_rent when base_rent is null, so units where the model populated
    either field still count. Tolerance is deliberately loose (5%) because OMs
    sometimes build GPR off market rent rather than in-place rent. SKIP if no
    unit carries a usable rent or GPR is null.
    """
    name = "rent_roll_gpr_tie"
    gpr = om.operating_statement.gross_potential_rent
    rents: "list[float]" = []
    used_base = 0
    used_current = 0
    for u in om.rent_roll:
        if u.base_rent is not None:
            rents.append(u.base_rent)
            used_base += 1
        elif u.current_rent is not None:
            rents.append(u.current_rent)
            used_current += 1
    annualized = sum(rents) * 12 if rents else None
    values: "dict[str, float | int | None]" = {
        "units_using_base_rent": used_base,
        "units_using_current_rent_fallback": used_current,
        "monthly_rent_sum": sum(rents) if rents else None,
        "annualized_rent": annualized,
        "stated_gpr": gpr,
    }
    if not rents:
        return CheckResult(name, Status.SKIP,
            "No unit base or current rents in the rent roll; cannot tie to GPR.", values)
    if gpr is None:
        return CheckResult(name, Status.SKIP,
            "Gross potential rent not stated; nothing to tie the rent roll to.", values)
    values["difference"] = annualized - gpr
    diff_rel = abs(annualized - gpr) / max(abs(gpr), 1.0)
    status = Status.PASS if diff_rel <= RENT_ROLL_GPR_REL else Status.WARN
    return CheckResult(name, status,
        f"Annualized rent = {annualized:,.0f} ({used_base} base, "
        f"{used_current} current-rent fallback); stated GPR = {gpr:,.0f} "
        f"({diff_rel:.1%} apart).", values)


def _check_expense_per_unit_sanity(om: OfferingMemorandum) -> CheckResult:
    """Total operating expenses per unit should fall in a plausible band.

    Catches OCR digit errors and unit-of-measure slips that the recompute
    checks miss. WARN outside $3,000-$20,000/unit; FAIL below $1,500/unit.
    SKIP if total operating expenses or total units is null.
    """
    name = "expense_per_unit_sanity"
    opex = om.operating_statement.total_operating_expenses
    units = om.property.total_units
    values: "dict[str, float | int | None]" = {
        "total_operating_expenses": opex,
        "total_units": units,
        "expense_per_unit": None,
    }
    if opex is None or units is None:
        return CheckResult(name, Status.SKIP,
            "Need total operating expenses and total units to compute per-unit "
            "expense.", values)
    if units == 0:
        return CheckResult(name, Status.SKIP,
            "Total units is zero; per-unit expense is undefined.", values)
    per_unit = opex / units
    values["expense_per_unit"] = per_unit
    if per_unit < EXPENSE_PER_UNIT_FAIL_LOW:
        status = Status.FAIL
    elif per_unit < EXPENSE_PER_UNIT_WARN_LOW or per_unit > EXPENSE_PER_UNIT_WARN_HIGH:
        status = Status.WARN
    else:
        status = Status.PASS
    return CheckResult(name, status,
        f"Operating expense per unit = {per_unit:,.0f} "
        f"(plausible band {EXPENSE_PER_UNIT_WARN_LOW:,.0f}-"
        f"{EXPENSE_PER_UNIT_WARN_HIGH:,.0f}).", values)


def _find_line_item(om: OfferingMemorandum, *keywords: str):
    """Return the first line item whose name contains any of ``keywords``.

    ``mgmt`` also matches abbreviations like ``mgmt fee``.
    """
    needles = [k.lower() for k in keywords]
    for item in om.operating_statement.line_items:
        name = (item.name or "").lower()
        if any(needle in name for needle in needles):
            return item
    return None


def _parse_percent(text: str) -> "float | None":
    """Extract a percentage like '3.0%' from text, returned as a fraction."""
    match = _PERCENT_RE.search(text or "")
    return float(match.group(1)) / 100.0 if match else None
