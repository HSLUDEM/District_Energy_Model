"""Optimisation runs (Gurobi)."""
import shutil

import numpy as np
import pandas as pd

import pytest

from conftest import OPT, ROOT, cost_overview, requires_data, requires_solver

pytestmark = [requires_data, requires_solver]


@pytest.mark.parametrize('district', [2762, 2549, 448])  # Allschwil, Kammersrohr, Villeret (wind export)
def test_cost_module_matches_objective(run_dem, district):
    model = run_dem({'simulation': {'district_number': district}, 'optimisation': OPT})
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=0.01, abs=100)
    assert model.annual_results()['v_co2_tot_yr'] == pytest.approx(cost_overview(model)['co2'], rel=1e-6)


def test_pareto_front(run_dem, tmp_path):
    from district_energy_model.input_files import inputs as inp
    cfg = {'simulation': {'save_results': True},
           'optimisation': OPT | {'pareto_monetary_co2': True, 'N_pareto': 3}}
    model = run_dem(cfg, days=2)
    eps = [r['eps_n'] for r in model.pareto_results]
    cost = [r['dict_total_costs']['monetary']['total'] for r in model.pareto_results]
    assert len(eps) == 3 and eps == sorted(eps)
    assert cost[0] >= cost[-1] - 1e-6
    # Saved results can be loaded again:
    inp.toggle_load_pareto_results = True
    try:
        loaded = run_dem(cfg, days=2)
    finally:
        inp.toggle_load_pareto_results = False
    assert len(loaded.pareto_results) == 3


def test_wind_systemwide_cap(run_dem):
    wind = [run_dem({'wind_power': {'kWp_max_systemwide': cap}, 'optimisation': OPT}).annual_results()['v_e_wp_yr']
            for cap in [0, 2000, 6000]]
    assert wind[0] == pytest.approx(0, abs=1)
    assert wind[2] == pytest.approx(3 * wind[1], rel=1e-3)


def test_waste_to_energy_unbounded_input_rejected(run_dem):
    cfg = {'waste_to_energy': {'deployment': True}, 'optimisation': OPT,
           'district_heating': {'heat_sources': {'waste_to_energy': True}}}
    with pytest.raises(ValueError, match='unbounded'):
        run_dem(cfg, days=2)
    model = run_dem(cfg | {'supply': {'annual_msw_supply': 1e6}})
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_deployment_false_removes_tech_in_optimisation(run_dem):
    model = run_dem({'oil_boiler': {'deployment': False}, 'optimisation': OPT}, days=2)
    assert 'oil_boiler' not in model.tech_instances
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_deployment_false_with_manual_scenario(run_dem):
    model = run_dem({'oil_boiler': {'deployment': False}, 'scenarios': {'pv_integration': True},
                     'optimisation': OPT}, days=2)
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_building_inertia_flexibility_without_district_heating(run_dem):
    model = run_dem({'district_heating': {'deployment': False}, 'scenarios': {'demand_side': True},
                     'demand_side': {'dr_flexibility_building_inertia': True}, 'optimisation': OPT}, days=2)
    assert model.annual_results()['u_h_vs_dh_yr'] == pytest.approx(0, abs=1e-3)


def _tes_site(**kw):
    site = {'name': 'PTES_1', 'exclusion_group': None, 'force_deployment': True, 'color': [122, 73, 14],
            'type': 'simple_fully_stratified_three_temperature_levels',
            'rel_size_t_levels': {'ltlt': 0.6, 'htlt': 0.2, 'htht': 0.2},
            'capacity_kWh_min': 20000, 'capacity_kWh_max': 60000, 'capex_base': 600000, 'capex_per_kWh': 2.0,
            'maintenance_cost_base': 1000, 'maintenance_cost_per_kWh': 0.05,
            'storage_loss_rate': {'ltlt': 0.001, 'htlt': 0.001, 'htht': 0.002},
            'eta_chg_dchg': {'ltlt': 0.9, 'htlt': 0.9, 'htht': 0.9}, 'lifetime': 30.0, 'interest_rate': 0.025,
            'chg_dchg_per_cap_max': 0.1, 'connected_techs': {'lt': ['heatlt'], 'ht': ['obcp', 'dhimp']}}
    return site | kw


def _tes_cfg(*sites):
    return {'tes_sites': {'deployment': True, 'list_generation_mode': 'externally_controlled',
                          'generation_function_parameters': {'list_of_tes_options': list(sites)}},
            'oil_boiler_cp': {'deployment': True}, 'district_heating': {'heat_sources': {'oil_boiler_cp': True}}}


def test_tes_site_fixed_costs_independent_of_energy_scaling(run_dem):
    cfg = _tes_cfg(_tes_site())
    obj = [run_dem(cfg | {'optimisation': OPT | {'calliope_energy_scaling_factor': s}}, days=2).total_cost()['objective']['total']
           for s in [1, 1000]]
    assert obj[1] == pytest.approx(obj[0], rel=1e-6)


def test_tes_site_base_costs_only_with_minimum_size(run_dem, tmp_path):
    # capex_base and maintenance_cost_base only apply if capacity_kWh_min > 0, in the optimisation and the cost module
    import numpy as np
    import pandas as pd
    hours = np.arange(8760)
    pd.DataFrame({'v': 3000*(hours % 24 < 8)}).to_feather(tmp_path / 'whlt.feather')  # night-time waste heat, worth storing
    site = _tes_site(force_deployment=False, capacity_kWh_min=0, capacity_kWh_max=1e5, capex_per_kWh=0.01)
    cfg = _tes_cfg(site)
    cfg['waste_heat_low_temperature'] = {'deployment': True, 'timeseries_file_path': str(tmp_path / 'whlt.feather')}
    cfg['heat_pump_cp_lt'] = {'deployment': True}
    cfg['district_heating']['heat_sources']['heat_pump_cp_lt'] = True
    model = run_dem(cfg | {'optimisation': OPT}, days=2)
    assert sum(model.tech_instances['tes_sites'].get_output_max()) > 0
    tes_costs = model.total_cost()['Kostenmodul']['monetary_breakdown']['tes_sites']
    assert tes_costs['annualized_capex'] < 0.01 * 600000 * 2 / 365
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


@pytest.mark.parametrize('sites, match', [
    ([_tes_site(), _tes_site(force_deployment=False)], 'unique'),
    ([_tes_site(capacity_kWh_min=60000, capacity_kWh_max=20000)], 'capacity_kWh_min'),
    ([_tes_site(rel_size_t_levels={'ltlt': 0.0, 'htlt': 0.0, 'htht': 0.0})], 'rel_size_t_levels'),
    ([_tes_site(rel_size_t_levels={'ltlt': 1.2, 'htlt': -0.2, 'htht': 0.0})], 'rel_size_t_levels'),
    ([_tes_site(rel_size_t_levels={'ltlt': 0.6, 'htlt': 0.6, 'htht': 0.6})], 'add up to 1'),
], ids=['duplicate-names', 'min-above-max', 'no-level', 'negative-level', 'shares-not-adding-up-to-1'])
def test_invalid_tes_site_definitions_raise(run_dem, sites, match):
    with pytest.raises(ValueError, match=match):
        run_dem(_tes_cfg(*sites) | {'optimisation': OPT}, days=2)


def test_tes_site_without_connected_lt_techs(run_dem):
    site = _tes_site(connected_techs={'lt': [], 'ht': ['obcp', 'dhimp']})
    model = run_dem(_tes_cfg(site) | {'optimisation': OPT}, days=2)
    assert sum(model.tech_instances['tes_sites'].get_output_max()) >= 20000 - 1e-3
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


@pytest.mark.skipif(shutil.which('cbc') is None, reason='CBC not on PATH')
def test_cbc_receives_its_own_option_names(run_dem, capfd):
    model = run_dem({'optimisation': {'enabled': True, 'solver': 'cbc', 'solver_option_TimeLimit': 600}},
                    days=2, quiet=False)
    out = capfd.readouterr().out
    assert 'No match for' not in out
    assert '-seconds 600' in out
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_pareto_front_with_building_inertia_flexibility(run_dem):
    model = run_dem({'scenarios': {'demand_side': True}, 'demand_side': {'dr_flexibility_building_inertia': True},
                     'optimisation': OPT | {'pareto_monetary_co2': True, 'N_pareto': 3}}, days=2)
    assert len(model.pareto_results) == 3


def test_building_inertia_flexibility_independent_of_energy_scaling(run_dem):
    cfg = {'scenarios': {'demand_side': True}, 'demand_side': {'dr_flexibility_building_inertia': True}}
    obj = [run_dem(cfg | {'optimisation': OPT | {'solver_option_FeasibilityTol': 1e-6,
                                                 'calliope_energy_scaling_factor': s}}, days=2).total_cost()['objective']['total']
           for s in [1, 0.5]]
    assert obj[1] == pytest.approx(obj[0], rel=1e-4)


def test_direct_wind_export_is_not_a_constraint_violation(run_dem):
    model = run_dem({'wind_power': {'export_subsidy': 0.1}, 'optimisation': OPT}, days=3)
    yr = model.annual_results()
    assert yr['v_e_wp_exp_yr'] > 0
    assert yr['v_e_wp_cons_yr'] + yr['v_e_wp_exp_yr'] == pytest.approx(yr['v_e_wp_yr'])


@pytest.mark.parametrize('scaling', [0.1, 10])
def test_hydro_power_independent_of_energy_scaling(run_dem, scaling):
    # Muotathal (1367): hydro power
    model = run_dem({'simulation': {'district_number': 1367},
                     'optimisation': OPT | {'solver_option_FeasibilityTol': 1e-6,
                                            'calliope_energy_scaling_factor': scaling}}, days=2)
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=1e-4, abs=10)


def test_tes_site_ltlt_can_be_charged_via_the_htlt_carrier(run_dem, tmp_path, monkeypatch):
    # Close the alternative path ht techs -> htht carrier -> ltlt, so that ht heat can only reach the ltlt level
    # through the htlt carrier (conversion htlt -> ltlt).
    import numpy as np
    import pandas as pd
    from district_energy_model import dem_calliope_cc
    hours = np.arange(8760)
    pd.DataFrame({'v': 0.15 + 0.25*((hours % 24 >= 8) & (hours % 24 < 20))}).to_feather(tmp_path / 'tariff.feather')
    site = _tes_site(name='S1', rel_size_t_levels={'ltlt': 0.5, 'htlt': 0.5, 'htht': 0.0},
                     capacity_kWh_max=20000, capex_base=0, capex_per_kWh=0.0, maintenance_cost_base=0,
                     maintenance_cost_per_kWh=0, eta_chg_dchg={'ltlt': 0.95, 'htlt': 0.95, 'htht': 0.95},
                     chg_dchg_per_cap_max=0.2, connected_techs={'lt': ['heatlt'], 'ht': ['obcp', 'hpcp']})
    cfg = _tes_cfg(site)
    cfg['heat_pump_cp_lt'] = {'deployment': True}
    cfg['heat_pump_cp'] = {'deployment': True}
    cfg['district_heating']['heat_sources'] |= {'heat_pump_cp': True, 'heat_pump_cp_lt': True}
    cfg['grid_supply'] = {'tariff_mode': 'file', 'tariff_timeseries_filepath': str(tmp_path / 'tariff.feather')}
    cfg['optimisation'] = OPT

    def ltlt_charging():
        return run_dem(cfg, days=7).hourly_results()['u_hltlt_tes_site_S1'].sum()

    open_path = ltlt_charging()
    orig = dem_calliope_cc.tes_sites_charge_constraints

    def charge_constraints(model, ts_len, sites_list):
        model = orig(model, ts_len, sites_list)
        def close_rule(backend_model, timestep):
            return backend_model.carrier_prod['X1::conv_S1_htht_to_S1_ltlt::heat_tes_site_S1_ltlt', timestep] == 0
        model.backend.add_constraint('test_close_htht_to_ltlt', ['timesteps'], close_rule)
        return model

    monkeypatch.setattr(dem_calliope_cc, 'tes_sites_charge_constraints', charge_constraints)
    assert open_path > 10000
    assert ltlt_charging() > 0.8 * open_path


# Biomass gas: gas import off and a small fixed share of decentral gas boilers force local gas production;
# biomass heat (by-product of some techs) goes to district heating.
_BIOMASS_GAS = {'supply': {'gas_import': False}, 'gas_boiler': {'fixed_demand_share': True, 'fixed_demand_share_val': 0.005},
                'district_heating': {'heat_sources': {'biomass': True}}}


@pytest.mark.parametrize('tech', ['wood_gasification_upgrade', 'anaerobic_digestion_upgrade_hydrogen'])
def test_cost_module_sizes_gas_upgrading_on_gas_output(run_dem, tech):
    cfg = _BIOMASS_GAS | {tech: {'deployment': True}, 'optimisation': OPT}
    if 'hydrogen' in tech:
        cfg['hydrogen_production'] = {'deployment': True}
    model = run_dem(cfg, days=2)
    assert model.annual_results()['m_gas_yr'] == pytest.approx(0, abs=1e-3)
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


def test_cost_module_includes_om_cost_of_gasification(run_dem):
    cfg = _BIOMASS_GAS | {'hydrothermal_gasification': {'deployment': True, 'om_cost': 0.05}, 'optimisation': OPT}
    model = run_dem(cfg, days=2)
    assert model.annual_results()['u_wet_bm_hg_yr'] > 1000
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


def test_cost_module_includes_hydrogen_production_capex(run_dem):
    cfg = _BIOMASS_GAS | {'anaerobic_digestion_upgrade_hydrogen': {'deployment': True},
                          'hydrogen_production': {'deployment': True}, 'optimisation': OPT}
    model = run_dem(cfg, days=2)
    hydp = model.tech_instances['hydrogen_production']
    cap = hydp.get_v_hyd().max()
    assert cap > 10
    r, n = hydp._interest_rate, hydp._lifetime
    expected = 4090 * cap * r * (1 + r)**n / ((1 + r)**n - 1) * 2 / 365
    costs = model.total_cost()['Kostenmodul']['monetary_breakdown']['hydrogen_production']
    assert costs['annualized_capex'] == pytest.approx(expected, rel=1e-6)


def test_biomass_heat_without_sink_is_curtailed_with_warning(run_dem, capfd):
    # Gas demand forces wood gasification; its heat by-product has no sink (biomass is no district heating source)
    cfg = {'supply': {'gas_import': False}, 'gas_boiler': {'fixed_demand_share': True, 'fixed_demand_share_val': 0.005},
           'wood_gasification_upgrade': {'deployment': True}, 'optimisation': OPT}
    model = run_dem(cfg, days=2, quiet=False)
    h = model.hourly_results()
    assert h['v_h_wgu'].sum() > 100
    assert h['v_h_bm_curt'].sum() == pytest.approx(h['v_h_wgu'].sum(), rel=1e-6)
    assert h['v_h_bm'].sum() == pytest.approx(0, abs=1e-3)
    assert 'curtailed' in capfd.readouterr().out


def _dh_only(*techs, share=0.1, **kw):
    """District heating supplies a fixed share of the heat demand with the given central plants as only source."""
    cfg = {t: {'deployment': True} for t in techs}
    dh_sources = [t for t in techs if t not in ('gas_turbine_cp', 'wood_boiler_sg')]
    cfg['district_heating'] = {'demand_share_type': 'fixed', 'demand_share_val': share,
                               'heat_sources': {'import': False} | {t: True for t in dh_sources}}
    for k, v in kw.items():
        cfg[k] = cfg.get(k, {}) | v
    return cfg | {'optimisation': OPT}


@pytest.mark.parametrize('techs, key, waste', [(('chp_gt',), 'chp_gt', 'v_h_chpgt_waste'),
                                               (('wood_boiler_sg', 'steam_turbine'), 'steam_turbine', 'v_h_st_waste')])
def test_central_plant_without_heat_export(run_dem, techs, key, waste):
    model = run_dem(_dh_only(*techs, **{key: {'allow_heat_export': False}}), days=2)
    assert model.hourly_results()[waste].sum() == pytest.approx(0, abs=1e-6)
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_deep_geothermal_capacity_limit_is_kw_th_max_not_capex(run_dem):
    h = run_dem(_dh_only('deep_geothermal', 'gas_boiler_cp', share=0.5, deep_geothermal={'kW_th_max': 1000}), days=2).hourly_results()
    assert h['v_h_dgt'].max() == pytest.approx(1000, rel=1e-6)
    # A low capex must not limit the capacity (it was used as energy_cap_max):
    h = run_dem(_dh_only('deep_geothermal', 'gas_boiler_cp', share=0.5, deep_geothermal={'capex': 500.0}), days=2).hourly_results()
    assert h['v_h_dgt'].max() > 1000


def test_optimisation_with_all_central_plants_runs(run_dem):
    # Gurobi returns -0.05 kWh grid import in one hour (default FeasibilityTol), which failed with 'Not all values are >= 0 in m_e'
    techs = ('oil_boiler_cp', 'gas_boiler_cp', 'wood_boiler_cp', 'electric_heater_cp', 'chp_gt', 'gas_turbine_cp',
             'steam_turbine', 'wood_boiler_sg', 'waste_to_energy', 'deep_geothermal')
    model = run_dem(_dh_only(*techs, share=0.3, supply={'annual_msw_supply': 1e7}), days=7)
    assert model.hourly_results()['m_e'].min() >= 0


@pytest.mark.parametrize('scaling', [0.1, 10])
def test_chp_forced_capacity_independent_of_energy_scaling(run_dem, scaling):
    cfg = _dh_only('chp_gt', 'gas_boiler_cp', chp_gt={'kW_el_max': 100, 'force_cap_max': True})
    ref = run_dem(cfg, days=2)
    cfg['optimisation'] = OPT | {'calliope_energy_scaling_factor': scaling, 'solver_option_FeasibilityTol': 1e-6}
    model = run_dem(cfg, days=2)
    assert model.hourly_results()['v_e_chpgt'].max() <= 100 + 1e-3
    assert model.total_cost()['objective']['total'] == pytest.approx(ref.total_cost()['objective']['total'], rel=1e-4)


def test_cost_module_uses_forced_capacity_of_central_plants(run_dem):
    # Steam turbine forced to 300 kW, running at 240 kW (cap_min_use 0.8)
    cfg = _dh_only('wood_boiler_sg', 'steam_turbine', 'gas_boiler_cp',
                   steam_turbine={'kW_el_max': 300, 'force_cap_max': True, 'cap_min_use': 0.8})
    model = run_dem(cfg, days=2)
    assert model.hourly_results()['v_e_st'].max() < 300
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


@pytest.mark.parametrize('tech', ['chp_gt', 'gas_turbine_cp', 'steam_turbine', 'waste_to_energy', 'wood_boiler_sg'])
def test_force_cap_max_requires_finite_capacity(run_dem, tech):
    techs = (tech, 'steam_turbine') if tech in ('gas_turbine_cp', 'wood_boiler_sg') else (tech,)
    with pytest.raises(ValueError, match='force_cap_max requires'):
        run_dem(_dh_only(*techs, **{tech: {'force_cap_max': True}}), days=2)


def test_alpine_pv_respects_kwp_max(run_dem):
    # Davos has a large alpine PV potential; with low capex the whole potential would be built
    model = run_dem({'simulation': {'district_number': 3851}, 'solar_pvalpine': {'base_capex': 100, 'kWp_max': 1000},
                     'optimisation': OPT}, days=2)
    assert 0 < model.hourly_results()['v_e_pvalpine'].max() <= 1000 + 1e-3


@pytest.mark.parametrize('key, limit, col', [('solar_pvrooftop', 'kWp_max', 'v_e_pvrooftop'),
                                             ('solarthermal_rooftop', 'kW_th_max', 'v_h_solarthermalrooftop')])
def test_rooftop_solar_capacity_limit(run_dem, key, limit, col):
    # A limit of 0 allows no new capacity: only the existing installations produce
    cheap = {'base_capex': 10}
    limited = run_dem({key: cheap | {limit: 0}, 'optimisation': OPT}, days=2).hourly_results()[col]
    existing = run_dem({key: cheap | {'only_use_installed': True}, 'optimisation': OPT}, days=2).hourly_results()[col]
    assert limited.sum() == pytest.approx(existing.sum(), rel=1e-6, abs=1e-3)


def test_cost_module_co2_includes_deep_geothermal(run_dem):
    model = run_dem(_dh_only('deep_geothermal', deep_geothermal={'co2_intensity': 0.05}), days=2)
    assert model.annual_results()['v_co2_dgt_yr'] > 0
    co2 = cost_overview(model)['co2']
    assert co2 == pytest.approx(model.annual_results()['v_co2_tot_yr'], rel=1e-6)
    assert co2 == pytest.approx(model.total_cost()['co2']['total'], rel=1e-6)


def test_grid_supply_kw_max_float_inf(run_dem):
    model = run_dem({'grid_supply': {'kW_max': float('inf')}, 'optimisation': OPT}, days=1)
    assert model.annual_results()['m_e_yr'] > 0


def test_storage_cumsum_plot_shows_flows(run_dem, tmp_path):
    # Storage with losses: the cumulative charged/discharged curves are the flows, not the level changes
    from test_simulation import _plot_traces
    model = run_dem({'simulation': {'generate_plots': True, 'save_results': True},
                     'tes_decentralised': {'deployment': True}, 'bes': {'deployment': True},
                     'optimisation': OPT}, days=2)
    cum = {t['name']: t['y'][-1] for t in _plot_traces(f'{model.results_path}/tes_and_bes_cumsum_hourly.html')}
    df = model.hourly_results()
    for q, u, v in [('q_h_tesdc', 'u_h_tesdc', 'v_h_tesdc'), ('q_e_bes', 'u_e_bes', 'v_e_bes')]:
        assert df[u].sum() > 1000 and df[v].sum() > 1000
        assert cum[f'{q} charged'] == pytest.approx(df[u].sum() / 1000, rel=1e-6)
        assert cum[f'{q} discharged'] == pytest.approx(df[v].sum() / 1000, rel=1e-6)


@pytest.mark.parametrize('scaling', [1000, 10000])
def test_feasibility_tol_with_large_energy_scaling(run_dem, scaling):
    # Default FeasibilityTol 1e-6 / scaling must stay within Gurobi's range (minimum 1e-9)
    model = run_dem({'optimisation': OPT | {'calliope_energy_scaling_factor': scaling}}, days=1)
    assert model.annual_results()['m_e_yr'] > 0


@pytest.mark.parametrize('off', [['solar_pvrooftop'], ['solar_pvrooftop', 'solarthermal_rooftop']])
def test_optimisation_without_rooftop_pv(run_dem, off):
    # GitHub issues #20 and #22: rooftop solar thermal uses the PV locations, which only existed with PV
    model = run_dem({**{t: {'deployment': False} for t in off}, 'optimisation': OPT}, days=1)
    yr = model.annual_results()
    assert yr['v_e_pvrooftop_yr'] == 0
    assert yr['d_h_unmet_yr'] == pytest.approx(0, abs=1)


@requires_data
@requires_solver
def test_central_heat_pump_with_allowed_temperature_gaps(run_dem):
    # GitHub issue #59: NaN COPs of the central heat pump made the optimisation fail
    raw = pd.read_feather(f'{ROOT}/data/weather_data/community_files/4511.feather')[2016].to_numpy()
    hours = np.where(np.isnan(raw[:60 * 24]))[0]
    assert len(hours) > 24
    with pytest.warns(UserWarning, match='FAULTY TEMPERATURE DATA'):
        model = run_dem({'simulation': {'district_number': 4511, 'allow_temperature_data_gaps': True},
                         'heat_pump_cp': {'deployment': True},
                         'optimisation': OPT}, days=60)
    cop = np.asarray(model.tech_instances['heat_pump_cp_instance_1'].get_cop())
    assert np.all(cop[hours] == 2.0)
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)


def test_generator_renovation_existing_capacity_reduced_once(run_dem, monkeypatch):
    # A1: CalliopeOptimiser called calculate_replacement_cap() a second time, so the replacement share was
    # subtracted twice from the capex-free existing capacity of the decentral heat generators.
    from district_energy_model import dem_calliope, dem_costs
    techs = ['heat_pump', 'electric_heater', 'oil_boiler', 'gas_boiler', 'wood_boiler']
    split, caps = {}, {}
    orig_replacement = dem_costs.get_replacement_capacities
    orig_run = dem_calliope.CalliopeOptimiser.run_optimisation

    def replacement_capacities(tech_instances, debug=False):
        # Split computed by the single call (independent of how it is computed, see A6):
        out = orig_replacement(tech_instances, debug)
        split.update({t: (tech_instances[t].existing, tech_instances[t].needs_replacement) for t in techs})
        return out

    def run_optimisation(self, *args, **kwargs):
        opt_results, model = orig_run(self, *args, **kwargs)
        cap = model.inputs['energy_cap_max'].to_series() * self.energy_scaling_factor
        caps.update({lt.split('::')[-1]: v for lt, v in cap.items()})
        return opt_results, model

    monkeypatch.setattr(dem_costs, 'get_replacement_capacities', replacement_capacities)
    monkeypatch.setattr(dem_calliope.CalliopeOptimiser, 'run_optimisation', run_optimisation)
    model = run_dem({'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2040},
                                     'heat_generator_renovation': True},
                     'optimisation': OPT}, days=2)
    for tech in techs:
        existing, replacement = split[tech]
        assert existing > 0 and replacement > 0, tech
        assert caps[f'{tech}_old'] == pytest.approx(existing, rel=1e-6), tech
        assert model.tech_instances[tech].existing == pytest.approx(existing, rel=1e-6), tech
        if tech != 'electric_heater':
            assert caps[f'{tech}_one_to_one_replacement'] == pytest.approx(replacement, rel=1e-6), tech
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=0.01, abs=100)


@pytest.mark.parametrize('tech, share', [('oil_boiler', 0.3), ('gas_boiler', 0.5), ('wood_boiler', 0.05)])
def test_fixed_boiler_share_includes_one_to_one_replacement(run_dem, monkeypatch, tech, share):
    # A14: the fixed demand share groups of the boilers listed only <tech>_old and <tech>_new, so the
    # optimiser built new boilers at full capex and left the cheaper one-to-one replacement capacity unused.
    from district_energy_model import dem_calliope
    store = {}
    orig_run = dem_calliope.CalliopeOptimiser.run_optimisation

    def run_optimisation(self, *args, **kwargs):
        opt_results, model = orig_run(self, *args, **kwargs)
        store.update(res=opt_results, model=model, f=self.energy_scaling_factor)
        return opt_results, model

    monkeypatch.setattr(dem_calliope.CalliopeOptimiser, 'run_optimisation', run_optimisation)
    model = run_dem({'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2040},
                                     'heat_generator_renovation': True},
                     tech: {'fixed_demand_share': True, 'fixed_demand_share_val': share},
                     'optimisation': OPT}, days=2)
    res, f = store['res'], store['f']
    cap = res['energy_cap'].to_series() * f
    cap_max = store['model'].inputs['energy_cap_max'].to_series() * f
    prod = res['carrier_prod'].to_series() * f
    units = [f'X1::{tech}_old', f'X1::{tech}_one_to_one_replacement', f'New_Techs::{tech}_new']
    heat = sum(prod.loc[f'{u}::heat'].values for u in units)
    demand = -res['carrier_con'].to_series().loc['X1::demand_heat::heat'].values * f
    np.testing.assert_allclose(heat / demand, share, atol=1e-4)
    one_to_one, new = cap[units[1]], cap[units[2]]
    assert cap_max[units[1]] > 0
    assert share * demand.max() > cap_max[units[0]] * 1.01  # the existing capacity alone is not enough
    if new > 1e-3:  # new boilers only once the one-to-one capacity is used up
        assert one_to_one == pytest.approx(cap_max[units[1]], rel=1e-6)
    assert prod.loc[f'{units[1]}::heat'].sum() > 0
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=1e-5)


@requires_data
@requires_solver
def test_generator_renovation_no_free_end_of_life_generators(run_dem, monkeypatch):
    # A6/A13: in 2050 all existing decentral heat generators are at the end of their lifetime, so the
    # optimiser must not get any capex-free existing capacity (before: base capacity minus replacement,
    # incl. generators removed by total renovation).
    from district_energy_model import dem_calliope, dem_constants as C
    techs = ['heat_pump', 'electric_heater', 'oil_boiler', 'gas_boiler', 'wood_boiler']
    caps = {}
    orig_run = dem_calliope.CalliopeOptimiser.run_optimisation

    def run_optimisation(self, *args, **kwargs):
        opt_results, model = orig_run(self, *args, **kwargs)
        cap = model.inputs['energy_cap_max'].to_series() * self.energy_scaling_factor
        caps.update({lt.split('::')[-1]: v for lt, v in cap.items()})
        return opt_results, model

    monkeypatch.setattr(dem_calliope.CalliopeOptimiser, 'run_optimisation', run_optimisation)
    model = run_dem({'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                                     'heat_generator_renovation': True},
                     'optimisation': OPT}, days=2)
    for tech in techs:
        assert model.scen_techs[tech]['lifetime'] <= 2050 - C.RENOVATION_YEAR
        assert caps[f'{tech}_old'] == pytest.approx(0, abs=1e-6), tech
        assert model.tech_instances[tech].existing == pytest.approx(0, abs=1e-6), tech
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=0.01, abs=100)


def _hpcp_cfg(tmp_path, n, kw='inf', lt=False):
    cfg = {'heat_pump_cp': {'deployment': True, 'kW_th_max': kw, 'cop_mode': 'constant',
                            'cop_constant_value': [3.0 + i for i in range(n)]},
           'district_heating': {'demand_share_type': 'fixed', 'demand_share_val': 0.2,
                                'heat_sources': {'import': False, 'heat_pump_cp': True, 'heat_pump_cp_lt': lt}},
           'optimisation': OPT}
    if lt:
        pd.DataFrame({'v': np.full(8760, 2000.0)}).to_feather(tmp_path / 'whlt.feather')
        cfg['heat_pump_cp_lt'] = {'deployment': True}
        cfg['waste_heat_low_temperature'] = {'deployment': True, 'timeseries_file_path': str(tmp_path / 'whlt.feather')}
    return cfg


def test_electricity_for_heating_includes_all_central_heat_pump_instances(run_dem, tmp_path):
    # A19: compute_d_e_h looked up tech_instances['heat_pump_cp'], but the instances are stored as
    # 'heat_pump_cp_<instance key>', so their electricity was never included.
    model = run_dem(_hpcp_cfg(tmp_path, 2, lt=True), days=2)
    h = model.hourly_results()
    assert h['u_e_hpcp'].sum() > 0 and h['u_e_hpcplt'].sum() > 0
    expected = (h['u_e_hp'] + h['u_e_eh'] + h['u_e_hpcp'] + h['u_e_hpcplt']).to_numpy()
    np.testing.assert_allclose(h['d_e_h'].to_numpy(), expected, rtol=1e-9, atol=1e-6)
    model.energy_demand.compute_d_e_h(model.tech_instances)
    np.testing.assert_allclose(model.energy_demand.get_d_e_h(), expected, rtol=1e-9, atol=1e-6)


def test_unmet_district_heat_at_central_heat_pump_is_reported(run_dem, tmp_path, monkeypatch):
    # A19: X1::heat_hpcp was not among the reported unmet demand keys (lookup of 'heat_pump_cp' in tech_list),
    # so unmet heat there raised the internal-carrier error instead of being reported as d_h_unmet_dhn.
    from district_energy_model import dem_helper
    monkeypatch.setattr(dem_helper, 'unmet_demand_test', lambda *args, **kwargs: None)
    model = run_dem(_hpcp_cfg(tmp_path, 2, kw=100), days=2)
    h = model.hourly_results()
    assert h['d_h_unmet_dhn'].sum() > 1000
    assert h['v_h_hpcp'].max() == pytest.approx(200, rel=1e-6)


def test_forced_capacity_of_low_temperature_central_heat_pump_independent_of_energy_scaling(run_dem, tmp_path,
                                                                                            monkeypatch):
    # A20: with force_cap_max, energy_cap_equals of heat_pump_cp_lt was not divided by the energy scaling factor.
    from district_energy_model import dem_calliope
    pd.DataFrame({'v': np.full(8760, 2000.0)}).to_feather(tmp_path / 'whlt.feather')
    caps = {}
    orig_run = dem_calliope.CalliopeOptimiser.run_optimisation

    def run_optimisation(self, *args, **kwargs):
        opt_results, model = orig_run(self, *args, **kwargs)
        caps[self.energy_scaling_factor] = float(
            opt_results['energy_cap'].loc['X1::heat_pump_cp_lt_exist']) * self.energy_scaling_factor
        return opt_results, model

    monkeypatch.setattr(dem_calliope.CalliopeOptimiser, 'run_optimisation', run_optimisation)
    obj = {}
    for scaling in [1, 10]:
        model = run_dem({'heat_pump_cp_lt': {'deployment': True, 'kW_th_max': 3000, 'force_cap_max': True},
                         'waste_heat_low_temperature': {'deployment': True,
                                                        'timeseries_file_path': str(tmp_path / 'whlt.feather')},
                         'district_heating': {'demand_share_type': 'fixed', 'demand_share_val': 0.1,
                                              'heat_sources': {'heat_pump_cp_lt': True}},
                         'optimisation': OPT | {'calliope_energy_scaling_factor': scaling}}, days=2)
        obj[scaling] = model.total_cost()['objective']['total']
    assert caps[1] == pytest.approx(3000, rel=1e-6)
    assert caps[10] == pytest.approx(3000, rel=1e-6)
    assert obj[10] == pytest.approx(obj[1], rel=1e-6)


@pytest.mark.parametrize('force', [True, False])
@pytest.mark.parametrize('tech', ['heat_pump_cp_lt', 'heat_pump_cp'])
def test_cost_module_uses_forced_capacity_of_central_heat_pumps(run_dem, tmp_path, tech, force):
    # A53: HeatPumpCP / HeatPumpCPLT had no get_installed_cap override, so the cost module sized them on the
    # peak output although the optimiser builds kW_th_max with force_cap_max (energy_cap_equals).
    # Peak output without forcing: heat_pump_cp_lt ~2286 kW (limited by the waste heat), heat_pump_cp ~3233 kW.
    kw = 3000 if tech == 'heat_pump_cp_lt' else 4000
    if tech == 'heat_pump_cp_lt':
        pd.DataFrame({'v': np.full(8760, 2000.0)}).to_feather(tmp_path / 'whlt.feather')
        cfg = {'heat_pump_cp_lt': {'deployment': True, 'kW_th_max': kw, 'force_cap_max': force},
               'waste_heat_low_temperature': {'deployment': True, 'timeseries_file_path': str(tmp_path / 'whlt.feather')},
               'district_heating': {'demand_share_type': 'fixed', 'demand_share_val': 0.1,
                                    'heat_sources': {'heat_pump_cp_lt': True}}}
    else:
        cfg = {'heat_pump_cp': {'deployment': True, 'kW_th_max': kw, 'force_cap_max': force,
                                'cop_mode': 'constant', 'cop_constant_value': [3.0]},
               'district_heating': {'demand_share_type': 'fixed', 'demand_share_val': 0.1,
                                    'heat_sources': {'import': False, 'heat_pump_cp': True}}}
    model = run_dem(cfg | {'optimisation': OPT})
    keys = [k for k in model.tech_instances if k.startswith(tech) and (tech != 'heat_pump_cp' or k != 'heat_pump_cp_lt')]
    assert len(keys) == 1, keys
    hp = model.tech_instances[keys[0]]
    peak = hp.get_output().max()
    assert 0 < peak < 0.9 * kw
    assert hp.get_installed_cap() == pytest.approx(kw if force else peak, rel=1e-9)
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'],
                                                                      rel=1e-6, abs=1)



@pytest.mark.parametrize('tech, short, inp, fluid, eta_e, eta_h', [
    ('wood_gasification_upgrade_hydrogen', 'wguh', 'u_wd_wguh', None, 0.1, 0.126),
    ('anaerobic_digestion_upgrade_hydrogen', 'aguh', 'u_wet_bm_aguh', False, 0.0135, 0.079),
    ('anaerobic_digestion_upgrade_hydrogen', 'aguh', 'u_wet_bm_aguh', True, 0.0205, 0.087),
])
def test_hydrogen_upgrading_adds_methane_from_hydrogen_to_gas_output(run_dem, tech, short, inp, fluid, eta_e, eta_h):
    # A41: the techs consumed hydrogen to methanise the CO2 of the raw gas, but their gas output
    # was only efficiency_primary per kWh input; the methane from the hydrogen was missing.
    # Gas demand is met by the tech only (no gas import, fixed gas boiler share).
    cfg = {tech: {'deployment': True},
           'hydrogen_production': {'deployment': True},
           'supply': {'gas_import': False},
           'gas_boiler': {'fixed_demand_share': True, 'fixed_demand_share_val': 0.005},
           'district_heating': {'heat_sources': {'biomass': True}},
           'optimisation': OPT}
    if fluid is not None:
        cfg[tech]['fluid'] = fluid
    model = run_dem(cfg, days=2)
    df = model.hourly_results()
    p = model.scen_techs[tech]
    eta, eta_hyd, m = p['efficiency_primary'], p['efficiency_secondary'], p['methane_percentage']
    x = eta * (1 - m) / m  # methane from hydrogen per kWh input (methanised CO2)
    u, gas, hyd = df[inp].sum(), df[f'v_gas_{short}'].sum(), df[f'u_hyd_{short}'].sum()
    assert u > 0
    assert gas / u == pytest.approx(eta / m, rel=1e-6)  # wguh 1.0417 (before 0.625), aguh 0.5 (before 0.3)
    assert gas - eta * u == pytest.approx(eta_hyd * hyd, rel=1e-6)
    assert hyd / u == pytest.approx(x / eta_hyd, rel=1e-6)
    assert df[f'u_e_{short}'].sum() / u == pytest.approx(x * eta_e, rel=1e-6)
    assert df[f'v_h_{short}'].sum() / u == pytest.approx(x * eta_h, rel=1e-6)



def _existing_capacities(tech_instances):
    out = {t: tech_instances[t].existing
           for t in ['heat_pump', 'oil_boiler', 'gas_boiler', 'wood_boiler', 'electric_heater']}
    out['solar_pvrooftop'] = sum(i._existing for i in tech_instances['solar_pvrooftop']._installations)
    return out


def test_short_optimisation_uses_annual_existing_capacities(run_dem, monkeypatch):
    # A11: in optimisations, existing capacities were the peaks of the simulated days
    # (7 days: heat pumps 1,890 kW instead of 3,450 kW, rooftop PV 2.9 MW instead of 10.0 MW),
    # so short optimisations bought existing capacity again.
    from district_energy_model import dem_costs
    existing = []
    orig_old = dem_costs.get_old_capacities

    def old_capacities(tech_instances, debug=False):
        out = orig_old(tech_instances, debug)
        existing.append(_existing_capacities(tech_instances))
        return out

    monkeypatch.setattr(dem_costs, 'get_old_capacities', old_capacities)
    full = run_dem({}, days=365).hourly_results()  # simulation: annual peaks
    model = run_dem({'optimisation': OPT}, days=7)
    assert existing[0]['heat_pump'] == pytest.approx(full['v_h_hp'].max(), rel=1e-9)
    for t, cap in existing[0].items():
        assert cap > 0, t
        assert existing[1][t] == pytest.approx(cap, rel=1e-9), t
    # the optimiser uses them (no generator renovation: all existing capacity without capex):
    assert model.tech_instances['heat_pump'].existing == pytest.approx(existing[0]['heat_pump'], rel=1e-9)
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=1e-4)


def test_district_heating_categories_in_short_optimisation(run_dem):
    # A12: grid categories with total renovation were sized with the peak heat demand of the
    # simulated days (grid capex per kW 83 % higher in 7-day runs).
    cfg = {'scenarios': {'demand_side': True},
           'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                           'total_renovation': True}}
    full = run_dem(cfg, days=365).tech_instances['district_heating']
    model = run_dem(cfg | {'optimisation': OPT}, days=7)
    dh = model.tech_instances['district_heating']
    np.testing.assert_allclose(dh._kW_th_max_grid_categories, full._kW_th_max_grid_categories, rtol=1e-9)
    np.testing.assert_allclose(dh._investment_cost_grid_categories, full._investment_cost_grid_categories,
                               rtol=1e-9)
    objective = model.total_cost()['objective']['total']
    assert cost_overview(model)['monetary']['total'] == pytest.approx(objective, rel=1e-4)


@requires_data
@requires_solver
def test_legacy_storage_flags_are_ignored_in_optimisation(run_dem):
    # A15: manual storage flags are ignored (with a warning) in optimisations.
    base = {'optimisation': OPT, 'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 5e4}}
    ref = run_dem(base)
    with pytest.warns(UserWarning, match='ignored in optimisations'):
        flagged = run_dem({**base, 'scenarios': {'thermal_energy_storage': True,
                                                  'battery_energy_storage': True},
                           'thermal_energy_storage_scenario': {'capacity_kWh': 2e4}})
    pd.testing.assert_frame_equal(flagged.hourly_results(), ref.hourly_results())
    assert cost_overview(flagged)['monetary'] == pytest.approx(cost_overview(ref)['monetary'])
    # the optimiser's capacity (<= capacity_kWh_max) is the cost basis:
    tes = flagged.tech_instances['tes_decentralised']
    assert 0 < tes.get_cap() <= 5e4 + 1e-6
    costs = flagged.total_cost()
    costs = costs.get('Kostenmodul', costs)['monetary_breakdown']['tes_decentralised']
    assert costs['opex'] == pytest.approx(tes._maintenance_cost * tes.get_cap() * 7 / 365)


@requires_data
@requires_solver
def test_combined_storage_scenario_is_ignored_in_optimisation(run_dem):
    # A15: the combined manual storage scenario is ignored (with a warning) in
    # optimisations instead of raising the validator error.
    base = {'optimisation': OPT, 'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 5e4}}
    ref = run_dem(base)
    sizes = {'bes': {'capacity_kWh': 1e4, 'initial_charge': 0.0},
             'tes_decentralised': {'capacity_kWh': 2e4, 'initial_charge': 0.0}}
    with pytest.warns(UserWarning, match='scenario_battery_plus_thermal_energy_storage is a manual'):
        flagged = run_dem({**base,
                           'scenarios': {'scenario_battery_plus_thermal_energy_storage': True},
                           'scenario_battery_plus_thermal_energy_storage': {'storages': sizes}})
    pd.testing.assert_frame_equal(flagged.hourly_results(), ref.hourly_results())
    assert cost_overview(flagged)['monetary'] == pytest.approx(cost_overview(ref)['monetary'])


@requires_data
@requires_solver
def test_cost_module_uses_maximum_and_forced_capacity_of_storages(run_dem):
    # A54: in optimisations the optimised (forced) storage capacity is costed,
    # as in the objective (simulations only cost operated capacity).
    model = run_dem({'optimisation': OPT,
                     'tes': {'deployment': True, 'capacity_kWh_max': 1e5, 'force_cap_max': True},
                     'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 1e5},
                     'gtes': {'deployment': True, 'capacity_kWh_max': 1e5}})
    costs = model.total_cost()['Kostenmodul']['monetary_breakdown']
    assert model.tech_instances['tes'].get_cap() == pytest.approx(1e5, rel=1e-6)
    assert costs['tes']['annualized_capex'] > 0
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


@requires_data
@requires_solver
def test_total_renovation_without_generator_renovation_only_remaining_stock_capex_free(run_dem):
    # A13: in optimisations only the old heat generators left after total renovation are capex-free
    # (the reassigned demand goes to 'other', so the existing share of each type is 1, applied to the
    # peak after the demand side scenario); before, the base peak incl. removed generators was free.
    def cfg(total_renovation):
        return {'scenarios': {'demand_side': True},
                'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2040},
                                'heat_generator_renovation': False, 'total_renovation': total_renovation,
                                'use_constant_total_renovation_rate': True},
                'optimisation': OPT}
    model = run_dem(cfg(True), days=2)
    model_no_renovation = run_dem(cfg(False), days=2)
    for tech in ['oil_boiler', 'gas_boiler', 'wood_boiler']:
        t = model.tech_instances[tech]
        zero_capex, one_to_one, _ = t.get_replacement_caps()
        assert t.get_existing_rate() == pytest.approx(1.0, rel=1e-12), tech
        assert one_to_one == 0.0, tech
        assert zero_capex == pytest.approx(t.get_replacement_reference_peak(), rel=1e-9), tech
        base_zero_capex, _, _ = model_no_renovation.tech_instances[tech].get_replacement_caps()
        assert zero_capex < 0.95 * base_zero_capex, tech


@requires_data
@requires_solver
def test_local_wood_is_an_annual_budget_in_optimisations(run_dem):
    # A42: without wood import and without wood storage, wood boilers can use local
    # wood above the flat hourly potential, as long as the budget of the period is kept
    # (before: infeasible, the hourly demand peaks exceed 1/8760 of the potential).
    model = run_dem({'optimisation': OPT,
                     'supply': {'wood_import': False},
                     'wood_boiler': {'fixed_demand_share': True, 'fixed_demand_share_val': 0.01}})
    s = model.supply
    pot = np.asarray(s.get_s_wd_pot(), dtype=float)
    s_wd = np.asarray(s.get_s_wd(), dtype=float)
    rem = np.asarray(s.get_s_wd_rem(), dtype=float)
    assert s_wd.sum() > 0
    assert s_wd.sum() <= pot.sum() * (1 + 1e-6)
    assert (s_wd > pot * (1 + 1e-6)).any()
    assert (rem >= 0).all()
    assert rem.sum() == pytest.approx(pot.sum() - s_wd.sum(), rel=1e-6, abs=1e-3)
    assert cost_overview(model)['monetary']['total'] == pytest.approx(model.total_cost()['objective']['total'], rel=1e-6, abs=1)


def _calliope_production(model, carrier):
    # Production of a carrier by supply and conversion techs, weighted by the timestep weights
    # (denominator of Calliope's total_levelised_cost; in Calliope's (scaled) energy units).
    md = model.model._model_data
    ltc = [x for x in md.loc_tech_carriers_supply_conversion_all.values if x.endswith('::' + carrier)]
    return float((md['carrier_prod'].loc[ltc] * md.timestep_weights).sum())


@requires_data
@requires_solver
@pytest.mark.parametrize('weights', [{}, {'objective_monetary': 1e-5, 'objective_co2': 1.0}], ids=['monetary', 'co2'])
def test_levelised_costs_include_tes_site_base_costs(run_dem, weights):
    # A55: the monetary total contains the TES site base capex and maintenance added by the
    # custom constraints (not part of Calliope's cost sum); the levelised costs must contain
    # them as well. Also in CO2-weighted runs (monetary total derived from the objective / 1e-5).
    cfg = _tes_cfg(_tes_site()) | {'grid_supply': {'tariff_mode': 'const'}, 'optimisation': OPT | weights}
    model = run_dem(cfg)
    costs = model.total_cost()
    site = _tes_site()
    r, n, days = site['interest_rate'], site['lifetime'], 7
    base_cost = (site['capex_base'] * r * (1 + r)**n / ((1 + r)**n - 1) + site['maintenance_cost_base']) * days / 365
    calliope_sum = float(model.model.results['cost'].loc['monetary'].values.sum())
    assert costs['monetary']['total'] == pytest.approx(calliope_sum + base_cost, rel=1e-6)
    for carrier in ['heat', 'electricity']:
        assert costs['monetary'][f'{carrier}_tlc'] * _calliope_production(model, carrier) ==\
            pytest.approx(costs['monetary']['total'], rel=1e-6), carrier
        # CO2 levelised costs are unchanged (custom constraints add only monetary costs):
        assert costs['co2'][f'{carrier}_tlc'] ==\
            float(model.model.results['total_levelised_cost'].loc[carrier].loc['emissions_co2']), carrier


@requires_data
@requires_solver
def test_levelised_costs_without_custom_constraint_costs_are_calliope_values(run_dem):
    # A55: without TES sites, the levelised costs are Calliope's values.
    model = run_dem({'grid_supply': {'tariff_mode': 'const'}, 'optimisation': OPT})
    costs = model.total_cost()
    tlc = model.model.results['total_levelised_cost']
    for carrier in ['heat', 'electricity']:
        assert costs['monetary'][f'{carrier}_tlc'] == pytest.approx(float(tlc.loc[carrier].loc['monetary']), rel=1e-9)
        assert costs['co2'][f'{carrier}_tlc'] == float(tlc.loc[carrier].loc['emissions_co2'])


def _dh_current_share_run(run_dem, share_type, district=2762, extra=None, quiet=True):
    cfg = {'simulation': {'district_number': district}, 'grid_supply': {'tariff_mode': 'const'}, 'scenarios': {'demand_side': True},
           'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}, 'total_renovation': True},
           'district_heating': {'demand_share_type': share_type, **(extra or {})}, 'optimisation': OPT}
    model = run_dem(cfg, days=7, quiet=quiet)  # 7 winter days (from 1 January)
    df = model.hourly_results()
    return model, model.tech_instances['district_heating'], df['v_h_dh'].to_numpy() / df['d_h'].to_numpy()


@requires_data
@requires_solver
def test_district_heating_share_fixed_to_current_share(run_dem, capsys):
    # 'fixed_current': DH supplies the share of the buildings connected today in every hour, within
    # the existing network (no expansion).
    model, dh, share = _dh_current_share_run(run_dem, 'fixed_current', quiet=False)
    logged = [line for line in capsys.readouterr().out.splitlines() if 'District heating share (fixed_current)' in line]
    s = dh.get_demand_share_val()
    assert 0.05 < s < 0.5  # Allschwil 2050: 0.1136
    assert float(logged[-1].split(':')[1].split()[0]) == pytest.approx(s, abs=1e-6)
    np.testing.assert_allclose(share, s, rtol=1e-6)
    hubs = dh.get_v_h_by_categories()
    assert np.sum(hubs[0]) > 0
    for i in range(1, 4):
        assert np.abs(hubs[i]).max() == pytest.approx(0, abs=1e-3), i


@requires_data
@requires_solver
def test_district_heating_share_at_least_current_share(run_dem):
    # 'min_current' with cheap DH import: at least the current share in every hour.
    model, dh, share = _dh_current_share_run(run_dem, 'min_current', extra={'tariff_CHFpkWh': 0.03})
    assert dh.get_demand_share_type() == 'min'
    assert (share >= dh.get_demand_share_val() * (1 - 1e-6)).all()


@requires_data
@requires_solver
def test_current_district_heating_share_without_district_heating(run_dem):
    # Kammersrohr has no buildings on DH: share 0, DH fixed to 0, feasible.
    model, dh, share = _dh_current_share_run(run_dem, 'fixed_current', district=2549)
    assert dh.get_demand_share_val() == 0.0
    assert np.abs(model.hourly_results()['v_h_dh']).max() == pytest.approx(0, abs=1e-6)
    assert model.annual_results()['d_h_unmet_yr'] == pytest.approx(0, abs=1)
