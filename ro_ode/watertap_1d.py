"""WaterTAP's ReverseOsmosis1D approaching the ODE model of main.cpp as its elements multiply.

../ro_flowsheet.py builds WaterTAP's RO_with_energy_recovery with the 0D membrane. This script builds
the same flowsheet with ReverseOsmosis1D and a chosen number of backward-difference finite elements
(WaterTAP's build() always takes its default of 10), solves it with the salinity, recovery and pump
pressure fixed, and reads the quantities of the toy example.

    python watertap_1d.py convergence [salinity recovery pressure]
        10 to 320 elements at one point (default 35 g/kg, recovery 0.5, 60 bar), next to the ODE
        model solved by reference.py; writes results/watertap_1d_convergence.csv
    python watertap_1d.py optima [scenario ...]
        OpenNN's DomainContraction answers of results/ode_optima_*.csv (the advised point of the
        Pareto front), for all scenarios or those named, with the toy's 0D membrane, with 10, 40
        and 80 elements, and extrapolated from the last two; writes results/watertap_1d_optima.csv,
        keeping the rows of the other scenarios

Run it in the watertap environment (see ../README.md).
"""

import csv
import functools
import glob
import os
import sys
import time

from pyomo.environ import check_optimal_termination, value

from watertap.core.solvers import get_solver
from watertap.flowsheets.RO_with_energy_recovery import RO_with_energy_recovery as ro

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import reference  # noqa: E402
from ro_flowsheet import evaluate as evaluate_0d, quiet  # noqa: E402

RESULTS = os.path.join(HERE, "results")
ELEMENTS = (10, 20, 40, 80, 160, 320)
QUANTITIES = ["area", "lcow", "sec", "permeate_ppm", "flux_out", "flux_avg", "brine_pressure", "brine_salinity"]
CHECKED = ("watertap_lcow", "watertap_sec")


def evaluate(salinity, recovery, pressure, elements, solver=None):
    """Solves the membrane of the 1D flowsheet and returns the toy's quantities, or None.

    With 40 elements or more, IPOPT stops in restoration on the whole flowsheet: everything
    converges except the booster pump P2's work equation. The membrane, the only part that
    differs from the ODE model, is therefore solved alone, its inlet fixed at the feed it gets
    in the flowsheet (the whole feed at the pump pressure), and LCOW and SEC come from
    WaterTAP's flowsheet equations in closed form (reference.flowsheet). Where the whole
    flowsheet solves, its own LCOW and SEC are returned too, as a check of that closed form.
    """
    solver = solver or get_solver()
    original = ro.ReverseOsmosis1D
    ro.ReverseOsmosis1D = functools.partial(original, finite_elements=elements)
    try:
        m = ro.build(erd_type=ro.ERDtype.pressure_exchanger, RO_1D=True)
    finally:
        ro.ReverseOsmosis1D = original

    try:
        ro.set_operating_conditions(m, water_recovery=recovery, over_pressure_factor=1.3,
                                    salt_mass_conc=salinity * 1e-3, solver=solver, RO_1D=True)
        m.fs.P1.control_volume.properties_out[0].pressure.fix(pressure * 1e5)
        m.fs.RO.feed_side.properties[0, 0].pressure = pressure * 1e5
        ro.initialize_system(m, solver=solver)
        whole = solver.solve(m)
    except Exception:
        return None

    checked = {}
    if check_optimal_termination(whole):
        checked = dict(zip(CHECKED, (value(m.fs.costing.LCOW), value(m.fs.costing.specific_energy_consumption))))

    feed = m.fs.feed.properties[0]
    inlet = m.fs.RO.feed_side.properties[0, 0]
    for component in ("H2O", "NaCl"):
        inlet.flow_mass_phase_comp["Liq", component].fix(value(feed.flow_mass_phase_comp["Liq", component]))
    inlet.temperature.fix(value(feed.temperature))
    inlet.pressure.fix(pressure * 1e5)
    m.fs.RO.costing.deactivate()
    try:
        unit = solver.solve(m.fs.RO)
    except Exception:
        return None
    if not check_optimal_termination(unit):
        return None

    area = value(m.fs.RO.area)
    outlet = m.fs.RO.feed_side.properties[0, 1]
    row = {
        "elements": elements,
        "area": area,
        "flux_out": value(m.fs.RO.flux_mass_phase_comp[0, 1, "Liq", "H2O"]) * 3600,
        "brine_pressure": value(outlet.pressure) / 1e5,
        "brine_salinity": value(outlet.mass_frac_phase_comp["Liq", "NaCl"]) * 1e3,
        "permeate_salt": value(m.fs.RO.mixed_permeate[0].flow_mass_phase_comp["Liq", "NaCl"]) * 1e3,
    }
    row.update(reference.flowsheet(salinity, recovery, pressure, area, row["brine_salinity"],
                                   row["brine_pressure"], row["permeate_salt"]))
    row.update(checked)
    return row


def convergence(salinity, recovery, pressure):
    solver = get_solver()
    ode = reference.solve(salinity, recovery, pressure)
    if ode is None:
        print("The point is past the osmotic limit.")
        return 1

    rows = []
    print(f"WaterTAP ReverseOsmosis1D at {salinity} g/kg, recovery {recovery}, {pressure} bar")
    print(f"{'elements':>9s} " + " ".join(f"{q:>14s}" for q in QUANTITIES) + "   seconds")
    for elements in ELEMENTS:
        start = time.time()
        row = evaluate(salinity, recovery, pressure, elements, solver)
        seconds = time.time() - start
        if row is None:
            print(f"{elements:9d}  IPOPT failed ({seconds:.0f} s)")
            continue
        row["seconds"] = seconds
        rows.append(row)
        print(f"{elements:9d} " + " ".join(f"{row[q]:14.6f}" for q in QUANTITIES) + f"   {seconds:7.1f}")
        if CHECKED[0] in row:
            print(f"{'':9s}   whole flowsheet solved too: its LCOW {row['watertap_lcow']:.8f} and SEC "
                  f"{row['watertap_sec']:.8f}; the closed form differs by {row['lcow'] / row['watertap_lcow'] - 1:+.1e} "
                  f"and {row['sec'] / row['watertap_sec'] - 1:+.1e}")

    # Backward differences are first-order: twice the finest solution minus the next one removes
    # the leading error term.
    if len(rows) >= 2 and rows[-1]["elements"] == 2 * rows[-2]["elements"]:
        extrapolated = {q: 2 * rows[-1][q] - rows[-2][q] for q in QUANTITIES}
        print(f"{'extrap.':>9s} " + " ".join(f"{extrapolated[q]:14.6f}" for q in QUANTITIES))
    else:
        extrapolated = None
    print(f"{'ODE':>9s} " + " ".join(f"{ode[q]:14.6f}" for q in QUANTITIES))

    with open(os.path.join(RESULTS, "watertap_1d_convergence.csv"), "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["model", "salinity", "recovery", "pressure"] + QUANTITIES + ["seconds"]
                        + [f"{q}_relative_to_ode" for q in QUANTITIES] + list(CHECKED))
        for row in rows:
            writer.writerow([f"ReverseOsmosis1D_{row['elements']}", salinity, recovery, pressure]
                            + [f"{row[q]:.10g}" for q in QUANTITIES] + [f"{row['seconds']:.1f}"]
                            + [f"{row[q] / ode[q] - 1:.3e}" for q in QUANTITIES]
                            + [f"{row[k]:.10g}" if k in row else "" for k in CHECKED])
        if extrapolated:
            writer.writerow(["ReverseOsmosis1D_extrapolated", salinity, recovery, pressure]
                            + [f"{extrapolated[q]:.10g}" for q in QUANTITIES] + [""]
                            + [f"{extrapolated[q] / ode[q] - 1:.3e}" for q in QUANTITIES] + [""] * len(CHECKED))
        writer.writerow(["ODE_reference", salinity, recovery, pressure] + [f"{ode[q]:.10g}" for q in QUANTITIES]
                        + [""] + ["0"] * len(QUANTITIES) + [""] * len(CHECKED))
    return 0


OPTIMA_ELEMENTS = (10, 40, 80)


def optima(selected):
    """The toy's 0D membrane, WaterTAP's default 1D membrane (10 elements) and the extrapolation
    from 40 and 80 elements at OpenNN's DomainContraction answers (GeneticResponse's agree with
    them to about four digits), for the scenarios named or all. The rows of other scenarios
    already in the output stay. The 0D flowsheet gives no brine state."""
    solver = get_solver()
    rows = []
    for path in sorted(glob.glob(os.path.join(RESULTS, "ode_optima_*.csv"))):
        with open(path) as f:
            rows += [r for r in csv.DictReader(f)
                     if r["method"].startswith("DomainContraction") and (not selected or r["scenario"] in selected)]
    missing = set(selected) - {r["scenario"] for r in rows}
    if missing:
        print(f"No DomainContraction answer for {sorted(missing)}")

    path = os.path.join(RESULTS, "watertap_1d_optima.csv")
    kept = []
    if selected and os.path.exists(path):
        with open(path) as f:
            kept = [r for r in list(csv.reader(f))[1:] if r[0] not in selected]

    lines = []
    for row in rows:
        point = [float(row[k]) for k in ("salinity", "recovery", "pressure")]
        ode = {q: float(row[q]) for q in QUANTITIES}
        models = {"OpenNN_ODEModel": ode, "ReverseOsmosis0D": evaluate_0d(*point, solver)}
        for elements in OPTIMA_ELEMENTS:
            models[f"ReverseOsmosis1D_{elements}"] = evaluate(*point, elements, solver)
        coarse, fine = (models[f"ReverseOsmosis1D_{n}"] for n in OPTIMA_ELEMENTS[-2:])
        if coarse and fine:
            models["ReverseOsmosis1D_extrapolated"] = {q: 2 * fine[q] - coarse[q] for q in QUANTITIES}

        print(f"\n{row['scenario']} {row['method']}: {point[0]:g} g/kg, recovery {point[1]:.4f}, {point[2]:.3f} bar")
        for label, values in models.items():
            if values is None:
                print(f"  {label:30s} IPOPT failed")
                lines.append([row["scenario"], row["method"], label] + point + [""] * 2 * len(QUANTITIES))
                continue
            lines.append([row["scenario"], row["method"], label] + point
                         + [f"{values[q]:.10g}" if q in values else "" for q in QUANTITIES]
                         + [f"{values[q] / ode[q] - 1:.3e}" if q in values else "" for q in QUANTITIES])
            print(f"  {label:30s} area {values['area']:9.3f} ({values['area'] / ode['area'] - 1:+.2%})"
                  f"  lcow {values['lcow']:.5f} ({values['lcow'] / ode['lcow'] - 1:+.2%})"
                  f"  flux_out {values['flux_out']:7.3f}  ppm {values['permeate_ppm']:6.1f}", flush=True)

    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["scenario", "method", "model", "salinity", "recovery", "pressure"] + QUANTITIES
                        + [f"{q}_relative_to_ode" for q in QUANTITIES])
        writer.writerows(sorted(kept + lines, key=lambda line: line[0]))
    return 0


def main():
    quiet()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "convergence":
        point = [float(v) for v in sys.argv[2:5]] if len(sys.argv) == 5 else [35.0, 0.5, 60.0]
        return convergence(*point)
    if command == "optima":
        return optima(sys.argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
