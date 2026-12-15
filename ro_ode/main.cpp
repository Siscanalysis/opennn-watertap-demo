// Water treatment toy example, ODE version: the reverse osmosis module of the WaterTAP flowsheet
// (RO_with_energy_recovery with a pressure exchanger, as in ../ro_flowsheet.py) written as an
// ordinary differential equation along the membrane, solved by OpenNN's ODEModel and optimized
// with the scenarios of the surrogate in ../model/main.cpp.
//
//   ro_ode check      <root>   solves a grid of operating points, writes <root>/results/ode_points.csv,
//                              and the relaxation and method study to <root>/results/ode_solver_study.csv
//   ro_ode optimize   <root> [scenario ...] [--iterations N] [--points N]
//                              runs the scenarios (all, or those named), each writing
//                              <root>/results/ode_optima_<scenario>.csv; the optimizers repair one
//                              point at a time, so scenarios run side by side in separate processes.
//                              The toy's budget is 20 iterations of 1000 points, and of 100 points
//                              for S3 and S4.
//   ro_ode trajectory <root> <salinity> <recovery> <pressure> [points]
//                              writes the profile along the module to <root>/results/ode_trajectory.csv
//
// Inputs:  salinity (g/kg), recovery (-), pressure (pump outlet, bar)
// Outputs: the states of the module at its outlet: area (m2), brine_salinity (g/kg),
//          brine_pressure (bar), permeate_salt (g/s), interface_conc (NaCl at the membrane
//          surface, kg/m3) and local_permeate (NaCl in the permeate made at the outlet, g/kg).
// The quantities of the surrogate (lcow, sec, permeate_ppm, flux_out, flux_avg) are expressions
// of these inputs and outputs, written out below; the scenarios use them as objectives and
// constraints.
//
// Every equation and constant is WaterTAP 1.8.0's: the NaCl property package, the membrane channel
// correlations, the solution-diffusion fluxes with concentration polarization, the pressure
// exchanger, the pumps and WaterTAPCosting. Only the membrane differs. ReverseOsmosis0D averages
// the inlet and outlet fluxes and ReverseOsmosis1D takes 10 backward-difference elements by
// default; here the module is continuous. reference.py solves the same equations in Python with
// the fluxes solved exactly at every point, and watertap_1d.py shows ReverseOsmosis1D approaching
// this model as its elements multiply.
//
// The independent variable t is the water recovery r: the permeate water made between the module
// inlet and a point, over the feed water F_w0. Along the module dF_w = -J_w W dx = -F_w0 dr, so
//
//   d area/dr           = F_w0/J_w
//   d brine_salinity/dr = (1 - w_b)(w_b - w_p)/((1 - r)(1 - w_p))          (x1000 in g/kg)
//   d brine_pressure/dr = (dP/dx) F_w0/(W J_w)
//   d permeate_salt/dr  = F_w0 w_p/(1 - w_p)                               (J_s = J_w w_p/(1 - w_p))
//
// with the water flux J_w = A rho_s [(P - P_p) - (pi(w_i) - pi(w_p))]. WaterTAP closes the fluxes
// with algebraic equations at each point: the interface concentration
//   C_i = C_b e - rho_s w_p/(1 - w_p) (e - 1),   e = exp(J_w/(rho_s K)),
// and the local permeate w_p = J_s/(J_w + J_s) with J_s = B (C_i - C_p). An ODE model has no
// algebraic equations, so C_i and w_p are states that relax onto them at the rate lambda:
//
//   d interface_conc/dr = lambda (C_b e - rho_s w_p/(1 - w_p) (e - 1) - C_i)
//   d local_permeate/dr = lambda (J_s/(J_w + J_s) - w_p)
//
// They follow the algebraic solution with a lag of order (dC_i/dr)/lambda, which check measures.
// The fast states make the problem stiff, and the automatic method sees it: Dormand-Prince would
// need steps of about 1/lambda, Radau IIA does not.

#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <optional>
#include <sstream>
#include <tuple>

#include "opennn/core/random_utilities.h"
#include "opennn/response_optimization/domain_contraction.h"
#include "opennn/response_optimization/genetic_response.h"
#include "opennn/response_optimization/model.h"
#include "opennn/response_optimization/response_optimization.h"

using namespace opennn;

namespace
{

// WaterTAP's RO_with_energy_recovery: feed 1e-3 m3/s at 25 C and 1 atm, the membrane and channel
// of set_operating_conditions, pump efficiencies 0.8 and a pressure exchanger efficiency of 0.95.

constexpr double FEED_FLOW = 1e-3;
constexpr double ATMOSPHERE = 101325.0;
constexpr double WATER_PERMEABILITY = 4.2e-12;
constexpr double SALT_PERMEABILITY = 3.5e-8;
constexpr double SOLVENT_DENSITY = 1000.0;
constexpr double CHANNEL_HEIGHT = 1e-3;
constexpr double SPACER_POROSITY = 0.85;
constexpr double WIDTH = 5.0;
constexpr double PUMP_EFFICIENCY = 0.8;
constexpr double EXCHANGER_EFFICIENCY = 0.95;

// Osmotic pressure pi = 2 phi m rho_w R T with the molality m = w/((1 - w) M_NaCl), rho_w = 1000 kg/m3.

constexpr double OSMOTIC_FACTOR = 2.0*1000.0*8.314462618*298.15/58.44e-3;

constexpr double HYDRAULIC_DIAMETER =
    4.0*SPACER_POROSITY/(2.0/CHANNEL_HEIGHT + (1.0 - SPACER_POROSITY)*8.0/CHANNEL_HEIGHT);
constexpr double CROSS_SECTION = CHANNEL_HEIGHT*WIDTH*SPACER_POROSITY;

// WaterTAPCosting: LCOW = (AREA_COST area + WORK_COST (W1 + W2) + EXCHANGER_COST Q_px)/(ANNUAL_TIME Q_product).
// Capital, installed at twice its cost, is charged 0.1/yr for recovery and 0.03/yr for maintenance,
// labour and chemicals: membranes 30 $/m2 (replaced at 0.2/yr), high-pressure pumps 1.908 $/W and
// the pressure exchanger 535 $/(m3/h). Electricity costs 0.07 $/kWh and the plant runs 90 % of the
// 8766 h of a year.

constexpr double CAPITAL_CHARGE = 2.0*(0.1 + 0.03);
constexpr double AREA_COST = CAPITAL_CHARGE*30.0 + 0.2*30.0;
constexpr double WORK_COST = CAPITAL_CHARGE*53.0/1e5*3600.0 + 0.9*0.07*8766.0/1000.0;
constexpr double EXCHANGER_COST = CAPITAL_CHARGE*535.0*3600.0;
constexpr double ANNUAL_TIME = 0.9*8766.0*3600.0;

constexpr double RELAXATION_RATE = 1e8;

// Tolerances at the reference relative tolerance; another relative tolerance scales the absolute ones.

constexpr double RELATIVE_TOLERANCE = 1e-8;
const ODEModel::Vector ABSOLUTE_TOLERANCES{{1e-6, 1e-9, 1e-9, 1e-11, 1e-9, 1e-10}};

// The optimizers solve the model one point at a time, tens of thousands of times per scenario, at
// a looser tolerance; each answer is then solved again at RELATIVE_TOLERANCE for the results.

constexpr double OPTIMIZATION_TOLERANCE = 1e-6;

const vector<string> input_names = {"salinity", "recovery", "pressure"};
const vector<string> output_names = {"area", "brine_salinity", "brine_pressure",
                                     "permeate_salt", "interface_conc", "local_permeate"};


string group(const string& text)
{
    return "(" + text + ")";
}


string number(const double value)
{
    ostringstream stream;
    stream << setprecision(9) << value;
    return stream.str();
}


// The NaCl property package as expressions of the NaCl mass fraction w.

string density(const string& w)
{
    return group("995 + 756*" + group(w));
}


string viscosity(const string& w)
{
    return group("9.8e-4 + 2.15e-3*" + group(w));
}


string diffusivity(const string& w)
{
    const string x = group(w);
    return group("1.51e-9 + " + x + "*(" + x + "*(3.01e-8 + " + x + "*(1.53e-7*" + x + " - 1.22e-7)) - 2e-9)");
}


string osmotic_pressure(const string& w)
{
    const string x = group(w);
    return group(number(OSMOTIC_FACTOR) + "*(0.918 + " + x + "*(0.0889 + 4.92*" + x + "))*" + x + "/(1 - " + x + ")");
}


string concentration(const string& w)
{
    return group(density(w) + "*" + group(w));
}


// The mass fraction whose concentration is c: the root of 756 w^2 + 995 w - c = 0.

string mass_fraction(const string& c)
{
    const string x = group(c);
    return group("2*" + x + "/(995 + sqrt(990025 + 3024*" + x + "))");
}


// The feed, and the bulk on the feed side at the recovery r (t inside the ODE, the input
// recovery at the outlet).

const string feed_fraction = "(salinity/1000)";
const string feed_water = group("(1 - " + feed_fraction + ")*" + number(FEED_FLOW) + "*" + density(feed_fraction));
const string bulk_fraction = "(brine_salinity/1000)";
const string permeate_fraction = "(local_permeate/1000)";


string bulk_mass(const string& r)
{
    return group(feed_water + "*(1 - " + group(r) + ")/(1 - " + bulk_fraction + ")");
}


// Membrane channel: Re = m d_h/(A_c mu), Sc = mu/(rho D), Sh = 0.46 (Re Sc)^0.36, K = D Sh/d_h,
// friction factor f = 0.42 + 189.3/Re and pressure loss -dP/dx = f rho v^2/(2 d_h).

string reynolds(const string& r)
{
    return group(number(HYDRAULIC_DIAMETER/CROSS_SECTION) + "*" + bulk_mass(r) + "/" + viscosity(bulk_fraction));
}


string mass_transfer_coefficient(const string& r)
{
    const string schmidt = group(viscosity(bulk_fraction) + "/(" + density(bulk_fraction) + "*" + diffusivity(bulk_fraction) + ")");
    const string sherwood = group("0.46*(" + reynolds(r) + "*" + schmidt + ")^0.36");
    return group(diffusivity(bulk_fraction) + "*" + sherwood + "/" + number(HYDRAULIC_DIAMETER));
}


string pressure_loss(const string& r)
{
    const string friction = group("0.42 + 189.3/" + reynolds(r));
    const string velocity = group(bulk_mass(r) + "/(" + density(bulk_fraction) + "*" + number(CROSS_SECTION) + ")");
    return group("0.5*" + friction + "*" + density(bulk_fraction) + "*" + velocity + "*" + velocity + "/" + number(HYDRAULIC_DIAMETER));
}


// Solution-diffusion fluxes, kg/m2/s.

const string water_flux = group(number(WATER_PERMEABILITY*SOLVENT_DENSITY) + "*(1e5*brine_pressure - " + number(ATMOSPHERE)
                                + " - " + osmotic_pressure(mass_fraction("interface_conc")) + " + " + osmotic_pressure(permeate_fraction) + ")");

const string salt_flux = group(number(SALT_PERMEABILITY) + "*(interface_conc - " + concentration(permeate_fraction) + ")");


// Outlet quantities, as expressions of the inputs and outputs.

const string permeate_kg = "(permeate_salt/1000)";
const string product_water = group(feed_water + "*recovery");
const string product_fraction = group(permeate_kg + "/(" + product_water + " + " + permeate_kg + ")");
const string product_flow = group("(" + product_water + " + " + permeate_kg + ")/" + density(product_fraction));
const string brine_flow = group(feed_water + "*(1 - recovery)/((1 - " + bulk_fraction + ")*" + density(bulk_fraction) + ")");
const string exchanger_outlet = group(number(ATMOSPHERE) + " + " + number(EXCHANGER_EFFICIENCY) + "*(1e5*brine_pressure - " + number(ATMOSPHERE) + ")");
const string pump_work = group("((1e5*pressure - " + number(ATMOSPHERE) + ")*(" + number(FEED_FLOW) + " - " + brine_flow + ")"
                               + " + (1e5*pressure - " + exchanger_outlet + ")*" + brine_flow + ")/" + number(PUMP_EFFICIENCY));

const string lcow = group("(" + number(AREA_COST) + "*area + " + number(WORK_COST) + "*" + pump_work + " + "
                          + number(EXCHANGER_COST) + "*" + brine_flow + ")/(" + number(ANNUAL_TIME) + "*" + product_flow + ")");
const string sec = group(pump_work + "/(3.6e6*" + product_flow + ")");
const string permeate_ppm = group("1e6*" + product_fraction);
const string flux_out = group("3600*" + water_flux);
const string flux_avg = group("3600*" + product_water + "/area");

const vector<pair<string, string>> derived = {{"lcow", lcow}, {"sec", sec}, {"permeate_ppm", permeate_ppm},
                                              {"flux_out", flux_out}, {"flux_avg", flux_avg}};


vector<Variable> make_variables(const vector<string>& names, const string& role)
{
    vector<Variable> variables;

    for (const string& name : names)
        variables.emplace_back(name, role);

    return variables;
}


ODEModel make_model(const double relaxation_rate = RELAXATION_RATE, const double relative_tolerance = RELATIVE_TOLERANCE)
{
    ODEModel model(make_variables(input_names, "Input"), make_variables(output_names, "Target"),
                   {VectorR{{25.0f, 0.35f, 30.0f}}, VectorR{{45.0f, 0.60f, 85.0f}}});

    const string polarization = group("exp(" + water_flux + "/(" + number(SOLVENT_DENSITY) + "*" + mass_transfer_coefficient("t") + "))");
    const string interface_target = group(concentration(bulk_fraction) + "*" + polarization + " - " + number(SOLVENT_DENSITY)
                                          + "*" + permeate_fraction + "/(1 - " + permeate_fraction + ")*(" + polarization + " - 1)");
    const string relaxation = number(relaxation_rate);

    model.set_expressions({
        feed_water + "/" + water_flux,
        "(1000 - brine_salinity)*(brine_salinity - local_permeate)/((1 - t)*(1000 - local_permeate))",
        "-1e-5*" + pressure_loss("t") + "*" + feed_water + "/(" + number(WIDTH) + "*" + water_flux + ")",
        "1000*" + feed_water + "*local_permeate/(1000 - local_permeate)",
        relaxation + "*(" + interface_target + " - interface_conc)",
        relaxation + "*(1000*" + salt_flux + "/(" + water_flux + " + " + salt_flux + ") - local_permeate)"});

    model.set_initial_conditions({"0", "salinity", "pressure", "0", concentration(feed_fraction), "0.1"});
    model.set_time_span("0", "recovery");

    model.set_tolerances(relative_tolerance, 1e-10);
    model.set_absolute_tolerances(ABSOLUTE_TOLERANCES*(relative_tolerance/RELATIVE_TOLERANCE));
    model.set_maximum_steps(5000);

    return model;
}


// The derived quantities of a solved point, evaluated from the same expressions the scenarios use.

struct Report
{
    explicit Report(const Model& model)
    {
        for (const auto& [name, text] : derived)
            expressions.push_back(compile_expression(text, model));
    }

    vector<double> evaluate(const Eigen::VectorXd& inputs, const Eigen::VectorXd& outputs) const
    {
        vector<double> values;

        for (const CompiledExpression& expression : expressions)
            values.push_back(expression.evaluate_double(inputs, outputs));

        return values;
    }

    vector<CompiledExpression> expressions;
};


string method_name(const ODEModel::Method method)
{
    switch (method)
    {
    case ODEModel::Method::Automatic: return "Automatic";
    case ODEModel::Method::DormandPrince54: return "DormandPrince54";
    case ODEModel::Method::RadauIIA5: return "RadauIIA5";
    }

    return "";
}


string status_name(const ODEModel::Status status)
{
    switch (status)
    {
    case ODEModel::Status::Success: return "Success";
    case ODEModel::Status::MaximumSteps: return "MaximumSteps";
    case ODEModel::Status::MinimumStep: return "MinimumStep";
    case ODEModel::Status::NonFinite: return "NonFinite";
    }

    return "";
}


void write_names(ostream& file, const vector<string>& names)
{
    for (const string& name : names) file << "," << name;
}


void write_statistics_header(ostream& file)
{
    file << ",status,accepted_steps,rejected_steps,stiff_steps,function_evaluations,jacobian_evaluations,"
            "factorizations,newton_iterations,method_switches,milliseconds";
}


void write_statistics(ostream& file, const ODEModel::Solution& solution, const double milliseconds)
{
    const ODEModel::Statistics& s = solution.statistics;
    file << "," << status_name(solution.status) << "," << s.accepted_steps << "," << s.rejected_steps << ","
         << s.stiff_steps << "," << s.function_evaluations << "," << s.jacobian_evaluations << ","
         << s.factorizations << "," << s.newton_iterations << "," << s.method_switches << "," << milliseconds;
}


pair<ODEModel::Solution, double> timed_solve(const ODEModel& model, const VectorR& input)
{
    const auto start = chrono::steady_clock::now();
    ODEModel::Solution solution = model.solve(input, {double(input(1))});
    const double milliseconds = chrono::duration<double, milli>(chrono::steady_clock::now() - start).count();

    return {move(solution), milliseconds};
}


// Solves a grid of operating points and writes their outputs, derived quantities and solver
// statistics. Then solves the S1 point (35 g/kg, recovery 0.5, 60 bar) for several relaxation
// rates, with each method, and with looser and tighter tolerances than the model's.

int check(const filesystem::path& root)
{
    const ODEModel model = make_model();
    const Report report(model);

    ofstream points(root / "results" / "ode_points.csv");
    points << setprecision(12) << "salinity,recovery,pressure";
    write_names(points, output_names);
    for (const auto& [name, text] : derived) points << "," << name;
    write_statistics_header(points);
    points << "\n";

    Index solved = 0;
    Index points_number = 0;
    double total_milliseconds = 0.0;

    for (const float salinity : {25.0f, 35.0f, 45.0f})
        for (const float recovery : {0.35f, 0.45f, 0.5f, 0.55f, 0.6f})
            for (const float pressure : {50.0f, 60.0f, 70.0f, 80.0f})
            {
                const VectorR input{{salinity, recovery, pressure}};
                const auto [solution, milliseconds] = timed_solve(model, input);
                const Eigen::VectorXd outputs = solution.states.row(0).transpose();

                points << salinity << "," << recovery << "," << pressure;
                for (Index j = 0; j < outputs.size(); j++) points << "," << outputs(j);
                for (const double value : report.evaluate(input.cast<double>(), outputs)) points << "," << value;
                write_statistics(points, solution, milliseconds);
                points << "\n";

                points_number++;
                solved += solution.status == ODEModel::Status::Success;
                total_milliseconds += milliseconds;
            }

    cout << "Solved " << solved << " of " << points_number << " points in " << fixed << setprecision(1)
         << total_milliseconds << " ms (results/ode_points.csv)" << endl;

    ofstream study(root / "results" / "ode_solver_study.csv");
    study << setprecision(12) << "relaxation_rate,method,relative_tolerance";
    write_names(study, output_names);
    for (const auto& [name, text] : derived) study << "," << name;
    write_statistics_header(study);
    study << "\n";

    vector<tuple<double, ODEModel::Method, double>> variants;

    for (const double rate : {1e4, 1e5, 1e6, 1e7, 1e8, 1e9})
        variants.emplace_back(rate, ODEModel::Method::Automatic, RELATIVE_TOLERANCE);

    for (const ODEModel::Method method : {ODEModel::Method::RadauIIA5, ODEModel::Method::DormandPrince54})
        variants.emplace_back(RELAXATION_RATE, method, RELATIVE_TOLERANCE);

    for (const double tolerance : {1e-6, 1e-10})
        variants.emplace_back(RELAXATION_RATE, ODEModel::Method::Automatic, tolerance);

    const VectorR input{{35.0f, 0.5f, 60.0f}};

    cout << "\nS1 point (35 g/kg, recovery 0.5, 60 bar):" << endl;

    for (const auto& [rate, method, tolerance] : variants)
    {
        ODEModel variant = make_model(rate, tolerance);
        variant.set_method(method);

        const auto [solution, milliseconds] = timed_solve(variant, input);
        const Eigen::VectorXd outputs = solution.states.row(0).transpose();
        const vector<double> values = report.evaluate(input.cast<double>(), outputs);

        study << rate << "," << method_name(method) << "," << tolerance;
        for (Index j = 0; j < outputs.size(); j++) study << "," << outputs(j);
        for (const double value : values) study << "," << value;
        write_statistics(study, solution, milliseconds);
        study << "\n";

        cout << "  lambda " << scientific << setprecision(0) << rate << " rtol " << tolerance << " " << left << setw(16)
             << method_name(method) << right << fixed << setprecision(8) << " area " << outputs(0) << " lcow " << values[0]
             << " flux_out " << values[3] << " | " << status_name(solution.status) << ", "
             << solution.statistics.accepted_steps << " steps (" << solution.statistics.stiff_steps << " Radau), "
             << solution.statistics.method_switches << " switches, " << setprecision(1) << milliseconds << " ms" << endl;
    }

    return 0;
}


using Sense = ResponseOptimization::Objective::Sense;
using Condition = ResponseOptimization::Constraint::Condition;
using ConstraintSpec = tuple<string, Condition, vector<float>>;


struct Scenario
{
    string name;
    string description;
    vector<pair<string, Sense>> objectives;
    vector<ConstraintSpec> constraints;
    Index points_number = 1000;
};


// The scenarios of ../model/main.cpp, with the surrogate's quantities written as expressions.
// The domain guard and the margins there protect the surrogate's training domain; an ODE needs neither.
// S3 and S4 take 100 points per iteration: at 1000, DomainContraction had not finished either of them
// after 1 h 36 min, while at 100 both optimizers land within 4e-5 of SLSQP's optimum.

vector<Scenario> make_scenarios()
{
    const ConstraintSpec seawater{"salinity", Condition::Equal, {35.0f}};
    const ConstraintSpec quality{permeate_ppm, Condition::LessEqual, {500.0f}};
    const ConstraintSpec minimum_flux{flux_out, Condition::GreaterEqual, {1.0f}};
    const ConstraintSpec pump_limit{"pressure", Condition::LessEqual, {80.0f}};

    return {
        {"S1_fixed_recovery",
         "35 g/kg, recovery 0.5: minimum LCOW (WaterTAP's own optimize_set_up problem)",
         {{lcow, Sense::Minimize}},
         {seawater, {"recovery", Condition::Equal, {0.5f}}, quality, minimum_flux, pump_limit}},

        {"S2_free_recovery",
         "35 g/kg: minimum LCOW, recovery and pressure free",
         {{lcow, Sense::Minimize}},
         {seawater, quality, minimum_flux, pump_limit}},

        {"S3_min_energy_design_flux",
         "35 g/kg: minimum SEC at an average flux of at least 20 kg/m2/h",
         {{sec, Sense::Minimize}},
         {seawater, quality, minimum_flux, pump_limit, {flux_avg, Condition::GreaterEqual, {20.0f}}},
         100},

        {"S4_high_salinity",
         "44 g/kg: minimum LCOW with a 70 bar pump",
         {{lcow, Sense::Minimize}},
         {{"salinity", Condition::Equal, {44.0f}}, quality, minimum_flux, {"pressure", Condition::LessEqual, {70.0f}}},
         100},

        {"S5_max_recovery_budget",
         "35 g/kg: maximum recovery with LCOW of at most 0.430 $/m3",
         {{"recovery", Sense::Maximize}},
         {seawater, quality, minimum_flux, pump_limit, {lcow, Condition::LessEqual, {0.430f}}}},

        {"S6_pareto_lcow_recovery",
         "35 g/kg: minimum LCOW and maximum recovery (Pareto front)",
         {{lcow, Sense::Minimize}, {"recovery", Sense::Maximize}},
         {seawater, quality, minimum_flux, pump_limit}}
    };
}


// Writes a point (inputs and outputs) with its derived quantities, after solving it again at the
// reference tolerance.

VectorR write_point(ostream& file, const ODEModel& model, const Report& report, const VectorR& point)
{
    const Index inputs_number = Index(input_names.size());

    VectorR row = point;
    const MatrixR inputs = point.head(inputs_number).transpose();
    row.tail(Index(output_names.size())) = model.calculate_outputs(inputs).row(0).transpose();

    const Eigen::VectorXd values = row.cast<double>();

    for (Index j = 0; j < values.size(); j++) file << (j ? "," : "") << values(j);
    for (const double value : report.evaluate(values.head(inputs_number), values.tail(Index(output_names.size()))))
        file << "," << value;
    file << "\n";

    return row;
}


int optimize(const filesystem::path& root, const vector<string>& arguments)
{
    // --iterations N and --points N change the toy's budget of 20 iterations of 1000 points (100
    // for S3 and S4), and the method names in the results then carry any budget other than 20 of
    // 1000 (DomainContraction_20x100); the other arguments name scenarios.

    Index iterations_number = 20;
    optional<Index> points_option;
    vector<string> selected;

    for (size_t i = 0; i < arguments.size(); i++)
        if (arguments[i] == "--iterations" && i + 1 < arguments.size()) iterations_number = stol(arguments[++i]);
        else if (arguments[i] == "--points" && i + 1 < arguments.size()) points_option = stol(arguments[++i]);
        else selected.push_back(arguments[i]);

    const ODEModel search_model = make_model(RELAXATION_RATE, OPTIMIZATION_TOLERANCE);
    const ODEModel model = make_model();
    const Report report(model);

    vector<Scenario> scenarios = make_scenarios();

    if (!selected.empty())
        erase_if(scenarios, [&](const Scenario& scenario) { return ranges::find(selected, scenario.name) == selected.end(); });

    throw_if(scenarios.empty(), "No scenario has the names given.");

    for (const Scenario& scenario : scenarios)
    {
        const Index points_number = points_option.value_or(scenario.points_number);

        const string budget = iterations_number == 20 && points_number == 1000
            ? "" : "_" + to_string(iterations_number) + "x" + to_string(points_number);

        cout << "\n" << scenario.name << ": " << scenario.description << " (" << iterations_number
             << " iterations of " << points_number << " points)" << endl;

        ofstream optima(root / "results" / ("ode_optima_" + scenario.name + ".csv"));
        optima << setprecision(9) << "scenario,method,seconds";
        write_names(optima, input_names);
        write_names(optima, output_names);
        for (const auto& [name, text] : derived) optima << "," << name;
        optima << "\n";

        for (const string method : {"DomainContraction", "GeneticResponse"})
        {
            const string label = method + budget;

            set_seed(1);

            unique_ptr<ResponseOptimization> optimization;
            if (method == "DomainContraction") optimization = make_unique<DomainContraction>(search_model);
            else optimization = make_unique<GeneticResponse>(search_model);

            for (const auto& [expression, sense] : scenario.objectives)
                optimization->add_objective(expression, sense);

            for (const auto& [expression, condition, values] : scenario.constraints)
                optimization->add_constraint(expression, condition, values);

            optimization->set_iterations_number(iterations_number);
            optimization->set_points_number(points_number);

            MatrixR results;
            const auto start = chrono::steady_clock::now();

            try
            {
                results = optimization->perform_response_optimization();
            }
            catch (const exception& e)
            {
                cout << "  " << label << ": " << e.what() << endl;
                continue;
            }

            const double seconds = chrono::duration<double>(chrono::steady_clock::now() - start).count();

            if (scenario.objectives.size() == 1)
            {
                optima << scenario.name << "," << label << "," << seconds << ",";
                const Eigen::VectorXd values = write_point(optima, model, report, results.row(0).transpose()).cast<double>();
                optima.flush();

                const vector<double> quantities = report.evaluate(values.head(3), values.tail(6));

                cout << "  " << left << setw(18) << label << right << fixed << setprecision(4)
                     << " recovery=" << values(1) << " pressure=" << values(2) << " | lcow=" << quantities[0]
                     << " sec=" << quantities[1] << " ppm=" << setprecision(1) << quantities[2] << setprecision(3)
                     << " flux_out=" << quantities[3] << " flux_avg=" << quantities[4] << " area=" << setprecision(2)
                     << values(3) << " (" << setprecision(1) << seconds << " s)" << endl;
            }
            else
            {
                ofstream front(root / "results" / ("ode_pareto_" + scenario.name + "_" + label + ".csv"));
                front << setprecision(9);
                for (size_t j = 0; j < input_names.size(); j++) front << (j ? "," : "") << input_names[j];
                write_names(front, output_names);
                for (const auto& [name, text] : derived) front << "," << name;
                front << "\n";

                for (Index i = 0; i < results.rows(); i++)
                    write_point(front, model, report, results.row(i).transpose());

                const auto [advised_index, advised] = optimization->get_advised_point(results);

                optima << scenario.name << "," << label << "_advised," << seconds << ",";
                const Eigen::VectorXd values = write_point(optima, model, report, advised).cast<double>();
                optima.flush();

                cout << "  " << left << setw(18) << label << right << results.rows() << " front points; advised"
                     << fixed << setprecision(4) << " recovery=" << values(1) << " pressure=" << values(2)
                     << " | lcow=" << report.evaluate(values.head(3), values.tail(6))[0]
                     << " (" << setprecision(1) << seconds << " s)" << endl;
            }
        }
    }

    return 0;
}


int trajectory(const filesystem::path& root, const VectorR& input, const Index points_number)
{
    const ODEModel model = make_model();
    const MatrixR profile = model.calculate_trajectory(input, points_number);

    const CompiledExpression local_flux = compile_expression(flux_out, model);

    ofstream file(root / "results" / "ode_trajectory.csv");
    file << setprecision(9) << "recovery";
    write_names(file, output_names);
    file << ",local_flux\n";

    for (Index i = 0; i < profile.rows(); i++)
    {
        const Eigen::VectorXd states = profile.row(i).tail(Index(output_names.size())).transpose().cast<double>();

        for (Index j = 0; j < profile.cols(); j++) file << (j ? "," : "") << profile(i, j);
        file << "," << local_flux.evaluate_double(input.cast<double>(), states) << "\n";
    }

    cout << "Wrote " << profile.rows() << " points to results/ode_trajectory.csv" << endl;

    return 0;
}

}


int main(int argc, char* argv[])
{
    try
    {
        const string mode = argc > 1 ? argv[1] : "";
        const filesystem::path root = argc > 2 ? argv[2] : ".";

        filesystem::create_directories(root / "results");

        if (mode == "check") return check(root);
        if (mode == "optimize") return optimize(root, vector<string>(argv + min(argc, 3), argv + argc));
        if (mode == "trajectory" && argc > 5)
            return trajectory(root, VectorR{{stof(argv[3]), stof(argv[4]), stof(argv[5])}},
                              argc > 6 ? Index(stol(argv[6])) : Index(101));

        cerr << "Usage: ro_ode check <root>\n"
                "       ro_ode optimize <root> [scenario ...] [--iterations N] [--points N]\n"
                "       ro_ode trajectory <root> <salinity> <recovery> <pressure> [points]" << endl;
        return 2;
    }
    catch (const exception& e)
    {
        cerr << e.what() << endl;
        return 1;
    }
}
