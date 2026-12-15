"""Python reference for the ODE model in main.cpp.

The same WaterTAP 1.8.0 equations, with one difference: the fluxes at every point are solved
exactly from WaterTAP's algebraic equations (solution-diffusion and concentration polarization),
where the OpenNN model lets two fast states relax onto them. The module is integrated along the
water recovery by scipy's DOP853.

    python reference.py check [--single]
        compares results/ode_points.csv (from ro_ode check) with this solve and writes
        results/reference_check.csv. --single rounds the constants to single precision first,
        as OpenNN's expression evaluator stores them.
    python reference.py optimize [scenario ...]
        solves scenarios S1-S5 (all, or those named) on this model with scipy's SLSQP, independently
        of OpenNN; each writes results/reference_optima_<scenario>.csv
    python reference.py front
        the true front of S6: the minimum LCOW at each recovery from 0.35 to 0.60 in steps of 0.01
        (0.001 above 0.59), by SLSQP; writes results/reference_front.csv
    python reference.py compare
        OpenNN's optima (results/ode_optima_*.csv, from ro_ode optimize), each solved again here,
        next to the SLSQP optima, and OpenNN's S6 fronts against the true one; writes
        results/ode_comparison.md
    python reference.py point <salinity g/kg> <recovery> <pressure bar> [--single]

Needs numpy and scipy only (the watertap environment has both).
"""

import csv
import glob
import math
import os
import re
import sys
import time

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import minimize, root

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "results")

# RO_with_energy_recovery (WaterTAP 1.8.0): feed, membrane, channel, pumps and pressure exchanger.
FEED_FLOW = 1e-3                                   # m3/s
ATMOSPHERE = 101325.0                              # Pa
WATER_PERMEANCE = 4.2e-12 * 1000.0                 # A rho_s, kg/m2/s/Pa
SALT_PERMEABILITY = 3.5e-8                         # B, m/s
SOLVENT_DENSITY = 1000.0                           # kg/m3, in the flux equations
CHANNEL_HEIGHT, SPACER_POROSITY, WIDTH = 1e-3, 0.85, 5.0
PUMP_EFFICIENCY, EXCHANGER_EFFICIENCY = 0.8, 0.95
OSMOTIC_FACTOR = 2 * 1000 * 8.314462618 * 298.15 / 58.44e-3
HYDRAULIC_DIAMETER = 4 * SPACER_POROSITY / (2 / CHANNEL_HEIGHT + (1 - SPACER_POROSITY) * 8 / CHANNEL_HEIGHT)
CROSS_SECTION = CHANNEL_HEIGHT * WIDTH * SPACER_POROSITY
REYNOLDS_FACTOR = HYDRAULIC_DIAMETER / CROSS_SECTION
PASCAL_TO_BAR = 1e-5

# NaCl property package and membrane channel correlations: polynomial coefficients in the NaCl mass fraction.
DENSITY = (995.0, 756.0)
VISCOSITY = (9.8e-4, 2.15e-3)
DIFFUSIVITY = (1.51e-9, -2.00e-9, 3.01e-8, -1.22e-7, 1.53e-7)
OSMOTIC_COEFFICIENT = (0.918, 0.0889, 4.92)
SHERWOOD = (0.46, 0.36)
FRICTION = (0.42, 189.3)

# WaterTAPCosting, as in main.cpp.
CAPITAL_CHARGE = 2 * (0.1 + 0.03)
AREA_COST = CAPITAL_CHARGE * 30 + 0.2 * 30
WORK_COST = CAPITAL_CHARGE * 53 / 1e5 * 3600 + 0.9 * 0.07 * 8766 / 1000
EXCHANGER_COST = CAPITAL_CHARGE * 535 * 3600
ANNUAL_TIME = 0.9 * 8766 * 3600

ROUNDED = ["FEED_FLOW", "WATER_PERMEANCE", "SALT_PERMEABILITY", "PUMP_EFFICIENCY", "EXCHANGER_EFFICIENCY",
           "OSMOTIC_FACTOR", "HYDRAULIC_DIAMETER", "CROSS_SECTION", "REYNOLDS_FACTOR", "PASCAL_TO_BAR",
           "DENSITY", "VISCOSITY", "DIFFUSIVITY", "OSMOTIC_COEFFICIENT", "SHERWOOD", "FRICTION",
           "AREA_COST", "WORK_COST", "EXCHANGER_COST", "ANNUAL_TIME"]


def single_precision():
    """Rounds every constant that main.cpp writes into its expressions to the nearest float, as
    OpenNN's expression evaluator stores numbers (the arithmetic stays in double)."""
    for name in ROUNDED:
        value = globals()[name]
        globals()[name] = tuple(float(np.float32(v)) for v in value) if isinstance(value, tuple) \
            else float(np.float32(value))


OUTPUTS = ["area", "brine_salinity", "brine_pressure", "permeate_salt", "interface_conc", "local_permeate"]
DERIVED = ["lcow", "sec", "permeate_ppm", "flux_out", "flux_avg"]


def density(w):
    return DENSITY[0] + DENSITY[1] * w


def viscosity(w):
    return VISCOSITY[0] + VISCOSITY[1] * w


def diffusivity(w):
    d = DIFFUSIVITY
    return d[0] + w * (w * (d[2] + w * (d[4] * w + d[3])) + d[1])


def osmotic_pressure(w):
    c = OSMOTIC_COEFFICIENT
    return OSMOTIC_FACTOR * (c[0] + w * (c[1] + c[2] * w)) * w / (1 - w)


def concentration(w):
    return density(w) * w


def mass_fraction(c):
    return 2 * c / (995 + math.sqrt(990025 + 3024 * c))


class Infeasible(Exception):
    pass


def channel(w, mass):
    """K and dP/dx from the bulk state (WaterTAP's membrane channel correlations)."""
    rho, mu, d = density(w), viscosity(w), diffusivity(w)
    reynolds = REYNOLDS_FACTOR * mass / mu
    sherwood = SHERWOOD[0] * (reynolds * mu / (rho * d)) ** SHERWOOD[1]
    velocity = mass / (rho * CROSS_SECTION)
    friction = FRICTION[0] + FRICTION[1] / reynolds
    return d * sherwood / HYDRAULIC_DIAMETER, -0.5 * friction * rho * velocity * velocity / HYDRAULIC_DIAMETER


def fluxes(w, pressure, k, guess):
    """Solves WaterTAP's flux equations for (J_w, J_s) in kg/m2/s at one point."""
    c_bulk = concentration(w)

    def residuals(z):
        jw, js = z[0] * 1e-3, z[1] * 1e-6
        e = math.exp(jw / (SOLVENT_DENSITY * k))
        c_interface = c_bulk * e - SOLVENT_DENSITY * js / jw * (e - 1)
        w_permeate = js / (jw + js)
        driving = (pressure - ATMOSPHERE) - (osmotic_pressure(mass_fraction(c_interface)) - osmotic_pressure(w_permeate))
        return [(jw / WATER_PERMEANCE - driving) * 1e-5,
                js / SALT_PERMEABILITY - (c_interface - concentration(w_permeate))]

    try:
        solution = root(residuals, [guess[0] * 1e3, guess[1] * 1e6], method="hybr", tol=1e-14)
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise Infeasible(str(error))
    jw, js = solution.x[0] * 1e-3, solution.x[1] * 1e-6
    if not (jw > 0 and js > 0) or max(abs(r) for r in residuals(solution.x)) > 1e-9:
        raise Infeasible("no positive flux")
    e = math.exp(jw / (SOLVENT_DENSITY * k))
    return jw, js, c_bulk * e - SOLVENT_DENSITY * js / jw * (e - 1)


def solve(salinity, recovery, pressure, rtol=1e-11):
    """Outputs and derived quantities at the module outlet, or None past the osmotic limit."""
    w0 = salinity / 1000
    feed_water = (1 - w0) * FEED_FLOW * density(w0)
    guess = [WATER_PERMEANCE * max(pressure * 1e5 - ATMOSPHERE - osmotic_pressure(w0), 1e5),
             SALT_PERMEABILITY * concentration(w0)]

    def local(r, y):
        w = y[1] / 1000
        k, gradient = channel(w, feed_water * (1 - r) / (1 - w))
        jw, js, c_interface = fluxes(w, y[2] * 1e5, k, guess)
        guess[:] = [jw, js]
        return w, gradient, jw, js, c_interface

    def derivatives(r, y):
        w, gradient, jw, js, _ = local(r, y)
        wp = js / (jw + js)
        return [feed_water / jw,
                1000 * (1 - w) * (w - wp) / ((1 - r) * (1 - wp)),
                PASCAL_TO_BAR * gradient * feed_water / (WIDTH * jw),
                1000 * feed_water * js / jw]

    try:
        result = solve_ivp(derivatives, (0.0, recovery), [0.0, salinity, pressure, 0.0], method="DOP853",
                           rtol=rtol, atol=[1e-9, 1e-11, 1e-11, 1e-13])
    except Infeasible:
        return None
    if result.status != 0:
        return None

    area, brine, brine_pressure, salt = result.y[:, -1]
    _, _, jw, js, c_interface = local(recovery, result.y[:, -1])
    out = dict(zip(OUTPUTS, [area, brine, brine_pressure, salt, c_interface, 1000 * js / (jw + js)]))
    out.update(flowsheet(salinity, recovery, pressure, area, brine, brine_pressure, salt))
    out["flux_out"] = 3600 * jw
    return out


def flowsheet(salinity, recovery, pressure, area, brine_salinity, brine_pressure, permeate_salt):
    """LCOW, SEC, permeate ppm and average flux of WaterTAP's flowsheet around a solved membrane:
    pressure exchanger, pumps and WaterTAPCosting (units as in OUTPUTS)."""
    w0, w = salinity / 1000, brine_salinity / 1000
    feed_water = (1 - w0) * FEED_FLOW * density(w0)
    product_water, salt_kg = feed_water * recovery, permeate_salt / 1000
    product_fraction = salt_kg / (product_water + salt_kg)
    product_flow = (product_water + salt_kg) / density(product_fraction)
    brine_flow = feed_water * (1 - recovery) / ((1 - w) * density(w))
    exchanger_outlet = ATMOSPHERE + EXCHANGER_EFFICIENCY * (brine_pressure * 1e5 - ATMOSPHERE)
    work = ((pressure * 1e5 - ATMOSPHERE) * (FEED_FLOW - brine_flow)
            + (pressure * 1e5 - exchanger_outlet) * brine_flow) / PUMP_EFFICIENCY
    return {
        "lcow": (AREA_COST * area + WORK_COST * work + EXCHANGER_COST * brine_flow) / (ANNUAL_TIME * product_flow),
        "sec": work / (3.6e6 * product_flow),
        "permeate_ppm": 1e6 * product_fraction,
        "flux_avg": 3600 * product_water / area,
    }


def relative(a, b):
    return abs(a - b) / max(abs(b), 1e-300)


def check(single):
    with open(os.path.join(RESULTS, "ode_points.csv")) as f:
        rows = list(csv.DictReader(f))

    names = OUTPUTS + DERIVED
    worst = {name: (0.0, None) for name in names}
    agree_infeasible = disagree = 0
    suffix = "_single" if single else ""

    with open(os.path.join(RESULTS, f"reference_check{suffix}.csv"), "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["salinity", "recovery", "pressure", "opennn_status"]
                        + [f"{n}_reference" for n in names] + [f"{n}_relative_difference" for n in names])
        for row in rows:
            point = [float(row[k]) for k in ("salinity", "recovery", "pressure")]
            reference = solve(*point)
            if row["status"] != "Success" or reference is None:
                same = row["status"] != "Success" and reference is None
                agree_infeasible += same
                disagree += not same
                writer.writerow(point + [row["status"]] + [""] * (2 * len(names)))
                continue
            differences = [relative(float(row[n]), reference[n]) for n in names]
            for n, d in zip(names, differences):
                if d > worst[n][0]:
                    worst[n] = (d, point)
            writer.writerow(point + [row["status"]] + [f"{reference[n]:.12g}" for n in names]
                            + [f"{d:.3e}" for d in differences])

    solved = sum(r["status"] == "Success" for r in rows)
    print(f"{solved} points solved by both, {agree_infeasible} infeasible for both, {disagree} disagreements")
    print("Largest relative difference, OpenNN ODEModel vs exact-flux reference"
          + (" with single-precision constants:" if single else ":"))
    for n in names:
        d, point = worst[n]
        print(f"  {n:16s} {d:.2e}" + (f"  at {point}" if point else ""))
    return 0 if disagree == 0 else 1


# Scenarios S1-S5 of main.cpp: salinity, fixed recovery or None, objective, sense, pressure limit,
# and the constraints besides permeate <= 500 ppm and outlet flux >= 1 kg/m2/h.
SCENARIOS = {
    "S1_fixed_recovery": (35.0, 0.5, "lcow", "min", 80.0, []),
    "S2_free_recovery": (35.0, None, "lcow", "min", 80.0, []),
    "S3_min_energy_design_flux": (35.0, None, "sec", "min", 80.0, [("flux_avg", ">=", 20.0)]),
    "S4_high_salinity": (44.0, None, "lcow", "min", 70.0, []),
    "S5_max_recovery_budget": (35.0, None, "recovery", "max", 80.0, [("lcow", "<=", None)]),
}

RECOVERY_RANGE = (0.35, 0.60)
PRESSURE_RANGE = (30.0, 85.0)


def scenario_budget():
    """S5's LCOW budget, read from main.cpp so the two stay in step."""
    with open(os.path.join(HERE, "main.cpp")) as f:
        text = f.read()
    start = text.index('"S5_max_recovery_budget"')
    marker = "{lcow, Condition::LessEqual, {"
    position = text.index(marker, start) + len(marker)
    return float(text[position:text.index("f}", position)])


def scenario_constraints(name):
    """The output constraints of a scenario besides its salinity, recovery and pressure."""
    extra = [(q, op, scenario_budget() if bound is None else bound) for q, op, bound in SCENARIOS[name][5]]
    return [("permeate_ppm", "<=", 500.0), ("flux_out", ">=", 1.0)] + extra


def margin(out, quantity, op, bound):
    """Relative slack of a constraint: negative when it is violated, -1 for an infeasible solve."""
    if out is None:
        return -1.0
    value = out[quantity]
    return (value - bound if op == ">=" else bound - value) / abs(bound)


def optimize_scenario(name, rtol=1e-10, recovery=None):
    """SLSQP from the best feasible point of a grid; recovery fixes the recovery of a free-recovery scenario."""
    salinity, fixed_recovery, objective, sense, pressure_limit, _ = SCENARIOS[name]
    fixed_recovery = fixed_recovery if recovery is None else recovery
    constraints = scenario_constraints(name)
    cache = {}

    def unpack(x):
        return (fixed_recovery, x[0]) if fixed_recovery is not None else (x[0], x[1])

    def evaluate(x):
        key = tuple(np.round(x, 12))
        if key not in cache:
            recovery, pressure = unpack(x)
            out = solve(salinity, recovery, pressure, rtol)
            if out is not None:
                out["recovery"] = recovery
            cache[key] = out
        return cache[key]

    def goal(x):
        out = evaluate(x)
        if out is None:
            return 10.0
        value = out[objective]
        return value if sense == "min" else -value

    # A grid gives the start; SLSQP then refines it.
    recoveries = [fixed_recovery] if fixed_recovery is not None else np.linspace(*RECOVERY_RANGE, 11)
    pressures = np.linspace(40.0, pressure_limit, 9)
    best = None
    for recovery in recoveries:
        for pressure in pressures:
            x = [pressure] if fixed_recovery is not None else [recovery, pressure]
            out = evaluate(x)
            if out is None or any(margin(out, *c) < 0 for c in constraints):
                continue
            if best is None or goal(x) < goal(best):
                best = x
    if best is None:
        return None

    bounds = [(PRESSURE_RANGE[0], pressure_limit)] if fixed_recovery is not None \
        else [RECOVERY_RANGE, (PRESSURE_RANGE[0], pressure_limit)]
    result = minimize(goal, best, method="SLSQP", bounds=bounds,
                      constraints=[{"type": "ineq", "fun": (lambda x, c=c: margin(evaluate(x), *c))} for c in constraints],
                      options={"ftol": 1e-12, "maxiter": 200})
    x = result.x
    out = evaluate(x)
    if out is None or any(margin(out, *c) < -1e-7 for c in constraints):
        x = best
    recovery, pressure = unpack(x)
    out = solve(salinity, recovery, pressure)
    return {"salinity": salinity, "recovery": recovery, "pressure": pressure, **out}


NAMES = ["salinity", "recovery", "pressure"] + OUTPUTS + DERIVED


def optimize(selected):
    unknown = [s for s in selected if s not in SCENARIOS]
    if unknown:
        print(f"Unknown scenarios {unknown}; they are {list(SCENARIOS)}")
        return 2
    for scenario in selected or SCENARIOS:
        start = time.time()
        reference = optimize_scenario(scenario)
        seconds = time.time() - start
        if reference is None:
            print(f"{scenario}: no feasible point on the grid")
            continue
        with open(os.path.join(RESULTS, f"reference_optima_{scenario}.csv"), "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["scenario", "seconds"] + NAMES)
            writer.writerow([scenario, f"{seconds:.1f}"] + [f"{reference[n]:.10g}" for n in NAMES])
        print(f"{scenario}: recovery={reference['recovery']:.4f} pressure={reference['pressure']:.3f}"
              f" | lcow={reference['lcow']:.5f} sec={reference['sec']:.4f} ppm={reference['permeate_ppm']:.1f}"
              f" flux_out={reference['flux_out']:.3f} flux_avg={reference['flux_avg']:.3f} area={reference['area']:.2f}"
              f" ({seconds:.0f} s)")
    return 0


# Steps of 0.01, and of 0.001 from 0.59 to 0.60, where the pump limit starts to bind (near 0.598): the
# front loses its second derivative there, and a cubic spline over the coarse steps would overshoot.
FRONT_RECOVERIES = sorted({round(0.35 + 0.01 * i, 3) for i in range(26)} | {round(0.59 + 0.001 * i, 3) for i in range(1, 10)})


def front():
    """The true front of S6: the minimum LCOW at each recovery of a grid, under S6's constraints
    (those of S1, with the recovery fixed elsewhere)."""
    with open(os.path.join(RESULTS, "reference_front.csv"), "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(NAMES)
        for recovery in FRONT_RECOVERIES:
            best = optimize_scenario("S1_fixed_recovery", recovery=recovery)
            if best is None:
                print(f"recovery {recovery:.3f}: no feasible point on the grid")
                continue
            writer.writerow([f"{best[n]:.10g}" for n in NAMES])
            f.flush()
            print(f"recovery {recovery:.3f}: pressure={best['pressure']:.3f} lcow={best['lcow']:.6f}"
                  f" flux_out={best['flux_out']:.3f} ppm={best['permeate_ppm']:.1f}")
    return 0


def read_rows(pattern):
    rows = []
    for path in sorted(glob.glob(os.path.join(RESULTS, pattern))):
        with open(path) as f:
            rows += list(csv.DictReader(f))
    return rows


def constraint_note(values, constraints):
    """'met', or the most violated constraint with its relative violation."""
    slack, quantity = min((margin(values, q, op, bound), q) for q, op, bound in constraints)
    return "met" if slack >= 0 else f"{quantity} {slack:+.1e}"


def front_check():
    """OpenNN's S6 fronts against the true front of reference_front.csv, as Markdown lines."""
    true_front = read_rows("reference_front.csv")
    paths = sorted(glob.glob(os.path.join(RESULTS, "ode_pareto_S6_pareto_lcow_recovery_*.csv")))
    if len(true_front) < 4 or not paths:
        return []

    from scipy.interpolate import CubicSpline
    recoveries = np.array([float(r["recovery"]) for r in true_front])
    lcow = CubicSpline(recoveries, [float(r["lcow"]) for r in true_front])
    constraints = scenario_constraints("S1_fixed_recovery") + [("pressure", "<=", 80.0)]

    lines = ["", "## S6: the fronts against the true front", "",
             f"The true front is the minimum LCOW at each recovery from {recoveries[0]:.2f} to {recoveries[-1]:.2f}"
             " in steps of 0.01, and of 0.001 above 0.59 where the pump limit starts to bind (`reference.py front`,"
             " SLSQP), interpolated by a cubic spline. Feasible means within every limit of S6 as OpenNN solved the"
             " point again at the reference tolerance. A recovery higher by 10⁻⁵ keeps a costlier point on a front,"
             " so the worst gaps sit at the maximum-recovery end.", "",
             "| Method | Front points | Recovery range | Feasible | LCOW above the true front: median | worst | best |",
             "|---|---|---|---|---|---|---|"]
    for path in paths:
        with open(path) as f:
            points = [{k: float(v) for k, v in r.items()} for r in csv.DictReader(f)]
        points = [p for p in points if all(math.isfinite(p[n]) for n in OUTPUTS)]
        inside = [p for p in points if recoveries[0] <= p["recovery"] <= recoveries[-1]]
        gaps = np.array([p["lcow"] / float(lcow(p["recovery"])) - 1 for p in inside])
        feasible = sum(constraint_note(p, constraints) == "met" for p in points)
        method = os.path.basename(path)[len("ode_pareto_S6_pareto_lcow_recovery_"):-len(".csv")]
        lines.append(f"| {method} | {len(points)} | {min(p['recovery'] for p in points):.4f} to"
                     f" {max(p['recovery'] for p in points):.4f} | {feasible} | {100 * np.median(gaps):+.4f}%"
                     f" | {100 * gaps.max():+.4f}% | {100 * gaps.min():+.4f}% |")
    return lines


def compare():
    opennn = read_rows("ode_optima_*.csv")
    reference = {r["scenario"]: r for r in read_rows("reference_optima_*.csv")}

    lines = ["| Scenario | Source | Recovery | Pressure, bar | LCOW, $/m³ | SEC, kWh/m³ | Permeate, ppm | Outlet flux, kg/m²/h"
             " | Average flux, kg/m²/h | Area, m² | Objective vs SLSQP | Constraints |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]

    def line(scenario, source, values, gap="", note=""):
        return (f"| {scenario} | {source} | {values['recovery']:.4f} | {values['pressure']:.2f} | {values['lcow']:.5f}"
                f" | {values['sec']:.4f} | {values['permeate_ppm']:.1f} | {values['flux_out']:.3f}"
                f" | {values['flux_avg']:.2f} | {values['area']:.2f} | {gap} | {note} |")

    worst = 0.0
    for scenario in dict.fromkeys(row["scenario"] for row in opennn):
        constraints = scenario_constraints(scenario) if scenario in SCENARIOS else scenario_constraints("S1_fixed_recovery")
        best = None
        if scenario in reference:
            best = {k: float(v) for k, v in reference[scenario].items() if k not in ("scenario", "seconds")}
            lines.append(line(scenario, f"scipy SLSQP on reference.py ({float(reference[scenario]['seconds']):.0f} s)",
                              best, note=constraint_note(best, constraints)))
        for row in (r for r in opennn if r["scenario"] == scenario):
            method = row["method"]
            point = [float(row[k]) for k in ("salinity", "recovery", "pressure")]
            again = solve(*point)
            label = re.sub(r"_(\d+)x(\d+)", r", \1 iterations of \2 points", method.replace("_advised", ", advised point"))
            source = f"OpenNN {label} ({float(row['seconds']):.0f} s)"
            if again is None:
                lines.append(f"| {scenario} | {source} | {point[1]:.4f} | {point[2]:.2f} | infeasible in the reference"
                             " | | | | | | | |")
                continue
            again.update(recovery=point[1], pressure=point[2])
            worst = max([worst] + [relative(float(row[n]), again[n]) for n in OUTPUTS + DERIVED])
            gap = ""
            if best is not None:
                objective = SCENARIOS[scenario][2]
                gap = f"{again[objective] / best[objective] - 1:+.1e}"
            lines.append(line(scenario, source, again, gap, constraint_note(again, constraints)))

    text = "\n".join(lines + front_check())
    with open(os.path.join(RESULTS, "ode_comparison.md"), "w", encoding="utf-8") as f:
        f.write("# OpenNN optima on the ODE model, solved again by reference.py\n\n")
        f.write("Each OpenNN answer is solved again with the exact-flux reference; the largest relative difference "
                f"between OpenNN's stored outputs and that solve is {worst:.1e}. The objective column is the"
                " relative difference from scipy's SLSQP optimum on the reference (LCOW or SEC: positive is worse;"
                " S5's recovery: negative is worse). The constraint column gives the most violated limit of the"
                " scenario, relative to the limit, or met; OpenNN accepts a value past a limit by up to 10⁻⁶ of"
                " it, the numeric tolerance of its response optimization. The times are those of one optimizer run each, with"
                " several runs sharing the laptop's four cores.\n\n")
        f.write(text + "\n")
    print(text)
    print(f"\nLargest relative difference between OpenNN's stored outputs and the reference solve: {worst:.1e}")
    return 0


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    arguments = [a for a in sys.argv[1:] if a != "--single"]
    single = "--single" in sys.argv
    if single:
        single_precision()
    command = arguments[0] if arguments else ""
    if command == "check":
        return check(single)
    if command == "optimize":
        return optimize(arguments[1:])
    if command == "front":
        return front()
    if command == "compare":
        return compare()
    if command == "point" and len(arguments) == 4:
        out = solve(*map(float, arguments[1:4]))
        if out is None:
            print("infeasible: the flux reaches zero before the recovery")
            return 1
        for name, value in out.items():
            print(f"{name:16s} {value:.12g}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
