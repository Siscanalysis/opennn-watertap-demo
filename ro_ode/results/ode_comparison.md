# OpenNN optima on the ODE model, solved again by reference.py

Each OpenNN answer is solved again with the exact-flux reference; the largest relative difference between OpenNN's stored outputs and that solve is 9.3e-07. The objective column is the relative difference from scipy's SLSQP optimum on the reference (LCOW or SEC: positive is worse; S5's recovery: negative is worse). The constraint column gives the most violated limit of the scenario, relative to the limit, or met; OpenNN accepts a value past a limit by up to 10⁻⁶ of it, the numeric tolerance of its response optimization. The times are those of one optimizer run each, with several runs sharing the laptop's four cores.

| Scenario | Source | Recovery | Pressure, bar | LCOW, $/m³ | SEC, kWh/m³ | Permeate, ppm | Outlet flux, kg/m²/h | Average flux, kg/m²/h | Area, m² | Objective vs SLSQP | Constraints |
|---|---|---|---|---|---|---|---|---|---|---|---|
| S1_fixed_recovery | scipy SLSQP on reference.py (8 s) | 0.5000 | 69.02 | 0.43522 | 2.5813 | 333.5 | 7.137 | 23.44 | 75.69 |  | met |
| S1_fixed_recovery | OpenNN DomainContraction (431 s) | 0.5000 | 69.02 | 0.43522 | 2.5812 | 333.6 | 7.133 | 23.44 | 75.70 | +1.1e-08 | met |
| S1_fixed_recovery | OpenNN GeneticResponse (540 s) | 0.5000 | 69.02 | 0.43522 | 2.5813 | 333.5 | 7.136 | 23.44 | 75.69 | +1.3e-10 | met |
| S2_free_recovery | scipy SLSQP on reference.py (58 s) | 0.3916 | 61.72 | 0.42411 | 2.4164 | 294.4 | 11.040 | 23.15 | 60.04 |  | met |
| S2_free_recovery | OpenNN DomainContraction (774 s) | 0.3916 | 61.71 | 0.42411 | 2.4163 | 294.5 | 11.034 | 23.14 | 60.06 | +2.3e-08 | met |
| S2_free_recovery | OpenNN GeneticResponse (552 s) | 0.3915 | 61.70 | 0.42411 | 2.4161 | 294.5 | 11.036 | 23.14 | 60.04 | +8.6e-08 | met |
| S3_min_energy_design_flux | scipy SLSQP on reference.py (56 s) | 0.3500 | 57.15 | 0.42803 | 2.3163 | 321.6 | 9.769 | 20.00 | 62.10 |  | met |
| S3_min_energy_design_flux | OpenNN DomainContraction, 20 iterations of 100 points (782 s) | 0.3500 | 57.15 | 0.42803 | 2.3163 | 321.6 | 9.770 | 20.00 | 62.10 | +8.2e-06 | met |
| S3_min_energy_design_flux | OpenNN GeneticResponse, 20 iterations of 100 points (228 s) | 0.3501 | 57.16 | 0.42803 | 2.3163 | 321.6 | 9.767 | 20.00 | 62.11 | +2.4e-05 | met |
| S4_high_salinity | scipy SLSQP on reference.py (91 s) | 0.3500 | 70.00 | 0.48749 | 2.7968 | 389.4 | 9.559 | 21.10 | 58.69 |  | met |
| S4_high_salinity | OpenNN DomainContraction, 20 iterations of 100 points (778 s) | 0.3504 | 69.99 | 0.48751 | 2.7962 | 390.3 | 9.507 | 21.06 | 58.89 | +3.6e-05 | met |
| S4_high_salinity | OpenNN GeneticResponse, 20 iterations of 100 points (361 s) | 0.3500 | 70.00 | 0.48749 | 2.7968 | 389.4 | 9.559 | 21.10 | 58.69 | -2.3e-10 | met |
| S5_max_recovery_budget | scipy SLSQP on reference.py (58 s) | 0.4712 | 66.72 | 0.43000 | 2.5226 | 321.9 | 8.153 | 23.32 | 71.71 |  | met |
| S5_max_recovery_budget | OpenNN DomainContraction (2745 s) | 0.4712 | 66.69 | 0.43000 | 2.5215 | 322.5 | 8.119 | 23.27 | 71.86 | -3.1e-06 | lcow -5.2e-07 |
| S5_max_recovery_budget | OpenNN GeneticResponse (1514 s) | 0.4711 | 66.78 | 0.42999 | 2.5243 | 320.9 | 8.208 | 23.39 | 71.48 | -8.9e-05 | met |
| S5_max_recovery_budget | OpenNN DomainContraction, 20 iterations of 100 points (307 s) | 0.4712 | 66.67 | 0.43000 | 2.5209 | 322.7 | 8.104 | 23.25 | 71.92 | -4.1e-05 | met |
| S5_max_recovery_budget | OpenNN GeneticResponse, 20 iterations of 100 points (190 s) | 0.4711 | 66.87 | 0.43000 | 2.5273 | 319.4 | 8.301 | 23.51 | 71.11 | -1.2e-04 | met |
| S6_pareto_lcow_recovery | OpenNN DomainContraction, advised point (887 s) | 0.5245 | 71.17 | 0.44116 | 2.6394 | 345.8 | 6.233 | 23.48 | 79.27 |  | met |
| S6_pareto_lcow_recovery | OpenNN GeneticResponse, advised point (583 s) | 0.5195 | 70.78 | 0.43983 | 2.6291 | 341.8 | 6.477 | 23.57 | 78.22 |  | met |

## S6: the fronts against the true front

The true front is the minimum LCOW at each recovery from 0.35 to 0.60 in steps of 0.01, and of 0.001 above 0.59 where the pump limit starts to bind (`reference.py front`, SLSQP), interpolated by a cubic spline. Feasible means within every limit of S6 as OpenNN solved the point again at the reference tolerance. A recovery higher by 10⁻⁵ keeps a costlier point on a front, so the worst gaps sit at the maximum-recovery end.

| Method | Front points | Recovery range | Feasible | LCOW above the true front: median | worst | best |
|---|---|---|---|---|---|---|
| DomainContraction | 100 | 0.3923 to 0.6000 | 100 | +0.0034% | +1.3615% | +0.0000% |
| GeneticResponse | 100 | 0.3919 to 0.6000 | 100 | +0.0010% | +0.0482% | -0.0001% |
