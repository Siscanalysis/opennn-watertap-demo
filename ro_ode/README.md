# Reverse osmosis as an ODE: OpenNN's ODEModel on the toy's scenarios

The reverse osmosis toy ([../README.md](../README.md)) samples WaterTAP, trains an OpenNN network on the samples and optimizes the network. This folder optimizes the physics directly. The membrane module of the same flowsheet is written as an ordinary differential equation along the module, OpenNN's `ODEModel` solves it, and OpenNN's response optimization runs the toy's scenarios on it. There is no dataset, no training and no surrogate error: each evaluation is an ODE solve of about 14 ms.

It is also a test of `ODEModel` on a real problem:

- Two fast states make the system stiff, so the automatic method has to switch from Dormand–Prince to Radau IIA.
- The end of the integration is an input (the recovery).
- Part of the input box has no solution, past the osmotic limit (16 of the 60 points of the solver check), and those points must fail cleanly.

## Why the membrane

In WaterTAP's `RO_with_energy_recovery`, everything but the membrane is algebraic: the pumps, the pressure exchanger, the mixers and the costing are closed-form functions of the membrane outlet. Along the membrane, water, salt and pressure change continuously. WaterTAP models that in two ways:

- `ReverseOsmosis0D`, which the toy uses, evaluates the fluxes at the inlet and the outlet and applies their average to the whole area.
- `ReverseOsmosis1D` divides the module into finite elements (10 by default) with backward differences.

The ODE is the limit of the 1D model as its elements multiply, and `watertap_1d.py` shows WaterTAP approaching it.

The dynamic BSM2 plant ([../bsm2_dynamic](../bsm2_dynamic/README.md)) does not fit one `ODEModel`. It has hundreds of states: 13 ASM1 components in each of five reactors, a ten-layer settler and ADM1's digester. It is driven by a 609-day influent file at 15-minute resolution, and its digester pH is an algebraic equation. An `ODEModel` takes its derivatives as expressions of its inputs, its states and the time, with no data series and no algebraic equations.

## The model

| Variable | Kind | Unit | Range |
|---|---|---|---|
| `salinity` | input | g/kg (NaCl mass fraction × 1000) | 25 to 45 |
| `recovery` | input, and the end of the integration | water mass recovery | 0.35 to 0.60 |
| `pressure` | input, at the pump outlet | bar | 30 to 85 |
| `area` | state | m² | |
| `brine_salinity` | state | g/kg | |
| `brine_pressure` | state | bar | |
| `permeate_salt` | state | g/s | |
| `interface_conc` | fast state: NaCl at the membrane surface | kg/m³ | |
| `local_permeate` | fast state: NaCl in the permeate made at that point | g/kg | |

The outputs are the states at the module outlet. The toy's quantities (`lcow`, `sec`, `permeate_ppm`, `flux_out`, `flux_avg`) are expressions of the inputs and these outputs, and the scenarios use them directly as objectives and constraints.

The independent variable is the water recovery r: the permeate water made between the inlet and a point, over the feed water F_w0. Along the module dF_w = −J_w W dx = −F_w0 dr, so

```
d area/dr           = F_w0/J_w
d brine_salinity/dr = (1 − w_b)(w_b − w_p)/((1 − r)(1 − w_p))         (× 1000 in g/kg)
d brine_pressure/dr = (dP/dx) F_w0/(W J_w)
d permeate_salt/dr  = F_w0 w_p/(1 − w_p)
```

with the water flux J_w = A ρ_s [(P − P_p) − (π(w_i) − π(w_p))]. WaterTAP closes the fluxes with two algebraic equations at each point, concentration polarization and solution-diffusion:

```
C_i = C_b e − ρ_s w_p/(1 − w_p) (e − 1),   e = exp(J_w/(ρ_s K))
w_p = J_s/(J_w + J_s),                      J_s = B (C_i − C_p)
```

An ODE has no algebraic equations, so the interface concentration and the local permeate are states that relax onto them at the rate λ = 10⁸:

```
d interface_conc/dr = λ (C_b e − ρ_s w_p/(1 − w_p) (e − 1) − C_i)
d local_permeate/dr = λ (J_s/(J_w + J_s) − w_p)
```

They follow the algebraic solution with a lag of order (dC_i/dr)/λ. Every correlation and constant is WaterTAP 1.8.0's:

- the NaCl property package: density, viscosity, diffusivity and osmotic coefficient;
- the spacer-filled channel: its Sherwood and friction-factor correlations;
- the membrane: A = 4.2·10⁻¹² m/(s·Pa), B = 3.5·10⁻⁸ m/s;
- pump efficiencies of 0.8, a pressure exchanger efficiency of 0.95, and `WaterTAPCosting`.

`main.cpp` writes them out as expressions.

## Running

`ODEModel` is in OpenNN `dev` from `badebab8b` (2026-12-14), a development commit not yet on GitHub. OpenNN 26.0.3 does not have it. The results here were made with that commit. To build:

```
set OPENNN_SOURCE_DIR=<an OpenNN source tree with ODEModel>
ro_ode\build.bat
```

`build.bat` builds OpenNN together with `ro_ode.exe` in `ro_ode\build` (or `BUILD_DIR`), as `../model/build.bat` does: about 10 minutes the first time. The other steps run in `ro_ode`, with the `watertap` environment's Python. The times are from this laptop (i7-8550U, 4 cores), with up to eight of these runs side by side:

| Step | Command | Writes | Time |
|---|---|---|---|
| Solver check | `ro_ode check .` | `results/ode_points.csv`, `results/ode_solver_study.csv` | 2 s |
| Python reference | `python reference.py check`, and again with `--single` | `results/reference_check.csv`, `results/reference_check_single.csv` | 30 s each |
| Optimize | `ro_ode optimize . [scenario ...] [--iterations N] [--points N]` | `results/ode_optima_<scenario>.csv`, `results/ode_pareto_S6_*.csv` | 7 to 46 min per scenario and optimizer; S3 and S4, at 100 points, 4 to 13 min |
| SLSQP optima | `python reference.py optimize [scenario ...]` | `results/reference_optima_<scenario>.csv` | 8 to 91 s per scenario |
| True S6 front | `python reference.py front` | `results/reference_front.csv` | 3 min |
| Comparison | `python reference.py compare` | `results/ode_comparison.md` | 5 s |
| WaterTAP membranes | `python watertap_1d.py convergence`, then `python watertap_1d.py optima [scenario ...]` | `results/watertap_1d_convergence.csv`, `results/watertap_1d_optima.csv` | 17 min, then 2 to 3 min per answer |
| Profile | `ro_ode trajectory . 35 0.5 60` | `results/ode_trajectory.csv` | under 1 s |

`ro_ode optimize .` runs all six scenarios in turn. `--iterations` and `--points` set the budget, 20 iterations of 1000 points by default and of 100 points for S3 and S4 (see Verification); a budget other than 20 iterations of 1000 points is added to the method's name, as in `DomainContraction_20x100`. The optimizers repair one candidate at a time, so each scenario runs on one core, and naming one scenario per process (`ro_ode optimize . S1_fixed_recovery`, and so on) runs them side by side. The search solves the model at a relative tolerance of 10⁻⁶, and each answer is solved again at 10⁻⁸ for the results.

## Verification

### The solver against an exact-flux reference

`reference.py` solves the same equations in Python, with one difference: at each point it solves the fluxes exactly from WaterTAP's two algebraic equations (scipy's `root`), and it integrates the module along the recovery with DOP853 at a relative tolerance of 10⁻¹¹.

On the grid of `ro_ode check` (25, 35 and 45 g/kg; recovery 0.35 to 0.6; 50 to 80 bar), 44 of the 60 points solve in both and the other 16 fail in both. Those 16 lie past the osmotic limit, where the flux falls to zero before the recovery is reached: for example 35 g/kg at 50 bar from recovery 0.45 up. `ODEModel` stops them with `MinimumStep`, and the optimizers see NaN outputs.

Over the 44 points, the largest relative difference is 9.5·10⁻⁷, in the local permeate. For the area, LCOW and SEC it is 4.3·10⁻⁷, 2.6·10⁻⁷ and 1.3·10⁻⁷. Two effects account for all of it:

1. OpenNN's expression parser stores numbers in single precision, though it computes in double. `reference.py check --single` rounds the reference's constants the same way, and the largest differences halve.
2. The fast states lag the algebraic solution by O(1/λ).

At the check point (35 g/kg, recovery 0.5, 60 bar), extrapolating λ = 10⁸ and 10⁹ to λ → ∞ removes the lag. The result then matches the reference with single-precision constants to 5·10⁻¹¹ or better in all eleven quantities:

| Quantity | OpenNN, λ = 10⁸ | OpenNN, extrapolated to λ → ∞ | Reference, single-precision constants | Reference, double-precision constants |
|---|---|---|---|---|
| area, m² | 199.3449837610 | 199.3449837810 | 199.3449837800 | 199.3450452160 |
| permeate salt, g/s | 0.4183388474 | 0.4183389293 | 0.4183389293 | 0.4183390609 |
| local permeate, g/kg | 8.3927252772 | 8.3927264977 | 8.3927264978 | 8.3927305662 |
| LCOW, $/m³ | 0.5308127657 | 0.5308127659 | 0.5308127659 | 0.5308128297 |
| outlet flux, kg/m²/h | 0.9222975101 | 0.9222976295 | 0.9222976296 | 0.9222971278 |

At λ = 10⁸ the lag is 10⁻¹⁰ in the area, LCOW and SEC, and 1 to 2·10⁻⁷ in the salt passage and the outlet flux.

### The solver at the check point

| Variant | Steps (of them Radau IIA) | Derivative evaluations | Jacobians | Time, ms | Area, m² |
|---|---|---|---|---|---|
| automatic, relative tolerance 10⁻⁸ (the model) | 244 (189), 2 switches | 2106 | 113 | 14.0 | 199.344983761 |
| Radau IIA only | 296 (296) | 2525 | 117 | 16.4 | 199.344983761 |
| Dormand–Prince only | stops at the 5000-step limit | 30001 | | 143 | |
| automatic, 10⁻⁶ (the optimizers' search) | 106 (77) | 935 | 55 | 12.5 | 199.344983908 |
| automatic, 10⁻¹⁰ | 683 (567) | 5555 | 266 | 56.1 | 199.344983760 |

From λ = 10⁴ to 10⁹ the automatic method takes 242 to 245 steps, so the stiffness costs nothing, and the area converges as 1/λ: 1.4·10⁻⁶ from the limit at λ = 10⁴, 10⁻¹⁰ at 10⁸. Times are of single solves and vary by a few milliseconds. The whole grid of 60 points takes 1.6 s, 0.9 s of it on the 16 points past the osmotic limit, which the solver chases down to its minimum step.

### WaterTAP's membranes at the check point

`watertap_1d.py convergence` builds the toy's flowsheet with `ReverseOsmosis1D` and more and more elements. From 40 elements, IPOPT stops in restoration on the whole flowsheet: everything converges except the booster pump's work equation. The membrane, the only part that differs from the ODE, is therefore solved alone with its inlet fixed, and LCOW and SEC come from the flowsheet's equations in closed form (`reference.flowsheet`). Where the whole flowsheet solves (10 and 20 elements), its own LCOW and SEC match that closed form to 3·10⁻⁹. The 0D row is the toy's `ro_flowsheet.evaluate(35, 0.5, 60)`.

| Membrane | Area, m² | LCOW, $/m³ | Permeate, ppm | Outlet flux, kg/m²/h | Average flux, kg/m²/h | Solve |
|---|---|---|---|---|---|---|
| `ReverseOsmosis0D` (the toy) | 94.84 | 0.41626 | 366 | 1.338 | 18.71 | |
| `ReverseOsmosis1D`, 10 elements (the default) | 284.28 | 0.62474 | 1209 | 0.690 | 6.24 | 64 s |
| 20 elements | 232.81 | 0.56778 | 993 | 0.820 | 7.62 | 31 s |
| 40 elements | 214.60 | 0.54766 | 915 | 0.874 | 8.27 | 59 s |
| 80 elements | 206.66 | 0.53889 | 880 | 0.899 | 8.59 | 136 s |
| 160 elements | 202.93 | 0.53477 | 864 | 0.911 | 8.74 | 255 s |
| 320 elements | 201.12 | 0.53277 | 856 | 0.917 | 8.82 | 462 s |
| extrapolated from 160 and 320 elements | 199.309 | 0.530773 | 847.94 | 0.92237 | 8.9007 | |
| extrapolated from 80, 160 and 320 elements | 199.346 | 0.530814 | 848.09 | 0.92230 | 8.9005 | |
| the ODE | 199.345 | 0.530813 | 848.09 | 0.92230 | 8.9005 | 14 ms |

The 1D error halves with each doubling of the elements (the ratios approach 2.00), as backward differences are first order. Twice the 320-element value minus the 160-element one cancels that first-order term and lands within 2·10⁻⁴ of the ODE. Repeating the step on the extrapolations from 80/160 and 160/320, (4 E₃₂₀ − E₁₆₀)/3, cancels the second-order term too, and lands within 5·10⁻⁶ in all eight quantities of `results/watertap_1d_convergence.csv`. So the ODE is WaterTAP's own membrane model, taken to the continuum. With WaterTAP's default of 10 elements, this point needs 43% more membrane than the continuous module. The 0D membrane of the toy errs the other way and needs 52% less.

The trajectory at this point (`ro_ode trajectory . 35 0.5 60`, `results/ode_trajectory.csv`) shows why the 0D membrane is so far off. The flux falls from 35.8 kg/m²/h near the inlet to 0.92 at the outlet, and the last tenth of the recovery, from 0.45 to 0.5, takes half the membrane (100 to 199 m²). The 0D membrane averages the two ends, 18.7 kg/m²/h, where the true mean is 8.9, so it finds half the area. The first row of the trajectory holds the starting guesses of the two fast states, which reach the algebraic solution within about 10⁻⁷ of recovery.

## Scenarios

The scenarios are the toy's (`../model/main.cpp`), each with the limits of WaterTAP's `optimize_set_up`: permeate ≤ 500 ppm, outlet flux ≥ 1 kg/m²/h and pumps ≤ 80 bar. The toy's domain guard and margins protect a network's training domain and its error. An exact model needs neither, so S2b and the `_margin` runs are left out.

| | Problem |
|---|---|
| S1 | 35 g/kg, recovery 0.5, minimum LCOW. This is WaterTAP's own `optimize_set_up` problem. |
| S2 | 35 g/kg, minimum LCOW, with recovery and pressure free. |
| S3 | 35 g/kg, minimum SEC with average flux ≥ 20 kg/m²/h. |
| S4 | 44 g/kg, minimum LCOW with a 70 bar pump. |
| S5 | 35 g/kg, maximum recovery with LCOW ≤ 0.430 $/m³. |
| S6 | 35 g/kg, minimum LCOW and maximum recovery (a Pareto front of 100 points). |

S5's budget is 1.4% above the continuous module's minimum LCOW (S2, 0.4241 $/m³), as the toy's 0.420 is 1.3% above its own minimum (0.4147).

Each scenario runs with `DomainContraction` and `GeneticResponse` at the toy's settings: 20 iterations of 1000 points, seed 1. S3 and S4 take 100 points per iteration, their default in `main.cpp`, as at 1000 points `DomainContraction` had not finished either of them after 1 h 36 min. S5 ran at both budgets (the second with `--points 100`). The reference optimum is scipy's SLSQP on `reference.py`, started from the best feasible point of a grid of 11 recoveries by 9 pressures. The true S6 front is the minimum LCOW at 35 recoveries from 0.35 to 0.60.

## Results

The values are `reference.py`'s at each answer. `results/ode_comparison.md` has both optimizers' answers in full; `results/watertap_1d_optima.csv` has WaterTAP's membranes at each `DomainContraction` answer. The OpenNN columns give the objective's relative difference from SLSQP's optimum: positive is worse for LCOW and SEC, negative for S5's recovery (for S6, the LCOW's median distance above the true front). Every OpenNN answer meets every limit of its scenario. One does so only within OpenNN's tolerance, which accepts a value past a limit by up to 10⁻⁶ of the limit: S5's full-budget `DomainContraction` answer, whose LCOW is 5·10⁻⁷ over the budget. S3 and S4 end at the box's lowest recovery, 0.35, and S4 also at its 70 bar pump.

| | SLSQP on the ODE | OpenNN `DomainContraction` | OpenNN `GeneticResponse` | The toy: WaterTAP 0D optimum |
|---|---|---|---|---|
| S1 LCOW | 0.435220 (69.02 bar) | +1·10⁻⁸ (69.02 bar) | +1·10⁻¹⁰ (69.02 bar) | 0.4155 (58.46 bar) |
| S2 LCOW | 0.424110 (r 0.392, 61.72 bar) | +2·10⁻⁸ (r 0.392, 61.71 bar) | +9·10⁻⁸ (r 0.392, 61.70 bar) | 0.4147 (r 0.521, 60.7 bar) |
| S3 SEC, 20 iterations of 100 points | 2.316284 (r 0.350, 57.15 bar) | +8·10⁻⁶ (r 0.350, 57.15 bar) | +2·10⁻⁵ (r 0.350, 57.16 bar) | 2.2843 (r 0.35, 56.0 bar) |
| S4 LCOW, 20 iterations of 100 points | 0.487489 (r 0.350, 70.00 bar) | +4·10⁻⁵ (r 0.350, 69.99 bar) | −2·10⁻¹⁰ (r 0.350, 70.00 bar) | 0.4702 (r 0.476, 70 bar) |
| S5 recovery | 0.471191 (66.72 bar) | −3·10⁻⁶ (66.69 bar) | −9·10⁻⁵ (66.78 bar) | 0.5709 (with the toy's budget, 0.420) |
| S5 recovery, 20 iterations of 100 points | | −4·10⁻⁵ (66.67 bar) | −1·10⁻⁴ (66.87 bar) | |
| S6 front | the minimum LCOW at each recovery | 100 of 100 points feasible, +3·10⁻⁵ (worst +1.4%) | 100 of 100 feasible, +1·10⁻⁵ (worst +0.05%) | (WaterTAP's minimum LCOW at each recovery) |

The worst S6 points are the fronts' maximum-recovery ends, where a recovery higher by 10⁻⁵ keeps a costlier point on the front.

**WaterTAP's membranes at OpenNN's answers.** At each `DomainContraction` answer, the area and LCOW of WaterTAP's membranes, relative to the ODE:

| Answer | ODE area, m² | 0D (the toy) | 1D, 10 elements (the default) | 1D, extrapolated from 40 and 80 elements |
|---|---|---|---|---|
| S1 | 75.70 | −12.3% (LCOW −2.1%) | +10.5% (LCOW +1.9%) | −0.03% (LCOW −0.005%) |
| S2 | 60.06 | −5.6% (−0.9%) | +6.7% (+1.3%) | −0.01% (−0.002%) |
| S3, 20 iterations of 100 points | 62.10 | −6.0% (−1.2%) | +6.7% (+1.6%) | −0.01% (−0.003%) |
| S4, 20 iterations of 100 points | 58.89 | −8.1% (−1.5%) | +7.4% (+1.5%) | −0.01% (−0.003%) |
| S5 | 71.86 | −10.1% (−1.7%) | +9.4% (+1.8%) | −0.02% (−0.004%) |
| S6, advised point | 79.27 | −14.6% (−2.4%) | +11.6% (+2.1%) | −0.03% (−0.006%) |

**The continuous module against the toy's 0D membrane.** The minimum LCOW at each recovery, at 35 g/kg with the S6 limits: WaterTAP 0D from the toy (`../results/watertap_lcow_by_recovery.csv`), the continuous module from `results/reference_front.csv`:

| Recovery | 0D: pressure, outlet flux, LCOW | Continuous: pressure, outlet flux, LCOW | LCOW, continuous over 0D |
|---|---|---|---|
| 0.35 | 58.2 bar, 10.9 kg/m²/h, 0.42243 | 59.7 bar, 12.5 kg/m²/h, 0.42576 | +0.8% |
| 0.40 | 59.8 bar, 8.2, 0.41865 | 62.2 bar, 10.7, 0.42418 | +1.3% |
| 0.45 | 61.1 bar, 5.0, 0.41792 | 65.2 bar, 8.9, 0.42726 | +2.2% |
| 0.50 | 58.5 bar, 1.0 (limit), 0.41551 | 69.0 bar, 7.1, 0.43522 | +4.7% |
| 0.55 | 64.2 bar, 1.0 (limit), 0.41642 | 73.9 bar, 5.5, 0.44901 | +7.8% |
| 0.60 | 71.6 bar, 1.0 (limit), 0.42859 | 80.0 bar (limit), 3.8, 0.47058 | +9.8% |

On the continuous module, the toy's S1 optimum (recovery 0.5, 58.46 bar) needs 283 m² rather than 101 and costs 0.616 $/m³ rather than 0.4155. It breaks the permeate limit (1171 ppm) and the outlet-flux limit (0.56 kg/m²/h).

## What it shows

1. **OpenNN's optimizers reach the optimum of a physical model, not only of a network.** They work from the model's expressions alone, with no gradients and no surrogate. Against SLSQP on the exact-flux reference, S1 and S2 come within 10⁻⁷ of the minimum LCOW, S5 within 10⁻⁴ of the maximum recovery, and S3 and S4, at a tenth of the points, within 4·10⁻⁵. Every answer meets every limit (S5's full-budget `DomainContraction` answer within OpenNN's tolerance), and the S6 fronts lie within 0.003% (median) of the true front.
2. **The membrane model moves the optimum more than any surrogate error did.** The toy's network lands within 0.65% of WaterTAP 0D's optima, but the 0D membrane itself averages the inlet and outlet fluxes. Near the osmotic limit, where the outlet flux collapses, that average doubles the mean flux: 18.7 against 8.9 kg/m²/h at the check point. On the continuous module:
   - The toy's S1 optimum breaks the permeate and outlet-flux limits, and costs 48% more than the 0D says.
   - The outlet-flux limit, active at every 0D optimum from recovery 0.5 up, is active nowhere. As the outlet nears the osmotic limit the area needed grows without bound, so the cost optimum keeps 4 to 12 kg/m²/h at the outlet.
   - The minimum LCOW at each recovery is 0.8 to 9.8% above the 0D's, at 1.5 to 10.6 bar more, and the free-recovery optimum (S2) moves from recovery 0.521 to 0.392.

   WaterTAP's default 1D membrane errs the other way: 7 to 12% too much area at OpenNN's answers, and 43% at the check point.
3. **Stiffness detection is what makes the ODE usable.** At the check point, Dormand–Prince alone runs into the 5000-step limit. The automatic method spends three quarters of its steps in Radau IIA, and its cost does not change from λ = 10⁴ to 10⁹.
4. **The price is time.** A solve takes 10 to 15 ms, and 40 to 180 ms for a point past the osmotic limit. Both optimizers repair one candidate at a time, and each repair solves the model again for its Jacobians. At 20 iterations of 1000 points, the toy's budget for all but S3 and S4, an optimizer takes 7 to 15 minutes on S1, S2 and S6 and 25 to 46 minutes on S5, and `DomainContraction` had not finished S3 or S4 after 1 h 36 min. Two things slow them down. S3's average flux and S5's LCOW budget are output limits active at the optimum, so as the search closes in, more of its candidates fall just outside and need a repair. At S4's 44 g/kg and 70 bar, 82 of a grid of 99 points lie past the osmotic limit, where solves fail slowly, and only 2 meet the output limits (at 35 g/kg and 80 bar, 47 and 37). `DomainContraction` draws up to 20 batches for a local domain and still collects fewer feasible points than it asks for. At 20 iterations of 100 points, S3 to S5 take 3 to 13 minutes and still land within 1.2·10⁻⁴ of SLSQP. The toy's network runs all its scenarios in 2 minutes. SLSQP on the Python reference needs 8 to 91 s, but only because the problem is smooth and two-dimensional, and SLSQP starts from a grid.

## Files

| Path | Contents |
|---|---|
| `main.cpp` | the model as expressions, the solver check, the scenarios and the trajectory |
| `CMakeLists.txt`, `build.bat` | builds `ro_ode.exe` with OpenNN from `OPENNN_SOURCE_DIR` |
| `reference.py` | the same equations in Python with exact fluxes; the SLSQP optima, the true S6 front and the comparison |
| `watertap_1d.py` | WaterTAP's `ReverseOsmosis1D` and the toy's `ReverseOsmosis0D` at the same points |
| `results/` | outputs of the runs on 2026-12-14 |
