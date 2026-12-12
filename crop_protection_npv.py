#!/usr/bin/env python3
"""
Discounted cash-flow model of a single new crop-protection active ingredient.

Solves for the peak annual sales a new conventional active ingredient needs to
clear a stated required return, using the functional cost structure from the
AgbioInvestor / CropLife International survey (May 2026: $307m and 11.4 years
for the 2020-2023 launch cohort across BASF, Bayer, Corteva, FMC and Syngenta).

Usage:
    python3 crop_protection_npv.py

Writes results to crop_protection_npv_model_results.json.

KEY INPUTS AND ASSUMPTIONS
--------------------------
- Pre-launch R&D ($307m over an 11.4-year, 5-phase schedule): carries the
  survey's functional totals — research $133m (biology $46m, chemistry $75m,
  tox/env $12m), development $138m (chemistry $32m, field trials $59m,
  toxicology $23m, environmental chemistry $24m) and registration $35m.
  Phase proportions follow the 11-year template scaled proportionally to
  11.4 years so the modelled clock matches the 2020-23 survey average.
- Post-launch cash ($76m, model assumption): $25m launch marketing (year 0,
  expensed), $30m manufacturing scale-up (year 0, depreciated straight-line
  over 5 years; also tested at $0m because the survey's development bucket
  includes a $23.3m scale-up item), and $21m stewardship (years 0-3, expensed).
  Total programme cash is $383m.
- Revenue trajectory: 5-year linear ramp (20% to 84% of peak), 4-year plateau
  at 100%, then 15 percentage points of peak lost per year over a 15-year
  commercial life (with alternative trajectory shapes tested in main()).
- Operating contribution & tax: 40% at peak before R&D amortisation (58% gross
  margin less 18% SG&A); 21% tax on EBIT with net operating loss carry-forward
  (plus a multinational group-tax-shield and immediate-R&D-expensing test).
- Discount rates: 7.5%-10.5% after-tax cost-of-capital range (8.5% and 9.0%
  highlighted), 13.5% legacy scenario rate, and 15.0% corporate IRR hurdle.

REVISION HISTORY
----------------
Corrections from the initial spreadsheet version (full details in README.md):
- Commercial loop fixed to `life` years (was `life + 1`); phase starts indexed
  from t=0 with ceiling horizon buckets so no pre-launch spend is truncated.
- Pre-launch phase budgets sum to the $307m amortised cost (enforced by
  self-check, along with the zero-tax capitalised-vs-expensed cash identity).
- Tax applied to EBIT after R&D amortisation, scale-up depreciation, launch
  marketing and stewardship, with loss carry-forward; probability-of-success
  scalar removed because the $307m survey cost already embeds technical
  attrition.
- Regulatory counterfactuals in regulation_test.py use phase-specific
  registration removal, fixed post-launch costs, and continuous-time calendar
  scaling.
"""
from __future__ import annotations

import json
import os

# --------------------------------------------------------------- constants

DEV_YEARS = 11.4        # pre-launch development period (t=0 to t=11.4, survey average)
SURVEY_TOTAL = 306.0    # sum of the survey's rounded function components ($m)

# Post-launch cost lines ($m), held fixed across counterfactuals.
LAUNCH_MARKETING = 25.0     # commercial year 0, expensed
SCALEUP = 30.0              # commercial year 0, depreciated over SCALEUP_LIFE
SCALEUP_LIFE = 5
STEWARD = 21.0              # spread evenly over first STEWARD_YEARS years
STEWARD_YEARS = 4

# Pre-launch phases: (start_year, duration_years, cost_$m), scaled
# proportionally from the 11-year phase template to the 11.4-year survey clock.
_TIME_SCALE_11_4 = DEV_YEARS / 11.0
PHASES = [
    (0.0 * _TIME_SCALE_11_4, 2.5 * _TIME_SCALE_11_4, 46.0),   # Discovery & biological screening   (research: biology)
    (2.5 * _TIME_SCALE_11_4, 2.5 * _TIME_SCALE_11_4, 87.0),   # Lead optimisation & research chem  (research: chem + tox/env)
    (5.0 * _TIME_SCALE_11_4, 2.0 * _TIME_SCALE_11_4, 56.0),   # Early development & env chemistry   (development: chem + env)
    (7.0 * _TIME_SCALE_11_4, 2.5 * _TIME_SCALE_11_4, 82.0),   # Field trials & toxicology          (development: trials + tox)
    (9.5 * _TIME_SCALE_11_4, 1.5 * _TIME_SCALE_11_4, 35.0),   # Registration                      (registration)
]
REGISTRATION_PHASE_INDEX = 4
LEAD_1995 = 8.3         # 1995 survey benchmark lead time (years)
DEV_COST_1995 = 152.0   # 1995 survey benchmark nominal development cost ($m)
# US BLS CPI-U annual averages (1982-84 = 100): 1995 = 152.4, 2023 = 304.702.
CPI_U_1995 = 152.4
CPI_U_2023 = 304.702
# US BEA GDP Implicit Price Deflator (FRED GDPDEF, 2017 = 100):
GDP_DEF_1995 = 66.937
GDP_DEF_2023 = 122.443
# US BEA Private Fixed Investment in R&D Chain-Type Price Index
# (NIPA Table 5.6.4, FRED Y006RG3A086NBEA, 2017 = 100):
RD_INDEX_1995 = 67.471
RD_INDEX_2023 = 117.075

TAX = 0.21
HURDLE_IRR = 0.15
BASE_DISCOUNT = 0.135

# Trade working capital / revenue from FY2025 Form 10-K filings:
#   Corteva: (AR $4,881m + Inv $5,667m - AP $4,398m) / Rev $17,401m = 35.3%
#   FMC:     (AR $2,062m + Inv $1,220m - AP $771m)   / Rev $3,467m  = 72.4%
CORTEVA_WC = 0.353
FMC_WC = 0.724


def penetration(c: int, plateau_years: int = 4, ramp_years: int = 5,
                erosion_rate: float = 0.15) -> float:
    """Commercial-year penetration factor: linear ramp from 0.20 across
    `ramp_years`, `plateau_years` at 1.00, then `erosion_rate` lost per year."""
    if c < ramp_years:
        return 0.20 + (0.80 / ramp_years) * c
    peak_end = ramp_years + plateau_years - 1
    if c <= peak_end:
        return 1.00
    return max(0.0, 1.0 - erosion_rate * (c - peak_end))


PENETRATION = [penetration(c) for c in range(16)]


# ------------------------------------------------------------------- costs

def scaled_phase_costs(total: float) -> list[float]:
    """Phase costs scaled proportionally to sum to `total`."""
    scale = total / sum(c for _, _, c in PHASES)
    return [c * scale for _, _, c in PHASES]


def phase_costs_without_registration(total: float) -> list[float]:
    """Phase costs scaled to `total` with the registration phase zeroed out."""
    costs = scaled_phase_costs(total)
    costs[REGISTRATION_PHASE_INDEX] = 0.0
    return costs


def pre_launch_pairs(costs: list[float],
                     time_scale: float = 1.0,
                     phases: list[tuple[float, float, float]] | None = None
                     ) -> list[tuple[float, float]]:
    """Allocate phase costs into annual calendar buckets as (year, amount)
    pairs, supporting continuous-time calendar compression via `time_scale`."""
    active = PHASES if phases is None else phases
    horizon = max(s + d for s, d, _ in active) * time_scale
    buckets = int(-(-horizon // 1))          # ceiling, so the tail is kept
    sched = [0.0] * buckets
    for (start, dur, _), cost in zip(active, costs):
        s0 = start * time_scale
        d0 = dur * time_scale
        for b in range(buckets):
            lo, hi = float(b), float(b + 1)
            overlap = max(0.0, min(s0 + d0, hi) - max(s0, lo))
            if overlap > 0:
                sched[b] += cost * (overlap / d0)
    return [(float(b), sched[b]) for b in range(buckets) if sched[b] > 0]


# ------------------------------------------------------------------ cashflow

def cashflow_pairs(peak_sales: float, dev_cost: float, ebit_margin: float,
                   tax: float, life: int, working_capital: float = 0.0,
                   tax_shield: bool = False, expense_rd: bool = False,
                   phase_costs: list[float] | None = None,
                   time_scale: float = 1.0,
                   launch_offset: float | None = None,
                   scaleup: float = SCALEUP,
                   launch_marketing: float = LAUNCH_MARKETING,
                   steward: float = STEWARD,
                   nol_carryforward: bool = True,
                   plateau_years: int = 4,
                   ramp_years: int = 5,
                   erosion_rate: float = 0.15,
                   phases: list[tuple[float, float, float]] | None = None,
                   midlife_cutoff_year: int | None = None,
                   midlife_revenue_haircut: float = 0.0
                   ) -> list[tuple[float, float]]:
    """Year-by-year unlevered free cash flow as (time_in_years, amount_$m)
    pairs. `ebit_margin` is operating contribution before R&D amortisation."""
    if phase_costs is None:
        phase_costs = scaled_phase_costs(dev_cost)
    amortisation = 0.0 if expense_rd else dev_cost / life

    pre: list[tuple[float, float]] = []
    for t, amt in pre_launch_pairs(phase_costs, time_scale, phases):
        cf = -amt
        if tax_shield and expense_rd:
            cf += amt * tax
        pre.append((t, cf))

    launch_t = (DEV_YEARS * time_scale) if launch_offset is None else launch_offset

    commercial: list[tuple[float, float]] = []
    prev_wc = 0.0
    nol = 0.0
    for c in range(life):
        rev_mult = (1.0 - midlife_revenue_haircut
                    if (midlife_cutoff_year is not None and c >= midlife_cutoff_year)
                    else 1.0)
        revenue = peak_sales * penetration(c, plateau_years, ramp_years,
                                           erosion_rate) * rev_mult
        depreciation = scaleup / SCALEUP_LIFE if c < SCALEUP_LIFE else 0.0
        marketing = launch_marketing if c == 0 else 0.0
        stewardship = steward / STEWARD_YEARS if c < STEWARD_YEARS else 0.0

        ebit = (revenue * ebit_margin - amortisation - depreciation
                - marketing - stewardship)

        if tax_shield:
            # Losses usable immediately against group profits.
            taxable = ebit
        elif nol_carryforward:
            # Losses carried forward and offset against later profits.
            if ebit < 0:
                nol += -ebit
                taxable = 0.0
            else:
                used = min(nol, ebit)
                nol -= used
                taxable = ebit - used
        else:
            # No carry-forward: a loss year shelters no tax, and the loss is
            # never used again.
            taxable = max(0.0, ebit)
        tax_paid = taxable * tax

        nopat = ebit - tax_paid
        fcf = nopat + amortisation + depreciation   # both are non-cash

        if c == 0:
            fcf -= scaleup                     # cash out of scale-up
        if working_capital:
            wc = working_capital * revenue
            fcf -= (wc - prev_wc)              # investment in working capital
            if c == life - 1:
                fcf += wc                     # released at end of life
            prev_wc = wc
        commercial.append((launch_t + c, fcf))

    return pre + commercial


def cashflows(peak_sales: float, dev_cost: float, ebit_margin: float,
              tax: float, life: int, **kwargs) -> list[float]:
    """Cash flows as a plain list, for the integer-timed base case."""
    return [cf for _, cf in cashflow_pairs(peak_sales, dev_cost, ebit_margin,
                                           tax, life, **kwargs)]


def npv_of(pairs: list[tuple[float, float]], rate: float) -> float:
    return sum(cf / ((1.0 + rate) ** t) for t, cf in pairs)


def irr_of(pairs: list[tuple[float, float]], lo: float = -0.9999,
           hi: float = 10.0) -> float | None:
    """Internal rate of return by bisection on continuous-time cash flows."""
    def npv(r: float) -> float:
        return npv_of(pairs, r)
    try:
        if npv(lo) * npv(hi) > 0:
            return None
    except (OverflowError, ZeroDivisionError):
        return None
    for _ in range(300):
        mid = (lo + hi) / 2.0
        v = npv(mid)
        if abs(v) < 1e-12:
            return mid
        # NPV falls as the discount rate rises, so a positive NPV at `mid`
        # means the rate is too low: move the lower bound up.
        if v > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def irr(cashflows: list[float], lo: float = -0.9999, hi: float = 10.0):
    """IRR of an evenly-spaced cash flow vector."""
    return irr_of([(float(i), cf) for i, cf in enumerate(cashflows)], lo, hi)


def breakeven_npv(dev_cost: float, ebit_margin: float, tax: float, life: int,
                  discount: float, working_capital: float = 0.0,
                  tax_shield: bool = False, expense_rd: bool = False,
                  **kwargs) -> float:
    """Peak sales at which NPV = 0."""
    lo, hi = 1.0, 30000.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        pairs = cashflow_pairs(mid, dev_cost, ebit_margin, tax, life,
                               working_capital=working_capital,
                               tax_shield=tax_shield, expense_rd=expense_rd,
                               **kwargs)
        if npv_of(pairs, discount) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def breakeven_irr(peak_target: float, dev_cost: float, ebit_margin: float,
                  tax: float, life: int, discount: float,
                  working_capital: float = 0.0, tax_shield: bool = False,
                  expense_rd: bool = False, **kwargs) -> float:
    """Peak sales at which the project's IRR equals `peak_target`."""
    lo, hi = 1.0, 30000.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        pairs = cashflow_pairs(mid, dev_cost, ebit_margin, tax, life,
                               working_capital=working_capital,
                               tax_shield=tax_shield, expense_rd=expense_rd,
                               **kwargs)
        r = irr_of(pairs)
        # IRR rises with peak sales. If the rate at `mid` is already above
        # the target, the root sits at lower peak sales.
        if r is None or r < peak_target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------------------------------------------------------------- scenarios

# Three bundles, not a downside/base/upside ladder. The names describe what
# each one IS rather than implying an ordering the numbers do not support: the
# cost-overrun bundle has a larger peak-sales assumption than the narrow one
# and still produces a worse result, because its costs and margins are worse.
SCENARIOS = {
    "Narrow molecule": dict(peak_sales=75.0, dev_cost=307.0, ebit_margin=0.40,
                             tax=0.21, discount=0.135, life=15),
    "Cost-overrun mid-size": dict(peak_sales=200.0, dev_cost=380.0,
                                  ebit_margin=0.25, tax=0.25, discount=0.14,
                                  life=10),
    "Blockbuster": dict(peak_sales=900.0, dev_cost=240.0, ebit_margin=0.52,
                         tax=0.18, discount=0.11, life=18, plateau_years=7),
}


def evaluate(peak_sales: float, dev_cost: float, ebit_margin: float,
             tax: float, discount: float, life: int,
             plateau_years: int = 4, ramp_years: int = 5,
             erosion_rate: float = 0.15) -> dict:
    """NPV and IRR for one scenario."""
    pairs = cashflow_pairs(peak_sales, dev_cost, ebit_margin, tax, life,
                           plateau_years=plateau_years,
                           ramp_years=ramp_years,
                           erosion_rate=erosion_rate)
    return {
        "peak_sales": peak_sales, "dev_cost": dev_cost,
        "ebit_margin": ebit_margin, "discount": discount, "life": life,
        "plateau_years": plateau_years,
        "npv": npv_of(pairs, discount),
        "npv_at_8_5pct": npv_of(pairs, 0.085),
        "npv_at_9_0pct": npv_of(pairs, 0.09),
        "irr": irr_of(pairs),
    }


# Three empirical peak-sales tiers from the post-2005 launch distribution
# (2010 cohort ~45m; median post-2005 $100m+ survivor ~200m; blockbuster 500m),
# evaluated on the base cost structure ($307m R&D, 40% operating contribution,
# 21% tax, 15-year commercial life).
PEAK_SALES_REFERENCE_CASES = {
    "Typical launch ($45m)": 45.0,
    "Narrow molecule ($75m)": 75.0,
    "Median successful launch ($200m)": 200.0,
    "Blockbuster threshold ($500m)": 500.0,
}

# Sales-trajectory shapes tested against the base 5y-ramp / 4y-plateau /
# 15%/yr-erosion / 15y-life curve.
TRAJECTORY_SHAPES = {
    "Base (5y ramp, 4y plateau, 15%/yr fade, 15y life)": dict(
        ramp_years=5, plateau_years=4, erosion_rate=0.15, life=15),
    "Slow ramp (8y ramp, 4y plateau, 15%/yr fade, 15y life)": dict(
        ramp_years=8, plateau_years=4, erosion_rate=0.15, life=15),
    "Diamide-like (10y ramp, no plateau, 15%/yr fade, 15y life)": dict(
        ramp_years=10, plateau_years=0, erosion_rate=0.15, life=15),
    "Fast niche SDHI (3y ramp, 8y plateau, 10%/yr fade, 15y life)": dict(
        ramp_years=3, plateau_years=8, erosion_rate=0.10, life=15),
    "Defended franchise (7y ramp, 8y plateau, 5%/yr fade, 20y life)": dict(
        ramp_years=7, plateau_years=8, erosion_rate=0.05, life=20),
    "Steep cliff (5y ramp, 4y plateau, 25%/yr fade, 15y life)": dict(
        ramp_years=5, plateau_years=4, erosion_rate=0.25, life=15),
}


def main() -> None:
    out: dict = {"scenarios": {}}

    print("=" * 78)
    print("CROP-PROTECTION NEW-ACTIVE-INGREDIENT NPV MODEL")
    print("=" * 78)
    print(f"Development period              : {DEV_YEARS} years")
    print(f"Post-launch cash (model's own)  : "
          f"${LAUNCH_MARKETING + SCALEUP + STEWARD:,.0f}m")
    print()

    hdr = f"{'Scenario':24}{'Peak$m':>9}{'NPV$m':>10}{'IRR':>9}  Hurdle"
    print(hdr)
    print("-" * len(hdr))
    for name, s in SCENARIOS.items():
        res = evaluate(**s)
        out["scenarios"][name] = res
        irr_txt = f"{res['irr']:.2%}" if res["irr"] is not None else "n/a"
        print(f"{name:24}{s['peak_sales']:>9,.0f}{res['npv']:>10,.1f}"
              f"{irr_txt:>9}  "
              f"{'ABOVE' if (res['irr'] or -1) >= HURDLE_IRR else 'below'}")

    b = SCENARIOS["Narrow molecule"]
    be_npv = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"],
                           b["discount"])
    be_irr = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"], b["tax"],
                           b["life"], b["discount"])
    out["breakeven_npv_zero_peak_sales"] = be_npv
    out["breakeven_15pct_irr_peak_sales"] = be_irr
    print()
    print(f"Breakeven peak sales, NPV = 0   : ${be_npv:,.0f}m")
    print(f"Breakeven peak sales, IRR = 15% : ${be_irr:,.0f}m")
    print()

    print("Peak sales required for a 15% IRR, by development cost")
    for dc in (260.0, 280.0, 301.0, 307.0, 320.0, 350.0):
        v = breakeven_irr(HURDLE_IRR, dc, b["ebit_margin"], b["tax"],
                          b["life"], b["discount"])
        print(f"   dev ${dc:,.0f}m -> ${v:,.0f}m peak sales")
        out.setdefault("irr_breakeven_by_dev_cost", {})[f"{dc:.0f}"] = v
    print()

    print("Peak sales required for a 15% IRR, by operating contribution (base dev cost)")
    for mg in (0.35, 0.40, 0.45, 0.50, 0.55):
        v = breakeven_irr(HURDLE_IRR, b["dev_cost"], mg, b["tax"],
                          b["life"], b["discount"])
        print(f"   operating contribution {mg:.0%} -> ${v:,.0f}m peak sales")
        out.setdefault("irr_breakeven_by_margin", {})[f"{mg:.2f}"] = v

    print()
    print("Peak sales required for NPV = 0, by discount rate (base parameters)")
    for r in (0.075, 0.08, 0.085, 0.09, 0.10, 0.105, 0.11, 0.12, 0.135, 0.15):
        v = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"], r)
        print(f"   discount {r:.1%} -> ${v:,.0f}m peak sales")
        out.setdefault("npv_zero_breakeven_by_discount", {})[f"{r:.3f}"] = v

    print()
    print("Empirical peak-sales tiers on base cost structure ($307m R&D, 40% contribution)")
    for label, pk in PEAK_SALES_REFERENCE_CASES.items():
        pairs = cashflow_pairs(pk, b["dev_cost"], b["ebit_margin"], b["tax"], b["life"])
        npv_85 = npv_of(pairs, 0.085)
        npv_90 = npv_of(pairs, 0.09)
        npv_135 = npv_of(pairs, 0.135)
        r_irr = irr_of(pairs)
        irr_str = f"{r_irr:.2%}" if r_irr is not None else "n/a"
        print(f"   {label:34}: NPV@8.5% ${npv_85:+7.1f}m | NPV@9.0% ${npv_90:+7.1f}m | "
              f"NPV@13.5% ${npv_135:+7.1f}m | IRR {irr_str}")
        out.setdefault("reference_peak_cases", {})[label] = {
            "peak_sales": pk,
            "npv_at_8_5pct": npv_85,
            "npv_at_9_0pct": npv_90,
            "npv_at_13_5pct": npv_135,
            "irr": r_irr,
        }

    print()
    print("Breakeven peak sales by sales-trajectory shape ($307m R&D, 40% contribution)")
    for label, spec in TRAJECTORY_SHAPES.items():
        pk_yrs = sum(penetration(c, spec["plateau_years"], spec["ramp_years"],
                                 spec["erosion_rate"])
                     for c in range(spec["life"]))
        be_85 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                              spec["life"], 0.085,
                              plateau_years=spec["plateau_years"],
                              ramp_years=spec["ramp_years"],
                              erosion_rate=spec["erosion_rate"])
        be_90 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                              spec["life"], 0.09,
                              plateau_years=spec["plateau_years"],
                              ramp_years=spec["ramp_years"],
                              erosion_rate=spec["erosion_rate"])
        be_135 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                               spec["life"], 0.135,
                               plateau_years=spec["plateau_years"],
                               ramp_years=spec["ramp_years"],
                               erosion_rate=spec["erosion_rate"])
        be_15 = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"],
                              b["tax"], spec["life"], 0.135,
                              plateau_years=spec["plateau_years"],
                              ramp_years=spec["ramp_years"],
                              erosion_rate=spec["erosion_rate"])
        print(f"   {label:56}: {pk_yrs:4.1f} pk-yrs | "
              f"8.5% ${be_85:5.0f}m | 9.0% ${be_90:5.0f}m | 15% IRR ${be_15:5.0f}m")
        out.setdefault("trajectory_sensitivity", {})[label] = {
            **spec,
            "peak_equivalent_years": pk_yrs,
            "npv_zero_at_8_5pct": be_85,
            "npv_zero_at_9_0pct": be_90,
            "npv_zero_at_13_5pct": be_135,
            "irr_15pct_hurdle": be_15,
        }

    # A 5% royalty deduction is arithmetically identical to a 5pp reduction
    # in contribution margin.
    print()
    print("Peak sales required for a 15% IRR, with a 5% royalty/COGS deduction")
    v_roy = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"] - 0.05,
                          b["tax"], b["life"], b["discount"])
    print(f"   40% contribution less 5% royalty -> ${v_roy:,.0f}m peak sales")
    out["irr_breakeven_with_5pct_royalty"] = v_roy

    print()
    print("Cost structure: working capital and R&D tax treatment")
    print("   Working capital is taken at Corteva's 35% of revenue, the lower of")
    print("   the two filed balance-sheet ratios. The FMC ratio (72%) is run")
    print("   separately below; neither is a point estimate for the industry.")
    for r in (0.085, 0.090, 0.135, 0.15):
        plain = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"], r)
        nwc = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"], r,
                             working_capital=CORTEVA_WC)
        both = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"], r,
                             working_capital=CORTEVA_WC, tax_shield=True)
        expensed = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"], b["life"], r,
                                 working_capital=CORTEVA_WC, tax_shield=True,
                                 expense_rd=True)
        print(f"   discount {r:.1%}: base ${plain:,.0f}m | "
              f"NWC {CORTEVA_WC:.0%} ${nwc:,.0f}m | NWC + shield ${both:,.0f}m | "
              f"NWC + shield + R&D expensed ${expensed:,.0f}m")
        out.setdefault("cost_structure", {})[f"{r:.4f}"] = {
            "published_spec": plain,
            "nwc_corteva_35pct": nwc,
            "nwc_corteva_35pct_with_tax_shield": both,
            "nwc_corteva_35pct_shield_rdexpensed": expensed}

    print()
    print("Working capital across the range implied by two filed balance sheets")
    for label, wc in (("Corteva 35%", CORTEVA_WC),
                      ("FMC 72%", FMC_WC)):
        v = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"], b["tax"],
                          b["life"], b["discount"], working_capital=wc)
        ve = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"], b["tax"],
                           b["life"], b["discount"], working_capital=wc,
                           tax_shield=True, expense_rd=True)
        v_85 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                             b["life"], 0.085, working_capital=wc)
        ve_85 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                              b["life"], 0.085, working_capital=wc,
                              tax_shield=True, expense_rd=True)
        v_90 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                             b["life"], 0.090, working_capital=wc)
        ve_90 = breakeven_npv(b["dev_cost"], b["ebit_margin"], b["tax"],
                              b["life"], 0.090, working_capital=wc,
                              tax_shield=True, expense_rd=True)
        print(f"   {label}: 15% IRR hurdle ${v:,.0f}m | "
              f"with group offset and R&D expensed ${ve:,.0f}m")
        out.setdefault("working_capital_range", {})[label] = {
            "irr_hurdle": v, "irr_hurdle_shield_expensed": ve,
            "npv_zero_8_5pct": v_85, "npv_zero_8_5pct_shield_expensed": ve_85,
            "npv_zero_9_0pct": v_90, "npv_zero_9_0pct_shield_expensed": ve_90}

    print()
    print("Manufacturing scale-up: the survey's development total already")
    print("includes a scale-up-of-manufacture component, so the separate")
    print("$30m line below may overlap with it. Hurdle without that line:")
    no_scale = breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"], b["tax"],
                             b["life"], b["discount"], scaleup=0.0)
    print(f"   15% IRR hurdle without the separate scale-up line: ${no_scale:,.0f}m")
    out["irr_hurdle_without_separate_scaleup"] = no_scale

    print()
    print("The 15% IRR hurdle does not move with the discount rate:")
    print(f"   15% IRR hurdle is ${be_irr:,.0f}m at any discount rate; NPV-zero "
          f"at 8.5% is ${breakeven_npv(b['dev_cost'], b['ebit_margin'], b['tax'], b['life'], 0.085):,.0f}m")
    print("   (the IRR-based hurdle is discount-rate independent by construction)")
    out["irr_hurdle_at_15pct"] = be_irr

    # 1995 vs 2020-23 real-terms benchmark comparison (US BLS CPI-U 152.4 -> 304.702).
    cpi_factor = CPI_U_2023 / CPI_U_1995
    real_dev_1995 = DEV_COST_1995 * cpi_factor
    cost_scale_1995 = DEV_COST_1995 / b["dev_cost"]
    time_scale_1995 = LEAD_1995 / float(DEV_YEARS)
    kw_1995_nom = dict(
        time_scale=time_scale_1995,
        scaleup=SCALEUP * cost_scale_1995,
        launch_marketing=LAUNCH_MARKETING * cost_scale_1995,
        steward=STEWARD * cost_scale_1995,
    )
    kw_1995_real_83y = dict(
        time_scale=time_scale_1995,
        scaleup=SCALEUP * (real_dev_1995 / b["dev_cost"]),
        launch_marketing=LAUNCH_MARKETING * (real_dev_1995 / b["dev_cost"]),
        steward=STEWARD * (real_dev_1995 / b["dev_cost"]),
    )
    print()
    print("1995 vs 2020-23 real-terms hurdle comparison (BLS CPI-U 152.4 -> 304.702)")
    print(f"   1995 survey R&D cost: ${DEV_COST_1995:.1f}m nominal = "
          f"${real_dev_1995:.1f}m in 2023 dollars (vs ${b['dev_cost']:.1f}m in 2020-23)")
    real_comp: dict = {
        "cpi_u_1995": CPI_U_1995,
        "cpi_u_2023": CPI_U_2023,
        "cpi_multiplier_1995_to_2023": cpi_factor,
        "dev_cost_1995_nominal_m": DEV_COST_1995,
        "dev_cost_1995_in_2023_usd_m": real_dev_1995,
        "dev_cost_2020_23_usd_m": b["dev_cost"],
        "real_dev_cost_change_pct": (b["dev_cost"] / real_dev_1995 - 1.0) * 100.0,
        "hurdles": {},
    }
    for label_r, r_val, is_irr in (
        ("8.5% WACC", 0.085, False),
        ("9.0% WACC", 0.09, False),
        ("13.5% discount", 0.135, False),
        ("15.0% IRR hurdle", HURDLE_IRR, True),
    ):
        if is_irr:
            h_1995_nom = breakeven_irr(r_val, DEV_COST_1995, b["ebit_margin"],
                                       b["tax"], b["life"], b["discount"],
                                       **kw_1995_nom)
            h_1995_real = breakeven_irr(r_val, real_dev_1995, b["ebit_margin"],
                                        b["tax"], b["life"], b["discount"],
                                        **kw_1995_real_83y)
            h_2023_at_1995_cal = breakeven_irr(r_val, b["dev_cost"],
                                               b["ebit_margin"], b["tax"],
                                               b["life"], b["discount"],
                                               time_scale=time_scale_1995)
            h_2023 = breakeven_irr(r_val, b["dev_cost"], b["ebit_margin"],
                                   b["tax"], b["life"], b["discount"])
        else:
            h_1995_nom = breakeven_npv(DEV_COST_1995, b["ebit_margin"],
                                       b["tax"], b["life"], r_val,
                                       **kw_1995_nom)
            h_1995_real = breakeven_npv(real_dev_1995, b["ebit_margin"],
                                        b["tax"], b["life"], r_val,
                                        **kw_1995_real_83y)
            h_2023_at_1995_cal = breakeven_npv(b["dev_cost"], b["ebit_margin"],
                                               b["tax"], b["life"], r_val,
                                               time_scale=time_scale_1995)
            h_2023 = breakeven_npv(b["dev_cost"], b["ebit_margin"],
                                   b["tax"], b["life"], r_val)
        pct_chg = (h_2023 / h_1995_real - 1.0) * 100.0
        print(f"   {label_r:16}: 1995 nom ${h_1995_nom:5.0f}m -> "
              f"1995 in 2023$ (8.3y) ${h_1995_real:5.0f}m | "
              f"2023$ at 8.3y ${h_2023_at_1995_cal:5.0f}m | "
              f"2023$ at {DEV_YEARS:.1f}y ${h_2023:5.0f}m ({pct_chg:+.1f}% real)")
        real_comp["hurdles"][label_r] = {
            "1995_nominal_m": h_1995_nom,
            "1995_in_2023_usd_8_3yr_m": h_1995_real,
            "2023_cost_at_1995_8_3yr_calendar_m": h_2023_at_1995_cal,
            "2023_published_11_4yr_m": h_2023,
            "real_change_pct": pct_chg,
        }

    # Sensitivity of the 1995 -> 2020-23 real-terms comparison across official US deflators.
    alt_deflators: dict = {}
    for def_name, idx_95, idx_23 in (
        ("CPI_U", CPI_U_1995, CPI_U_2023),
        ("GDP_implicit_price_deflator", GDP_DEF_1995, GDP_DEF_2023),
        ("BEA_RD_chain_price_index", RD_INDEX_1995, RD_INDEX_2023),
    ):
        mult = idx_23 / idx_95
        r_dev = DEV_COST_1995 * mult
        kw_def = dict(
            time_scale=time_scale_1995,
            scaleup=SCALEUP * (r_dev / b["dev_cost"]),
            launch_marketing=LAUNCH_MARKETING * (r_dev / b["dev_cost"]),
            steward=STEWARD * (r_dev / b["dev_cost"]),
        )
        h85_def = breakeven_npv(r_dev, b["ebit_margin"], b["tax"], b["life"], 0.085, **kw_def)
        h90_def = breakeven_npv(r_dev, b["ebit_margin"], b["tax"], b["life"], 0.090, **kw_def)
        h15_def = breakeven_irr(HURDLE_IRR, r_dev, b["ebit_margin"], b["tax"], b["life"], b["discount"], **kw_def)
        h85_now = real_comp["hurdles"]["8.5% WACC"]["2023_published_11_4yr_m"]
        h90_now = real_comp["hurdles"]["9.0% WACC"]["2023_published_11_4yr_m"]
        h15_now = real_comp["hurdles"]["15.0% IRR hurdle"]["2023_published_11_4yr_m"]
        h85_83_now = real_comp["hurdles"]["8.5% WACC"]["2023_cost_at_1995_8_3yr_calendar_m"]
        h90_83_now = real_comp["hurdles"]["9.0% WACC"]["2023_cost_at_1995_8_3yr_calendar_m"]
        h15_83_now = real_comp["hurdles"]["15.0% IRR hurdle"]["2023_cost_at_1995_8_3yr_calendar_m"]
        alt_deflators[def_name] = {
            "index_1995": idx_95,
            "index_2023": idx_23,
            "multiplier": mult,
            "dev_cost_1995_in_2023_usd_m": r_dev,
            "real_dev_cost_change_pct": (b["dev_cost"] / r_dev - 1.0) * 100.0,
            "hurdle_8_5pct_wacc_1995_real_m": h85_def,
            "hurdle_8_5pct_wacc_real_change_pct": (h85_now / h85_def - 1.0) * 100.0,
            "hurdle_8_5pct_wacc_cost_share_of_increase_pct": ((h85_83_now - h85_def) / (h85_now - h85_def)) * 100.0,
            "hurdle_9_0pct_wacc_1995_real_m": h90_def,
            "hurdle_9_0pct_wacc_real_change_pct": (h90_now / h90_def - 1.0) * 100.0,
            "hurdle_9_0pct_wacc_cost_share_of_increase_pct": ((h90_83_now - h90_def) / (h90_now - h90_def)) * 100.0,
            "hurdle_15pct_irr_1995_real_m": h15_def,
            "hurdle_15pct_irr_real_change_pct": (h15_now / h15_def - 1.0) * 100.0,
            "hurdle_15pct_irr_cost_share_of_increase_pct": ((h15_83_now - h15_def) / (h15_now - h15_def)) * 100.0,
        }
    real_comp["deflator_sensitivity"] = alt_deflators
    out["real_terms_1995_comparison"] = real_comp

    # Field-stage in-licensing breakeven frontier (skipping Phase 0-1 Research,
    # launching ~6.22 years after licensing with upfront fee + running sales royalty).
    full_scaled = scaled_phase_costs(b["dev_cost"])
    research_skipped = full_scaled[0] + full_scaled[1]
    t_research_end = PHASES[2][0]
    lic_time_to_launch = DEV_YEARS - t_research_end
    lic_base_phases = [
        (s - t_research_end, d, c) for (s, d, _), c in zip(PHASES[2:], full_scaled[2:])
    ]
    lic_dev_reg_cost = sum(c for _, _, c in lic_base_phases)

    def solve_inlicensed(upfront_m: float, royalty: float, rate: float, is_irr: bool) -> float:
        ph = ([(0.0, 1.0, upfront_m)] + lic_base_phases) if upfront_m > 0 else lic_base_phases
        c_vec = ([upfront_m] + [c for _, _, c in lic_base_phases]) if upfront_m > 0 else [c for _, _, c in lic_base_phases]
        tot_cap = lic_dev_reg_cost + upfront_m
        eff_mg = b["ebit_margin"] - royalty
        if is_irr:
            return breakeven_irr(rate, tot_cap, eff_mg, b["tax"], b["life"], b["discount"],
                                 phase_costs=c_vec, phases=ph, launch_offset=lic_time_to_launch)
        return breakeven_npv(tot_cap, eff_mg, b["tax"], b["life"], rate,
                             phase_costs=c_vec, phases=ph, launch_offset=lic_time_to_launch)

    roy_grid = [0.00, 0.02, 0.04, 0.05, 0.06, 0.08, 0.10]
    inlic: dict = {
        "research_cost_skipped_m": research_skipped,
        "remaining_dev_and_reg_cost_m": lic_dev_reg_cost,
        "time_to_launch_years": lic_time_to_launch,
        "royalty_grid": roy_grid,
        "inhouse_15pct_irr_by_royalty": {
            f"{r:.2f}": breakeven_irr(HURDLE_IRR, b["dev_cost"], b["ebit_margin"] - r, b["tax"], b["life"], b["discount"])
            for r in roy_grid
        },
        "inlicensed_15pct_irr_by_upfront_and_royalty": {
            f"upfront_{int(up)}m": {
                f"{r:.2f}": solve_inlicensed(up, r, HURDLE_IRR, True) for r in roy_grid
            }
            for up in (0.0, 25.0, 50.0)
        },
        "inlicensed_8_5pct_wacc_by_upfront_and_royalty": {
            f"upfront_{int(up)}m": {
                f"{r:.2f}": solve_inlicensed(up, r, 0.085, False) for r in roy_grid
            }
            for up in (0.0, 25.0, 50.0)
        },
        "inlicensed_9_0pct_wacc_by_upfront_and_royalty": {
            f"upfront_{int(up)}m": {
                f"{r:.2f}": solve_inlicensed(up, r, 0.090, False) for r in roy_grid
            }
            for up in (0.0, 25.0, 50.0)
        },
        "upfront_25m_1_5x_attrition_6pct_royalty": {
            "effective_upfront_m": 37.5,
            "npv_zero_at_8_5pct": solve_inlicensed(37.5, 0.06, 0.085, False),
            "npv_zero_at_9_0pct": solve_inlicensed(37.5, 0.06, 0.090, False),
            "irr_15pct_hurdle": solve_inlicensed(37.5, 0.06, HURDLE_IRR, True),
        },
    }
    out["inlicensing_frontier"] = inlic
    print()
    print(f"In-licensing frontier (skipping Phase 0-1 Research $133.4m, {lic_time_to_launch:.2f} yrs to launch):")
    print(f"   Full in-house (0% royalty, 15% IRR): ${inlic['inhouse_15pct_irr_by_royalty']['0.00']:,.0f}m")
    print(f"   In-licensed ($25m upfront + 6% royalty, 15% IRR): "
          f"${inlic['inlicensed_15pct_irr_by_upfront_and_royalty']['upfront_25m']['0.06']:,.0f}m "
          f"(9.0% WACC: ${inlic['inlicensed_9_0pct_wacc_by_upfront_and_royalty']['upfront_25m']['0.06']:,.0f}m)")

    # Self-checks.
    sched = pre_launch_pairs(scaled_phase_costs(307.0))
    print()
    print("Self-checks")
    print(f"   pre-launch schedule sums to ${sum(a for _, a in sched):,.2f}m "
          f"(expect ${307.0:,.2f}m - the amortised cost)")
    assert abs(sum(a for _, a in sched) - 307.0) < 1e-6, \
        "pre-launch cash must equal the amortised cost"
    assert abs(sum(c for _, _, c in PHASES) - SURVEY_TOTAL) < 1e-6, \
        "phase costs must sum to the survey total"

    # Removing the registration phase must remove exactly the registration
    # cost and touch nothing else.
    reg_only = phase_costs_without_registration(307.0)
    base_costs = scaled_phase_costs(307.0)
    removed = [b - r for b, r in zip(base_costs, reg_only)]
    print(f"   registration-only removal takes out "
          f"${removed[REGISTRATION_PHASE_INDEX]:,.2f}m from registration and "
          f"${sum(removed) - removed[REGISTRATION_PHASE_INDEX]:,.2f}m from elsewhere")
    expected_reg = scaled_phase_costs(307.0)[REGISTRATION_PHASE_INDEX]
    assert abs(removed[REGISTRATION_PHASE_INDEX] - expected_reg) < 1e-6, \
        "registration-only removal must take out the registration cost"
    assert abs(sum(removed) - removed[REGISTRATION_PHASE_INDEX]) < 1e-6, \
        "registration-only removal must not touch other phases"

    # A capitalised and an expensed treatment must produce identical cash at
    # zero tax: no tax means no deduction, so no timing effect and no
    # amortisation shield. This check fails if the programme pays different
    # amounts of cash in the two treatments.
    for kw in ({}, {"tax_shield": True}):
        cap = sum(cashflows(75.0, 307.0, 0.40, 0.0, 15, **kw))
        exp = sum(cashflows(75.0, 307.0, 0.40, 0.0, 15,
                            expense_rd=True, **kw))
        diff = abs(cap - exp)
        label = "capitalised" if not kw else "capitalised + group tax shield"
        print(f"   zero tax, {label}: capitalised vs expensed "
              f"undiscounted cash difference = {diff:.10f} (must be 0)")
        assert diff < 1e-6, "capitalised and expensed must be identical at zero tax"

    for n, s in SCENARIOS.items():
        pairs = cashflow_pairs(s["peak_sales"], s["dev_cost"], s["ebit_margin"],
                               s["tax"], s["life"],
                               plateau_years=s.get("plateau_years", 4))
        r = irr_of(pairs)
        assert r is not None, f"{n}: IRR undefined"
        npv_at_irr = npv_of(pairs, r)
        print(f"   {n}: NPV at own IRR = {npv_at_irr:+.4f} (must be ~0)")
        assert abs(npv_at_irr) < 0.05, f"{n} IRR not consistent with NPV"

    # At zero tax, $0m upfront and 0% royalty, undiscounted lifetime FCF of the
    # field-stage licensed build exceeds the full $307m build by exactly the
    # skipped Research phases ($133.43m).
    cf_full_0tax = sum(cf for _, cf in cashflow_pairs(200.0, 307.0, 0.40, 0.0, 15))
    cf_lic_0tax = sum(cf for _, cf in cashflow_pairs(
        200.0, lic_dev_reg_cost, 0.40, 0.0, 15,
        phase_costs=[c for _, _, c in lic_base_phases],
        phases=lic_base_phases, launch_offset=lic_time_to_launch))
    assert abs((cf_lic_0tax - cf_full_0tax) - research_skipped) < 1e-6, \
        "licensed zero-tax cash advantage must equal skipped research phases"
    print(f"   zero tax, $0 upfront, 0% royalty: licensed vs in-house cash diff = "
          f"${cf_lic_0tax - cf_full_0tax:,.2f}m (expect ${research_skipped:,.2f}m)")

    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "crop_protection_npv_model_results.json")
    with open(path, "w") as fh:
        json.dump(_rounded(out), fh, indent=2, default=str)
    print(f"\nResults written to {path}")



def _rounded(obj, ndigits=10):
    """Round floats at serialisation so JSON outputs are byte-reproducible."""
    if isinstance(obj, dict):
        return {k: _rounded(v, ndigits) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_rounded(v, ndigits) for v in obj]
    if isinstance(obj, float):
        return round(obj, ndigits)
    return obj

if __name__ == "__main__":
    main()
