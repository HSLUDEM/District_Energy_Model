"""Simulation runs (no optimisation): energy balances, scenarios, costs and emissions."""
import numpy as np
import pandas as pd
import pytest

from conftest import ROOT, cost_overview, deep_update, requires_data

ALL_SCENARIOS = {'demand_side': True, 'fossil_heater_retrofit': True, 'pv_integration': True,
                 'wind_integration': True, 'nuclear_phaseout': True, 'battery_energy_storage': True}


def heat_generation(df):
    cols = [c for c in df.columns if c.startswith('v_h_')
            and not any(s in c for s in ['_pot', '_cons', '_exp', '_remain', '_kWhpkW'])]
    return df[cols].sum(axis=1)


@requires_data
@pytest.mark.parametrize('cfg', [
    {},
    {'scenarios': ALL_SCENARIOS},
    {'scenarios': {'demand_side': True},
     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}}},
    {'oil_boiler': {'deployment': False}},  # deployment is only relevant for optimisation
])
def test_heat_balance_and_finite_results(run_dem, cfg):
    df = run_dem(cfg).hourly_results()
    num = df.select_dtypes('number')
    assert np.isfinite(num.to_numpy()).all()
    assert np.allclose(heat_generation(df) - df['d_h_unmet'], df['d_h'], atol=0.1)


@requires_data
def test_fossil_heater_retrofit_updates_fuel_and_emissions(run_dem):
    base = run_dem({})
    fhr = run_dem({'scenarios': {'fossil_heater_retrofit': True}})
    yr = fhr.annual_results()
    assert yr['v_h_ob_yr'] == pytest.approx(0, abs=1) and yr['v_h_gb_yr'] == pytest.approx(0, abs=1)
    assert yr['m_oil_yr'] == pytest.approx(0, abs=1) and yr['m_gas_yr'] == pytest.approx(0, abs=1)
    assert cost_overview(fhr)['co2'] < 0.5 * cost_overview(base)['co2']


@requires_data
def test_v_co2_tot_matches_cost_module(run_dem):
    for cfg in [{}, {'scenarios': {'demand_side': True}}]:
        model = run_dem(cfg)
        assert model.annual_results()['v_co2_tot_yr'] == pytest.approx(cost_overview(model)['co2'], rel=1e-6)


@requires_data
def test_unused_wet_biomass_is_not_charged(run_dem):
    costs = run_dem({}).total_cost()
    assert costs['monetary_breakdown']['wet_biomass'] == pytest.approx(0.0)


@requires_data
def test_heat_pump_cop_independent_of_number_of_days(run_dem):
    cfg = {'scenarios': {'fossil_heater_retrofit': True}}
    short = run_dem(cfg, days=7).hourly_results()
    full = run_dem(cfg, days=365).hourly_results().iloc[:168]
    assert short['v_h_hp'].sum() == pytest.approx(full['v_h_hp'].sum(), rel=1e-9)
    assert short['u_e_hp'].sum() == pytest.approx(full['u_e_hp'].sum(), rel=1e-3)


@requires_data
def test_future_climate_without_total_renovation(run_dem):
    ds = {'scenarios': {'demand_side': True},
          'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                          'heat_generator_renovation': True, 'ev_integration': False}}
    today = run_dem({}, days=365)  # first: independent of launch() modifying the defaults
    no_renov = run_dem(ds | {'demand_side': ds['demand_side'] | {'total_renovation': False}}, days=365)
    rate0 = run_dem(ds | {'demand_side': ds['demand_side'] | {'total_renovation': True,
                                                              'use_constant_total_renovation_rate': True,
                                                              'constant_total_renovation_rate': 0.0}}, days=365)
    assert no_renov.annual_results()['d_h_yr'] == pytest.approx(rate0.annual_results()['d_h_yr'], rel=1e-9)
    assert no_renov.annual_results()['d_h_yr'] != pytest.approx(today.annual_results()['d_h_yr'], rel=1e-3)


@requires_data
def test_constant_renovation_rate_splits_by_weight(run_dem):
    # A3: with the constant renovation rate the building period GBAUP must not be averaged
    # with 8023 (renovation counted twice: 100 % of space heating with the new-building profile
    # in 2050). Old buildings (GBAUP <= 8015) get the new profile by their renovation weight.
    ds = {'scenarios': {'demand_side': True},
          'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}}}
    no_renov = run_dem(ds | {'demand_side': ds['demand_side'] | {'total_renovation': False}})
    model = run_dem(ds)  # defaults: constant rate 0.018
    gbaup = no_renov.df_com_yr['GBAUP'].astype(float)  # building periods (codes 8011-8023)
    df = model.df_com_yr
    d = df['d_h_s_yr_future_renov_adjusted']
    w = df['total_renovation_flag'].astype(float)
    old = gbaup <= 8015
    assert 0.2 < (d * w).sum() / d.sum() < 0.6  # mean renovation weight (Allschwil 2050: 0.38)
    ed = model.energy_demand
    share_new = ed._d_h_s_new_yr / d.sum()
    lower = (d[gbaup > 8015].sum() + (d[old] * w[old]).sum()) / d.sum()
    upper = lower + d[gbaup.isna()].sum() / d.sum()  # buildings without GBAUP (A4)
    assert lower - 1e-9 <= share_new <= upper + 1e-9
    assert share_new < 0.8  # before: 1.0
    assert ed._d_h_s_new_yr + ed._d_h_s_old_yr == pytest.approx(d.sum(), rel=0.02)
    assert df['GBAUP'].astype(float).fillna(0).equals(gbaup.fillna(0))  # period codes not averaged


@requires_data
def test_cop_mode_from_file(run_dem, tmp_path):
    cop = 3.0 + 0.5 * np.sin(np.arange(8760) / 24 * 2 * np.pi)
    pd.DataFrame({'cop': cop}).to_feather(tmp_path / 'cop.feather')
    df = run_dem({'heat_pump': {'cop_mode': 'from_file',
                                'cop_timeseries_file_path': str(tmp_path / 'cop.feather')}}).hourly_results()
    assert np.allclose(df['cops_hp_existing'], cop[:len(df)])


@requires_data
def test_pv_efficiency_scales_potential(run_dem):
    lo = run_dem({'solar_pvrooftop': {'eta_overall': 0.1}}).annual_results()
    hi = run_dem({'solar_pvrooftop': {'eta_overall': 0.3}}).annual_results()
    assert lo['v_e_pvrooftop_yr'] == pytest.approx(hi['v_e_pvrooftop_yr'])  # existing PV
    remain = lambda a: a['v_e_pvrooftop_pot_yr'] - a['v_e_pvrooftop_yr']
    assert remain(hi) / remain(lo) == pytest.approx(3.0, rel=1e-6)
    assert lo['v_h_solarthermalrooftop_pot_yr'] == pytest.approx(hi['v_h_solarthermalrooftop_pot_yr'])


@requires_data
def test_district_heating_tariff_in_costs(run_dem):
    lo = run_dem({'district_heating': {'tariff_CHFpkWh': 0.1}}).total_cost()
    hi = run_dem({'district_heating': {'tariff_CHFpkWh': 0.2}}).total_cost()
    e = lambda c: c['monetary_breakdown']['district_heating']['energy_costs']
    assert e(hi) == pytest.approx(2 * e(lo))


@requires_data
def test_no_nan_costs_without_pv_potential_groups(run_dem):
    model = run_dem({'simulation': {'district_number': 2549}})  # Kammersrohr
    assert np.isfinite(cost_overview(model)['monetary']['total'])


@requires_data
def test_custom_district_numeric_name(run_dem):
    com = pd.read_feather(ROOT / 'data/master_data/master_data_general.feather', columns=['EGID', 'GGDENR'])
    egids = [int(e) for e in com.loc[com['GGDENR'] == 2762, 'EGID'].iloc[:50]]
    model = run_dem({'meta_data': {'custom_district': {'implemented': True, 'EGID_List': egids,
                                                       'custom_district_name': 5}}}, days=1)
    assert model.annual_results()['d_h_yr'] > 0


@requires_data
def test_storage_scenario_has_no_free_initial_energy(run_dem):
    df = run_dem({'scenarios': {'thermal_energy_storage': True, 'pv_integration': True},
                  'tes_decentralised': {'deployment': True},
                  'thermal_energy_storage_scenario': {'capacity_kWh': 2e7}}).hourly_results()
    stored_at_start = df['q_h_tesdc'].iloc[0] - df['u_h_tesdc'].iloc[0] + df['v_h_tesdc'].iloc[0]
    assert df['v_h_tesdc'].sum() <= df['u_h_tesdc'].sum() + stored_at_start + 1e-6
    assert stored_at_start == pytest.approx(0, abs=1)


def _egids(*municipalities):
    com = pd.read_feather(ROOT / 'data/master_data/master_data_general.feather', columns=['EGID', 'GGDENR'])
    return [int(e) for e in com.loc[com['GGDENR'].isin(municipalities), 'EGID']]


@requires_data
def test_custom_district_of_whole_municipality_reproduces_it(run_dem):
    munic = run_dem({'simulation': {'district_number': 448}}).annual_results()  # Villeret
    custom = run_dem({'meta_data': {'custom_district': {
        'implemented': True, 'EGID_List': _egids(448), 'custom_district_name': 'all_448'}}}).annual_results()
    for key in ['d_e_yr', 'd_e_ind_yr', 'd_e_ser_yr', 'd_e_loss_yr', 'd_e_pump_yr', 's_wet_bm_yr',
                'd_h_yr', 'v_e_wp_yr', 'v_e_wp_pot_yr']:
        assert custom[key] == pytest.approx(munic[key], rel=1e-6, abs=1e-3), key


@requires_data
def test_custom_district_of_two_municipalities_wind(run_dem):
    a = run_dem({'simulation': {'district_number': 448}}).annual_results()
    b = run_dem({'simulation': {'district_number': 434}}).annual_results()
    ab = run_dem({'meta_data': {'custom_district': {
        'implemented': True, 'EGID_List': _egids(448, 434), 'custom_district_name': 'pair'}}}).annual_results()
    for key in ['v_e_wp_yr', 'v_e_wp_pot_yr']:
        assert ab[key] == pytest.approx(a[key] + b[key], rel=1e-6), key


@requires_data
def test_act_on_fossil_heater_retrofit_without_generator_renovation(run_dem):
    model = run_dem({'scenarios': {'demand_side': True},
                     'demand_side': {'act_on_fossil_heater_retrofit': True, 'heat_generator_renovation': False}}, days=2)
    assert model.annual_results()['d_h_yr'] > 0


def _plot_traces(path):
    import json
    import re
    html = open(path).read()
    data = re.search(r'Plotly\.newPlot\(\s*"[^"]+",\s*(\[.*?\])\s*,\s*\{', html, re.S).group(1)
    return json.loads(data)


@requires_data
def test_annual_share_plot_shows_pv_and_other_heat(run_dem, tmp_path):
    model = run_dem({'simulation': {'generate_plots': True, 'save_results': True},
                     'scenarios': {'pv_integration': True}})
    yr, out = model.annual_results(), model.results_path
    shares = {t['name']: t['y'][0] for t in _plot_traces(f'{out}/heat_electricity_yr.html')}
    assert shares['Solar PV'] > 0 and yr['v_e_pvrooftop_cons_yr'] > 0
    assert shares['Other'] > 0 and yr['v_h_other_yr'] > 0


@requires_data
def test_hp_cop_without_division_warning(run_dem):
    # GitHub issues #53 and #66: the heating curves reach the outdoor temperature above 15 degC
    import warnings
    with warnings.catch_warnings():
        warnings.filterwarnings('error', message='divide by zero', category=RuntimeWarning)
        run_dem(days=1)



def _temperature_gap_hours(com_nr, year, n_hours):
    raw = pd.read_feather(f'{ROOT}/data/weather_data/community_files/{com_nr}.feather')[year].to_numpy()
    gap = np.where(np.isnan(raw))[0]
    return gap[gap < n_hours]


@requires_data
def test_temperature_gaps_stop_the_model(run_dem):
    # GitHub issue #59: municipality 4511 has no temperatures for 507 hours of 2016 (hours 921-4566)
    with pytest.raises(ValueError, match='FAULTY TEMPERATURE DATA'):
        run_dem({'simulation': {'district_number': 4511}}, days=1)


@requires_data
def test_temperature_gaps_allowed_give_cop_2(run_dem):
    # GitHub issue #59: with allow_temperature_data_gaps a (red) warning, COP 2.0 in the gaps
    hours = _temperature_gap_hours(4511, 2016, 60 * 24)
    assert len(hours) > 24
    with pytest.warns(UserWarning, match='FAULTY TEMPERATURE DATA') as w:
        model = run_dem({'simulation': {'district_number': 4511, 'allow_temperature_data_gaps': True}}, days=60)
    assert any(str(x.message).startswith('\033[91m') for x in w)
    hp = model.tech_instances['heat_pump']
    for cop in [hp._cops_existing, hp._cops_new]:
        assert np.all(cop[hours] == 2.0)  # before: 1.0 (NaN replaced)
        assert not np.isnan(cop).any()


def _df_com_old_mask(df):
    return df['GBAUP'].isna() | (df['GBAUP'] <= 8015)


def _raw_building_period(com_nr):
    """GBAUP and GBAUJ of the master data (before the fill), indexed by EGID."""
    com = pd.read_feather(ROOT / 'data/master_data/master_data_general.feather',
                          columns=['EGID', 'GGDENR', 'GBAUP', 'GBAUJ'])
    return com.loc[com['GGDENR'] == com_nr].set_index('EGID')


@requires_data
def test_buildings_without_building_period_keep_their_space_heating(run_dem):
    # A4: 62 of 2055 buildings of Wuerenlingen have no GBAUP (21 % of the space heating). With the
    # constant renovation rate (default), GBAUP became <NA> (Int64) and these buildings were in
    # neither the old nor the new group: -17 % space heating in the hourly profile (2050).
    model = run_dem({'simulation': {'district_number': 4047},
                     'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}}}, days=365)
    df = model.df_com_yr
    assert _raw_building_period(4047)['GBAUP'].isna().sum() > 0
    buildings = df['d_h_s_yr_future_renov_adjusted'].sum()
    assert model.energy_demand._d_h_s.sum() == pytest.approx(buildings, rel=1e-6)
    assert model.annual_results()['d_h_s_yr'] == pytest.approx(buildings, rel=1e-6)


@requires_data
def test_buildings_without_building_period_count_as_old(run_dem):
    # A28: without demand side (float GBAUP), compute_d_h_yr() put buildings without GBAUP into
    # the new group (12 degC), while add_future_demand_col() scaled them as old (15 degC).
    # Both treat them as old now (as if built before 1919).
    model = run_dem({'simulation': {'district_number': 4047}}, days=1)
    df = model.df_com_yr
    raw = _raw_building_period(4047)
    old = df['EGID'].map(raw['GBAUP'].isna() | (raw['GBAUP'] <= 8015)).astype(bool)
    sh = df['space_heating_demand_estimation_kWh']
    assert sh[df['EGID'].map(raw['GBAUP'].isna()).astype(bool)].sum() > 0
    assert model.energy_demand._d_h_s_old_yr == pytest.approx(sh[old].sum(), rel=1e-9)
    assert model.energy_demand._d_h_s_new_yr == pytest.approx(sh[~old].sum(), rel=1e-9)


@requires_data
def test_buildings_without_building_period_get_the_oldest_period(run_dem):
    # A4: buildings without GBAUP (and without GBAUJ, as all of them in the master data) get
    # 8011 (before 1919). The cached community file keeps the raw data.
    model = run_dem({'simulation': {'district_number': 4047}}, days=1)
    df = model.df_com_yr.set_index('EGID')
    raw = _raw_building_period(4047)
    missing = raw.index[raw['GBAUP'].isna() & raw['GBAUJ'].isna()]
    assert len(missing) > 0
    assert df['GBAUP'].notna().all()
    assert (df.loc[missing, 'GBAUP'] == 8011).all()
    given = raw.index[raw['GBAUP'].notna()]
    assert (df.loc[given, 'GBAUP'] == raw.loc[given, 'GBAUP']).all()
    cache = pd.read_csv(f"{model.paths.com_data_dir}{model.com_name_}.csv", usecols=['GBAUP'])
    assert cache['GBAUP'].isna().sum() == len(missing)


def test_building_period_from_construction_year():
    # A4: GBAUP from GBAUJ by the GWR classes (8011 before 1919, ..., 8023 from 2016).
    from district_energy_model.dem_demand import fill_building_period
    years = [1500, 1918, 1919, 1945, 1946, 1960, 1961, 1970, 1971, 1980, 1981, 1985, 1986, 1990,
             1991, 1995, 1996, 2000, 2001, 2005, 2006, 2010, 2011, 2015, 2016, 2024]
    expected = [8011, 8011] + [p for p in range(8012, 8023) for _ in (0, 1)] + [8023, 8023]
    df = pd.DataFrame({'GBAUJ': years + [np.nan, 1990], 'GBAUP': [np.nan] * len(years) + [np.nan, 8014]})
    out = fill_building_period(df)
    assert out['GBAUP'].tolist() == expected + [8011, 8014]  # given GBAUP is kept
    assert df['GBAUP'].isna().sum() == len(years) + 1  # input unchanged


@requires_data
def test_building_period_from_construction_year_matches_master_data():
    # A4: the GBAUJ -> GBAUP mapping reproduces GBAUP of all buildings that have both.
    from district_energy_model.dem_demand import gbaup_from_gbauj
    com = pd.read_feather(ROOT / 'data/master_data/master_data_general.feather', columns=['GBAUP', 'GBAUJ']).dropna()
    assert (gbaup_from_gbauj(com['GBAUJ']) == com['GBAUP']).all()


@requires_data
def test_buildings_lost_in_old_new_split_raise(run_dem, monkeypatch):
    # A4: a split that loses buildings (here: no fill, <NA> in both groups, as before the fix)
    # must stop the model instead of silently reducing the space heating demand.
    from district_energy_model import dem_demand
    monkeypatch.setattr(dem_demand, 'fill_building_period', lambda df: df)
    monkeypatch.setattr(dem_demand, 'is_old_building', lambda gbaup: gbaup.astype('Int64') <= 8015)
    with pytest.raises(ValueError, match=r'municipality 4047.*do not add up.*Missing'):
        run_dem({'simulation': {'district_number': 4047}}, days=1)


def _dh_grid_costs(model, days):
    """District heating grid costs (annualised capex, maintenance) of the cost module, scaled to a year."""
    dh = model.total_cost()['monetary_breakdown']['district_heating']
    return dh['annualized_capex'] * 365 / days, dh['opex'] * 365 / days


@requires_data
def test_simulation_charges_existing_district_heating_grid(run_dem):
    # A7: simulations had no grid costs (maintenance of the existing grid missing)
    model = run_dem({}, days=7)
    dh = model.tech_instances['district_heating']
    peak = dh.get_v_h().max()
    assert 0 < peak <= dh._kW_th_max_grid_categories[0]  # existing grid suffices
    capex, opex = _dh_grid_costs(model, 7)
    assert capex == pytest.approx(0.0)
    assert opex == pytest.approx(dh._maintenance_cost_grid_categories[0] * peak, rel=1e-9)  # ~7.3 CHF/kW/a
    assert opex > 0


_DH70_SH = {'v_h_eh': 0.0, 'v_h_hp': 0.15, 'v_h_dh': 0.7, 'v_h_gb': 0.05, 'v_h_ob': 0.05,
            'v_h_wb': 0.05, 'v_h_solar': 0.0, 'v_h_other': 0.0}
_DH70 = {'scenarios': {'demand_side': True},
         'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                         'total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios': _DH70_SH}}


def _dh_categories(model):
    from district_energy_model.dem_costs import annuity_factor
    dh = model.tech_instances['district_heating']
    af = annuity_factor(dh._lifetime, dh._interest_rate)
    return (dh, dh._kW_th_max_grid_categories, dh._investment_cost_grid_categories,
            dh._maintenance_cost_grid_categories, af)


@requires_data
def test_simulation_charges_district_heating_grid_expansion(run_dem):
    # A7: renovated buildings reassigned to district heating (70 %, 2050) expand the grid; the
    # expansion beyond the existing grid was free in simulations. Default input
    # district_heating.simulation_grid_category_fill = 'cheapest_first'.
    # 30 days (January, contains the annual peak): with the categories sized with the future
    # peak/annual ratio, the peak of the first 7 days fits into the existing grid (Allschwil).
    model = run_dem(_DH70, days=30)
    dh, caps, inv, mnt, af = _dh_categories(model)
    expansion = dh.get_v_h().max() - caps[0]
    # Hand calculation: existing grid full, the expansion in the expansion category with the
    # lowest annual cost per kW (as the optimiser chooses), if it fits there
    cheapest = min(range(1, len(caps)), key=lambda i: inv[i] * af + mnt[i])
    assert 0 < expansion <= caps[cheapest]
    capex, opex = _dh_grid_costs(model, 30)
    assert capex == pytest.approx(inv[cheapest] * expansion * af, rel=1e-9)
    assert opex == pytest.approx(mnt[0] * caps[0] + mnt[cheapest] * expansion, rel=1e-9)
    assert capex > 0


@requires_data
def test_simulation_grid_expansion_in_category_order(run_dem, monkeypatch):
    # A7: with 'category_order' the peak output fills the existing grid (category 0) first, then
    # the expansion categories 1, 2, 3 in this order (nearest buildings first), each up to its
    # capacity, independent of their costs (Allschwil: cheapest is 2, then 3, then 1).
    # The capacities of categories 1-3 are set to 50 %, 30 % and 100 % of the expansion (peak minus
    # existing grid) so that 1 and 2 overflow and the rest lands in 3, whatever the computed
    # capacities are (they depend on the heat demand and its peak/annual ratio). 30 days (January):
    # the peak exceeds the existing grid.
    from district_energy_model.techs.dem_tech_district_heating import DistrictHeating
    split = DistrictHeating.compute_v_h_by_categories

    def split_with_test_capacities(self):
        expansion = float(np.max(self._v_h)) - self._kW_th_max_grid_categories[0]
        self._kW_th_max_grid_categories = [self._kW_th_max_grid_categories[0],
                                           0.5 * expansion, 0.3 * expansion, expansion]
        split(self)

    monkeypatch.setattr(DistrictHeating, 'compute_v_h_by_categories', split_with_test_capacities)
    model = run_dem(deep_update(_DH70, {'district_heating': {'simulation_grid_category_fill': 'category_order'}}),
                    days=30)
    dh, caps, inv, mnt, af = _dh_categories(model)
    assert dh.num_dh_categories == 3
    expansion = dh.get_v_h().max() - caps[0]
    assert expansion > 0
    cheapest = sorted(range(1, 4), key=lambda i: inv[i] * af + mnt[i])
    assert cheapest != [1, 2, 3]  # the fill order is not the cost order
    expected = [caps[0], 0.5 * expansion, 0.3 * expansion, 0.2 * expansion]
    assert [v.max() for v in dh.get_v_h_by_categories()] == pytest.approx(expected, rel=1e-9)
    capex, opex = _dh_grid_costs(model, 30)
    assert capex == pytest.approx(sum(inv[i] * expected[i] for i in range(1, 4)) * af, rel=1e-9)
    assert opex == pytest.approx(sum(mnt[i] * expected[i] for i in range(4)), rel=1e-9)


@requires_data
@pytest.mark.parametrize('total_renovation', [True, False])
def test_district_heating_categories_use_future_heat_profile(run_dem, total_renovation):
    # In the demand-side scenario, the DH grid category capacities are the future annual heat
    # demands (space heating d_h_s_yr_future_renov_adjusted, the column compute_d_h_yr uses, + hot
    # water) times the peak/annual ratio of the final (future) heat demand profile.
    # With total renovation the categories were updated before the heat demand was recomputed, so
    # the ratio came from the present-day profile (historic weather, before renovation); without
    # total renovation they were not updated at all (present-day demands and ratio).
    # 365 days: the final get_d_h() is the full-year profile.
    model = run_dem(deep_update(CONST_TARIFF, {
        'scenarios': {'demand_side': True},
        'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                        'total_renovation': total_renovation}}), days=365)
    ed, df = model.energy_demand, model.df_com_yr
    dh = model.tech_instances['district_heating']
    if not total_renovation:  # the column is the future demand without renovation
        assert (df['d_h_s_yr_future_renov_adjusted'].fillna(0) == df['d_h_s_yr_future'].fillna(0)).all()
    ratio = ed.get_d_h().max() / ed.get_d_h_yr()
    demand = df['d_h_s_yr_future_renov_adjusted'].fillna(0) + df['DHW_demand_estimation_kWh'].fillna(0)
    is_dh = df['Heating_System'] == 'v_h_dh'
    assert is_dh.sum() > 0  # Allschwil has district heating
    energies = [demand[is_dh].sum()] + [demand[~is_dh & (df['dh_distance_cat'] == i)].sum()
                                        for i in range(1, dh.num_dh_categories + 1)]
    assert energies[0] > 0
    assert dh._kW_th_max_grid_categories == pytest.approx([e * ratio for e in energies], rel=1e-9)
    # The present-day ratio differs (Allschwil 2050: 0.000425 vs. 0.000470 1/h with and 0.000445
    # 1/h without total renovation)
    today = run_dem(CONST_TARIFF, days=365).energy_demand
    assert today.get_d_h().max() / today.get_d_h_yr() != pytest.approx(ratio, rel=1e-2)


@requires_data
def test_invalid_grid_category_fill_raises(run_dem):
    with pytest.raises(ValueError, match='simulation_grid_category_fill'):
        run_dem({'district_heating': {'simulation_grid_category_fill': 'nearest'}}, days=1)


class _HeatDemand:
    # Stand-in for the energy demand instance (annual total and hourly profile).
    def __init__(self, d_h_yr):
        self.d_h_yr = d_h_yr

    def get_d_h_yr(self):
        return self.d_h_yr

    def get_d_h(self):
        return np.array([1.0, 2.0, 1.0]) * self.d_h_yr / 4  # peak/annual = 0.5


def test_current_district_heating_share():
    # demand_share_type 'fixed_current'/'min_current': share = heat demand of the buildings connected
    # to DH today (category 0) / heat demand. A, B on DH renovate 100 -> 50, C, D keep 100; hot water 10.
    import copy
    from district_energy_model.input_files import inputs as inp
    from district_energy_model.techs.dem_tech_district_heating import DistrictHeating
    df = pd.DataFrame({'Heating_System': ['v_h_dh', 'v_h_dh', 'v_h_hp', 'v_h_gb'],
                       'dh_distance_cat': [1, 1, 1, 2], 'avg_dh_connection_distance': [10.0] * 4,
                       'space_heating_demand_estimation_kWh': [100.0] * 4,
                       'renovated': [50.0, 50.0, 100.0, 100.0], 'DHW_demand_estimation_kWh': [10.0] * 4})
    tech_dict = copy.deepcopy(inp.scen_techs['district_heating'])
    shares = {}
    for share_type in ['fixed_current', 'min_current', 'fixed']:
        dh = DistrictHeating(tech_dict | {'demand_share_type': share_type, 'demand_share_val': 0.7},
                             2762, df, None, _HeatDemand(440.0))
        assert dh._current_demand_share_val == pytest.approx(0.5)  # today: 220 / 440
        dh.update_district_heating_categories(df, _HeatDemand(340.0), 'renovated')
        shares[share_type] = (dh.get_demand_share_type(), dh.get_demand_share_val())
        # DH peak with the share = capacity of the existing network (category 0):
        assert dh._kW_th_max_grid_categories[0] == pytest.approx(120 / 340 * 340 * 0.5)
    assert shares == {'fixed_current': ('fixed', pytest.approx(120 / 340)),
                      'min_current': ('min', pytest.approx(120 / 340)), 'fixed': ('fixed', 0.7)}
    # grid_kW_th_max below the existing network: the share can't be delivered
    dh = DistrictHeating(tech_dict | {'demand_share_type': 'fixed_current', 'grid_kW_th_max': 50.0},
                         2762, df, None, _HeatDemand(440.0))
    with pytest.raises(ValueError, match='grid_kW_th_max'):
        dh.check_current_demand_share_feasibility()


_TES_LEGACY = {'scenarios': {'pv_integration': True, 'thermal_energy_storage': True},
               'tes_decentralised': {'deployment': True},
               'thermal_energy_storage_scenario': {'capacity_kWh': 2e4, 'initial_charge': 0.2}}


@requires_data
def test_thermal_energy_storage_scenario_has_losses_and_charge_rate_limit(run_dem):
    # A15: the manual TES scenario runs as the combined storage scenario with
    # only tes_decentralised (losses, efficiency and charge rate apply).
    model = run_dem(_TES_LEGACY, days=365)
    df = model.hourly_results()
    cap = 2e4
    rate = model.scen_techs['tes_decentralised']['chg_dchg_per_cap_max'] * cap
    assert df['u_h_tesdc'].sum() > 0
    assert df['u_h_tesdc'].max() <= rate + 1e-6
    assert df['v_h_tesdc'].max() <= rate + 1e-6
    assert df['q_h_tesdc'].max() <= cap + 1e-6
    losses = df[['l_u_h_tesdc', 'l_v_h_tesdc', 'l_q_h_tesdc']].sum()
    assert (losses > 0).all()
    # The user's configuration is not changed by the redirect:
    assert model.scen_techs['scenarios']['thermal_energy_storage'] is True
    assert model.scen_techs['scenarios']['scenario_battery_plus_thermal_energy_storage'] is False
    assert model.scen_techs['bes']['deployment'] is True


def _storages(bes=(0.0, 0.0), tes=(0.0, 0.0)):
    """Sizes of scenario_battery_plus_thermal_energy_storage (capacity_kWh, initial_charge)."""
    return {'scenario_battery_plus_thermal_energy_storage': {'storages': {
        'bes': {'capacity_kWh': bes[0], 'initial_charge': bes[1]},
        'tes_decentralised': {'capacity_kWh': tes[0], 'initial_charge': tes[1]}}}}


def _storage_tac(model):
    costs = model.total_cost()['monetary_breakdown']
    return {t: costs[t]['tac'] for t in ('bes', 'tes_decentralised') if t in costs}


@requires_data
def test_legacy_storage_scenarios_equal_combined_scenario_with_one_storage(run_dem):
    combined = {'scenarios': {'pv_integration': True,
                              'scenario_battery_plus_thermal_energy_storage': True}}
    cases = [
        (_TES_LEGACY,
         {'tes_decentralised': {'deployment': True}, **_storages(tes=(2e4, 0.2))}),
        ({'scenarios': {'pv_integration': True, 'battery_energy_storage': True},
          'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 5e4},  # not used
          'battery_energy_storage_scenario': {'capacity_kWh': 5e4, 'initial_charge': 0.2}},
         _storages(bes=(5e4, 0.2))),
    ]
    for legacy_cfg, combined_cfg in cases:
        legacy = run_dem(legacy_cfg, days=365)
        direct = run_dem({**combined, **combined_cfg}, days=365)
        a, b = legacy.hourly_results(), direct.hourly_results()
        cols = [c for c in b.columns if c in a.columns]
        assert len(cols) >= len(b.columns) - 3
        # dtypes of the zero columns of a non-deployed storage differ (int/float)
        pd.testing.assert_frame_equal(a[cols], b[cols], check_dtype=False)
        assert cost_overview(legacy)['monetary'] == pytest.approx(cost_overview(direct)['monetary'], rel=1e-12)


@requires_data
def test_combined_storage_scenario_uses_its_own_sizes(run_dem):
    # A15: the scenario sizes (storages) define size and cost; capacity_kWh_max
    # of the technologies is only the optimiser's maximum.
    cfg = {'scenarios': {'pv_integration': True,
                         'scenario_battery_plus_thermal_energy_storage': True},
           **_storages(bes=(1e4, 0.0), tes=(2e4, 0.0))}
    big_max = run_dem(deep_update(cfg, {'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 5e5},
                                        'bes': {'capacity_kWh_max': 3e4}}), days=365)
    no_max = run_dem(deep_update(cfg, {'tes_decentralised': {'deployment': True}}), days=365)
    df = big_max.hourly_results()
    assert df['q_h_tesdc'].max() <= 2e4 + 1e-6 and df['q_e_bes'].max() <= 1e4 + 1e-6
    assert df['u_h_tesdc'].max() <= 0.1 * 2e4 + 1e-6
    pd.testing.assert_frame_equal(df, no_max.hourly_results())
    assert _storage_tac(big_max) == pytest.approx(_storage_tac(no_max), rel=1e-12)
    tes = big_max.tech_instances['tes_decentralised']
    assert tes.get_cap() == 5e5  # maximum unchanged
    assert big_max.total_cost()['monetary_breakdown']['tes_decentralised']['opex'] == pytest.approx(
        tes._maintenance_cost * 2e4)


@requires_data
def test_legacy_storage_scenario_keeps_technology_maximum(run_dem):
    model = run_dem(deep_update(_TES_LEGACY, {'tes_decentralised': {'capacity_kWh_max': 5e5}}), days=365)
    ref = run_dem(_TES_LEGACY, days=365)
    assert model.tech_instances['tes_decentralised'].get_cap() == 5e5
    assert model.scen_techs['tes_decentralised']['capacity_kWh_max'] == 5e5
    assert ref.tech_instances['tes_decentralised'].get_cap() == 'inf'
    assert model.hourly_results()['q_h_tesdc'].max() <= 2e4 + 1e-6
    # size and cost from thermal_energy_storage_scenario, not from the maximum:
    assert _storage_tac(model) == pytest.approx(_storage_tac(ref), rel=1e-12)
    assert _storage_tac(model)['tes_decentralised'] > 0


@requires_data
def test_unused_storage_maximum_costs_nothing_in_simulation(run_dem):
    model = run_dem({'scenarios': {'pv_integration': True},
                     'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 5e4},
                     'bes': {'capacity_kWh_max': 1e4}})
    assert _storage_tac(model) == {'bes': 0.0, 'tes_decentralised': 0.0}


@requires_data
def test_both_legacy_storage_scenarios_point_to_combined_scenario(run_dem):
    with pytest.raises(NotImplementedError,
                       match='scenarios.scenario_battery_plus_thermal_energy_storage'):
        run_dem({'scenarios': {'thermal_energy_storage': True, 'battery_energy_storage': True},
                 'tes_decentralised': {'deployment': True},
                 'thermal_energy_storage_scenario': {'capacity_kWh': 2e4}}, days=1)


def _generator_renovation(year, **demand_side):
    return {'scenarios': {'demand_side': True},
            'demand_side': {'simulation_year': {'type': 'future', 'future_year': year},
                            'heat_generator_renovation': True, **demand_side}}


@requires_data
def test_generator_renovation_charges_replacement_of_remaining_boilers(run_dem):
    # A6: the replacement capex was only charged for the peak above the base (pre-scenario) capacity
    # minus the replaced part; after renovation and in a warmer climate the boiler peaks stay below it,
    # so replacing end-of-life boilers was free. In 2050 all old boilers are at the end of their
    # lifetime: the share served by old boilers (replacement rate r) needs one-to-one replacement,
    # the rest (reassigned by total renovation) is new.
    from district_energy_model import dem_constants as C
    # Full year: the peaks are annual peaks, independent of where the time series are cut (A10-A12).
    model = run_dem(_generator_renovation(2050), days=365)
    for k, tech in [('ob', 'oil_boiler'), ('gb', 'gas_boiler')]:
        assert model.scen_techs[tech]['lifetime'] <= 2050 - C.RENOVATION_YEAR
        rate = model.scen_techs['demand_side']['heat_generator_replacement_rates'][f'v_h_{k}']
        assert model.scen_techs['demand_side']['heat_generator_existing_rates'][f'v_h_{k}'] == pytest.approx(0, abs=1e-12)
        assert 0.5 < rate <= 1.0
        t = model.tech_instances[tech]
        peak = t.get_output().max()
        assert peak > 0
        assert t.needs_replacement == pytest.approx(rate * peak, rel=1e-9), tech
        assert t.existing == pytest.approx(0, abs=1e-6), tech
        assert t.get_total_capex() == pytest.approx(
            t._capex_one_to_one_replacement * rate * peak + t._capex * (1 - rate) * peak, rel=1e-9), tech


_GENERATOR_NAMES = {'eh': 'electric_heater', 'hp': 'heat_pump', 'dh': 'district_heating', 'gb': 'gas_boiler',
                    'ob': 'oil_boiler', 'wb': 'wood_boiler', 'solar': 'solarthermal_rooftop'}


def _expected_generator_rates(model, year, total_renovation_flag):
    # Each heat generator only serves its own building. Per building: replacement flag
    # = max(age share - total_renovation_flag, 0), existing flag = 1 - total_renovation_flag - flag.
    # The old heat generators serve the demand before total renovation (d_h_s_yr_future + hot water),
    # the totally renovated part (demand after total renovation) is reassigned. With the total heat
    # demand D of the type after the demand side scenario (incl. reassignment):
    # replacement rate r = sum(d*flag) / D, existing rate e = sum(d*existing flag) / D.
    from district_energy_model import dem_constants as C
    df, st = model.df_com_yr, model.scen_techs
    ds = st['demand_side']
    lifetimes = {f'v_h_{k}': st[t]['lifetime'] for k, t in _GENERATOR_NAMES.items()} | {'v_h_other': 1.0}
    lifetime = df['Heating_System'].map(lifetimes)
    end_of_life_year = df['GBAUJ'] + lifetime
    recently_built = end_of_life_year >= C.RENOVATION_YEAR
    age_share = ((year - C.RENOVATION_YEAR) / lifetime).clip(upper=1.0)
    age_share[recently_built] = (year > end_of_life_year[recently_built]).astype(float)
    age_share = age_share.fillna(1.0)
    trf = pd.Series(total_renovation_flag, index=df.index).astype(float)
    flag = (age_share - trf).clip(lower=0.0)
    existing_flag = (1.0 - trf - flag).clip(lower=0.0)
    has_demand = df['d_h_s_yr_future_renov_adjusted'].notna()
    d_sh = df['d_h_s_yr_future'].where(has_demand).fillna(0.0)
    d_sh_renov = df['d_h_s_yr_renov_future'].where(has_demand).fillna(0.0)
    d_hw = df['DHW_demand_estimation_kWh'].fillna(0.0)
    reassign_sh = ds['total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios']
    reassign_hw = ds['total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios']
    renovated_sh, renovated_hw = (d_sh_renov * trf).sum(), (d_hw * trf).sum()
    if not ds.get('total_renovation', True):
        renovated_sh = renovated_hw = 0.0
    rates, existing = {}, {}
    for k in list(_GENERATOR_NAMES) + ['other']:
        sh, hw = df['Heating_System'] == f'v_h_{k}', df['Hot_Water_System'] == f'v_hw_{k}'
        total = ((d_sh * (1 - trf))[sh].sum() + (d_hw * (1 - trf))[hw].sum()
                 + reassign_sh[f'v_h_{k}'] * renovated_sh + reassign_hw[f'v_hw_{k}'] * renovated_hw)
        up = (d_sh * flag)[sh].sum() + (d_hw * flag)[hw].sum()
        ex = (d_sh * existing_flag)[sh].sum() + (d_hw * existing_flag)[hw].sum()
        rates[f'v_h_{k}'] = min(up / total, 1.0) if total > 0 else 0.0
        existing[f'v_h_{k}'] = min(ex / total, 1.0 - rates[f'v_h_{k}']) if total > 0 else 0.0
    return rates, existing


def _constant_total_renovation_flag(model, year):
    # Constant total renovation rate: rate per year from max(GBAUJ + 35, data year) on, at most 1.
    from district_energy_model import dem_constants as C
    df = model.df_com_yr
    start = (df['GBAUJ'] + 35).clip(lower=C.RENOVATION_YEAR).fillna(C.RENOVATION_YEAR)
    rate = model.scen_techs['demand_side']['constant_total_renovation_rate']
    return (rate * (year - start).clip(lower=0)).clip(upper=1.0)


@requires_data
def test_generator_renovation_replaces_replacement_rate_of_remaining_stock(run_dem):
    # A6: replacement = replacement rate x peak output after the demand side scenario, existing
    # without capex = existing rate x that peak; without total renovation r + e = 1.
    year = 2040
    # Full year: the peaks are annual peaks, independent of where the time series are cut (A10-A12).
    model = run_dem(_generator_renovation(year, total_renovation=False), days=365)
    rates, existing = _expected_generator_rates(model, year, 0.0)
    ds = model.scen_techs['demand_side']
    assert ds['heat_generator_replacement_rates'] == pytest.approx(rates, rel=1e-9, abs=1e-12)
    assert ds['heat_generator_existing_rates'] == pytest.approx(existing, rel=1e-9, abs=1e-12)
    for k, tech in [('ob', 'oil_boiler'), ('gb', 'gas_boiler'), ('hp', 'heat_pump')]:
        rate = rates[f'v_h_{k}']
        assert 0.1 < rate < 0.99
        assert rate + existing[f'v_h_{k}'] == pytest.approx(1.0, rel=1e-9)
        t = model.tech_instances[tech]
        peak = t.get_output().max()
        assert t.get_replacement_rate() == pytest.approx(rate, rel=1e-9)
        assert t.get_replacement_reference_peak() == pytest.approx(peak, rel=1e-12)
        assert t.needs_replacement == pytest.approx(rate * peak, rel=1e-9), tech
        assert t.existing == pytest.approx((1 - rate) * peak, rel=1e-9), tech
        if tech != 'heat_pump':
            assert t.get_total_capex() == pytest.approx(t._capex_one_to_one_replacement * rate * peak, rel=1e-9), tech


@requires_data
def test_generator_renovation_rate_with_constant_total_renovation_rate(run_dem):
    # A6: with a constant total renovation rate the total renovation share w_r of a building is
    # fractional; it replaces the old heat generator first (flag = max(a - w_r, 0)). The shares refer
    # to the heat demand of the type after the demand side scenario, incl. heat generators reassigned
    # by total renovation, which are new capacity.
    year = 2040
    model = run_dem(_generator_renovation(year, total_renovation=True, use_constant_total_renovation_rate=True),
                    days=365)
    trf = _constant_total_renovation_flag(model, year)
    assert 0 < trf.max() < 1  # fractional total renovation
    rates, existing = _expected_generator_rates(model, year, trf)
    ds = model.scen_techs['demand_side']
    assert ds['heat_generator_replacement_rates'] == pytest.approx(rates, rel=1e-9, abs=1e-12)
    assert ds['heat_generator_existing_rates'] == pytest.approx(existing, rel=1e-9, abs=1e-12)
    no_subtraction, _ = _expected_generator_rates(model, year, 0.0)
    for k, tech in [('ob', 'oil_boiler'), ('gb', 'gas_boiler'), ('hp', 'heat_pump')]:
        rate, ex = rates[f'v_h_{k}'], existing[f'v_h_{k}']
        assert 0.0 < rate < no_subtraction[f'v_h_{k}'], tech
        assert 0.0 < rate + ex < 1.0, tech  # reassigned heat generators are new
        t = model.tech_instances[tech]
        peak = t.get_output().max()
        assert t.get_replacement_rate() == pytest.approx(rate, rel=1e-9)
        assert t.get_existing_rate() == pytest.approx(ex, rel=1e-9)
        assert t.needs_replacement == pytest.approx(rate * peak, rel=1e-9), tech
        assert t.existing == pytest.approx(ex * peak, rel=1e-9), tech


@requires_data
@pytest.mark.parametrize('act_on, fossil_heater_retrofit', [(True, False), (True, True), (False, True)])
def test_fossil_heater_retrofit_removes_end_of_life_heaters_first(run_dem, act_on, fossil_heater_retrofit):
    # A6: the fossil_heater_retrofit floor (act_on_fossil_heater_retrofit) uses the replacement rate r.
    # The retrofit (factor f) removes the heaters at the end of their lifetime first, then the old
    # heaters still running: relative to the peak after the demand side scenario,
    # r' = max(r - f, 0), e' = max(e - max(f - r, 0), 0); the rest of the remaining peak is new.
    year = 2040
    cfg = _generator_renovation(year, total_renovation=True, use_constant_total_renovation_rate=True,
                                act_on_fossil_heater_retrofit=act_on)
    factors = {'oil_boiler_replacement_factor': 0.0, 'gas_boiler_replacement_factor': 0.0,
               'electric_boiler_replacement_factor': 0.0}
    if fossil_heater_retrofit:
        factors['gas_boiler_replacement_factor'] = 0.9
        cfg['scenarios']['fossil_heater_retrofit'] = True
        cfg['fossil_heater_retrofit'] = factors
    # Full year: the output peak and the reference peak refer to the same horizon (late time cut, A10).
    model = run_dem(cfg, days=365)
    trf = _constant_total_renovation_flag(model, year)
    rates, existing = _expected_generator_rates(model, year, trf)
    assert model.scen_techs['demand_side']['heat_generator_replacement_rates'] == pytest.approx(rates, rel=1e-9, abs=1e-12)
    fhr = model.scen_techs['fossil_heater_retrofit']
    for k, key, tech in [('ob', 'oil_boiler_replacement_factor', 'oil_boiler'),
                         ('gb', 'gas_boiler_replacement_factor', 'gas_boiler'),
                         ('eh', 'electric_boiler_replacement_factor', 'electric_heater')]:
        rate, ex = rates[f'v_h_{k}'], existing[f'v_h_{k}']
        assert 0.1 < rate < 0.9
        # Floor: factors below r are raised to r, factors above r are kept.
        f = max(factors[key], rate) if act_on else factors[key]
        assert fhr[key] == pytest.approx(f, rel=1e-9), key
        t = model.tech_instances[tech]
        ref = t.get_replacement_reference_peak()
        assert t.get_output().max() == pytest.approx((1 - f) * ref, rel=1e-9), tech
        assert t.get_replacement_rate() == pytest.approx(max(rate - f, 0.0), abs=1e-12), tech
        assert t.get_existing_rate() == pytest.approx(max(ex - max(f - rate, 0.0), 0.0), abs=1e-12), tech
        assert t.needs_replacement == pytest.approx(max(rate - f, 0.0) * ref, rel=1e-9, abs=1e-9), tech
        assert t.existing == pytest.approx(max(ex - max(f - rate, 0.0), 0.0) * ref, rel=1e-9, abs=1e-9), tech


@requires_data
@pytest.mark.parametrize('demand_side', [
    {'simulation_year': {'type': 'current'}},
    {'simulation_year': {'type': 'future', 'future_year': 2050}, 'total_renovation': False},
    {'simulation_year': {'type': 'future', 'future_year': 2050}},
])
def test_short_demand_side_simulation_equals_first_days_of_full_year(run_dem, demand_side):
    # A10: the time series were cut to number_of_days before the demand-side scenario, so the
    # heat pump category totals (existing / one-to-one / new) were sums over the simulated days
    # while getRelativeSharesOfHPCategories compares them with annual values: in short runs
    # almost all heat pump heat counted as 'new' (7 days: +22 % heat pump electricity).
    cfg = {'scenarios': {'demand_side': True}, 'demand_side': demand_side}
    short = run_dem(cfg, days=7).hourly_results().select_dtypes('number')
    full = run_dem(cfg, days=365).hourly_results().select_dtypes('number').iloc[:len(short)]
    assert len(short) == 7 * 24
    assert short['u_e_hp'].sum() > 0
    assert short['u_e_hp'].sum() == pytest.approx(full['u_e_hp'].sum(), rel=1e-9)
    cols = [c for c in short.columns if c in full.columns]
    assert set(cols) == set(short.columns)
    # A42: local wood is a budget over the simulated period (pro rata in short runs), so the
    # split of the wood demand into local and imported wood depends on number_of_days.
    cols = [c for c in cols if c not in ('s_wd', 's_wd_rem', 'm_wd', 'm_co2_wd', 'v_co2_wd_local')]
    np.testing.assert_allclose(short[cols].to_numpy(float), full[cols].to_numpy(float), rtol=1e-9, atol=1e-6)


@requires_data
def test_district_heating_categories_independent_of_number_of_days(run_dem):
    # A12: with total renovation, the district heating grid categories were sized with the peak
    # heat demand of the simulated days (7 days in 2050: 2,616/4,630/11,927/3,427 kW instead of
    # 4,774/8,452/21,770/6,256 kW), i.e. the grid capex per kW depended on number_of_days.
    cfg = {'scenarios': {'demand_side': True},
           'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050},
                           'total_renovation': True}}
    cats = {}
    for days in [7, 365]:
        dh = run_dem(cfg, days=days).tech_instances['district_heating']
        cats[days] = (list(dh._kW_th_max_grid_categories), list(dh._investment_cost_grid_categories))
    assert sum(cats[365][0]) > 0
    np.testing.assert_allclose(cats[7][0], cats[365][0], rtol=1e-9)
    np.testing.assert_allclose(cats[7][1], cats[365][1], rtol=1e-9)


@requires_data
def test_existing_capacities_are_annual_peaks_in_short_simulations(run_dem, monkeypatch):
    # A11: existing capacities (dem_costs.get_old_capacities) were the peaks of the simulated
    # days (7 days: heat pumps 1,890 kW instead of 3,450 kW), so short runs paid for existing
    # capacity again.
    from district_energy_model import dem_costs
    techs = ['heat_pump', 'oil_boiler', 'gas_boiler', 'wood_boiler', 'electric_heater', 'district_heating']
    existing = []
    orig_old = dem_costs.get_old_capacities

    def old_capacities(tech_instances, debug=False):
        out = orig_old(tech_instances, debug)
        existing.append({t: tech_instances[t].existing for t in techs})
        return out

    monkeypatch.setattr(dem_costs, 'get_old_capacities', old_capacities)
    full = run_dem({}, days=365).hourly_results()
    run_dem({}, days=7)
    assert existing[0]['heat_pump'] == pytest.approx(full['v_h_hp'].max(), rel=1e-9)
    for t in techs:
        assert existing[1][t] == pytest.approx(existing[0][t], rel=1e-9), t


@pytest.mark.parametrize('attrs, expected', [
    ({'_v_h_max': 100.0, '_cap': 5.0}, 100.0),
    ({'kW_el_max': 300.0}, 300.0),
    ({'_cap': 5000.0, '_p_max': 7.0}, 5000.0),
    ({'_p_max': 800.0}, 800.0),
    ({}, 'inf'),
])
def test_get_v_max_checks_all_attributes_in_order(attrs, expected):
    # A27: get_v_max() returned 'inf' after testing only '_v_h_max'
    from district_energy_model.techs.dem_tech_core import TechCore

    class Tech(TechCore):
        def __init__(self):
            pass

    tech = Tech()
    for k, v in attrs.items():
        setattr(tech, k, v)
    assert tech.get_v_max() == expected


@requires_data
def test_storage_capacity_limit_is_the_max_capacity_of_the_replacement_split(run_dem):
    # A27: the replacement split of a storage with a finite capacity_kWh_max gave cap_new 'inf'
    model = run_dem({'tes': {'deployment': True, 'capacity_kWh_max': 5000.0},
                     'bes': {'capacity_kWh_max': 3000.0}}, days=2)
    for tech, cap in [('tes', 5000.0), ('bes', 3000.0)]:
        t = model.tech_instances[tech]
        assert t.existing == 0
        assert t.cap_new == pytest.approx(cap - t.existing), tech


@requires_data
@pytest.mark.parametrize('demand_side', [
    {'simulation_year': {'type': 'future', 'future_year': 2050}},
    {'simulation_year': {'type': 'future', 'future_year': 2050}, 'total_renovation': False},
])
def test_heat_pump_cops_use_the_recomputed_heat_demand(run_dem, demand_side):
    # A29: calculateCOPs ran before the heat demand of the demand-side scenario was recomputed,
    # so space heating and hot water were weighted with the base profile (historic weather, no
    # renovation) combined with the future temperatures (Allschwil 2050: COP of new heat pumps
    # 4.17 instead of 3.88, heat pump electricity -1.1 %).
    from district_energy_model import dem_hp_cop_calculation
    model = run_dem({'scenarios': {'demand_side': True}, 'demand_side': demand_side}, days=365)
    st = model.scen_techs
    hp = model.tech_instances['heat_pump']
    ref = dem_hp_cop_calculation.calculateCOPs(
        paths=model.paths, df_com_yr=model.df_com_yr,
        quality_factor_ashp_new=st['heat_pump']['quality_factor_ashp_new'],
        quality_factor_ashp_old=st['heat_pump']['quality_factor_ashp_old'],
        quality_factor_gshp_new=st['heat_pump']['quality_factor_gshp_new'],
        quality_factor_gshp_old=st['heat_pump']['quality_factor_gshp_old'],
        com_nr=model.com_nr_majority, dem_demand=model.energy_demand, weather_year=model.simulation_year,
        consider_renovation_effects=True,
        total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios=st['demand_side'][
            'total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios'],
        total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios=st['demand_side'][
            'total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios'],
        optimisation_enabled=False)
    assert len(model.energy_demand.get_d_h_s()) == 8760
    np.testing.assert_allclose(hp.get_cops_new(), np.nan_to_num(ref[1], nan=1.0), rtol=1e-9)
    np.testing.assert_allclose(hp.get_cops_one_to_one_replacement(), np.nan_to_num(ref[2], nan=1.0), rtol=1e-9)
    np.testing.assert_allclose(hp.get_tot_heats_for_cop_calculations(), ref[3:], rtol=1e-9)


# A54: technologies that are not operated in a simulation (central plants,
# central storages, ...) cause no capex/maintenance there; their maximum
# capacity is a limit of the optimisation only. A capacity forced with
# force_cap_max is deployed by the user and costs in full (capex and
# maintenance) in simulations too.
_NOT_OPERATED = {
    'tes': {'deployment': True, 'capacity_kWh_max': 1e5},
    'tes_decentralised': {'deployment': True, 'capacity_kWh_max': 1e5},
    'bes': {'capacity_kWh_max': 1e5},
    'gtes': {'deployment': True, 'capacity_kWh_max': 1e5},
    'hes': {'deployment': True, 'capacity_kWh_max': 1e5},
    'chp_gt': {'deployment': True, 'kW_el_max': 1e5},
    'gas_turbine_cp': {'deployment': True, 'kW_el_max': 1e5},
    'steam_turbine': {'deployment': True, 'kW_el_max': 1e5},
    'wood_boiler_sg': {'deployment': True, 'kW_h_max': 1e5},
    'waste_to_energy': {'deployment': True, 'kW_el_max': 1e5},
}
_FORCED = {tech: {**cfg, 'force_cap_max': True} for tech, cfg in _NOT_OPERATED.items()
           if tech in ('tes', 'chp_gt', 'gas_turbine_cp', 'steam_turbine', 'wood_boiler_sg', 'waste_to_energy')}


@requires_data
def test_not_operated_technologies_cost_nothing_in_simulation(run_dem):
    base = run_dem({})
    model = run_dem(_NOT_OPERATED)
    costs = model.total_cost()['monetary_breakdown']
    for tech in _NOT_OPERATED:
        assert costs[tech]['annualized_capex'] == 0, tech
        assert costs[tech]['opex'] == 0, tech
    assert cost_overview(model)['monetary']['total'] == pytest.approx(cost_overview(base)['monetary']['total'], rel=1e-12)
    pd.testing.assert_frame_equal(model.hourly_results()[base.hourly_results().columns], base.hourly_results(),
                                  check_dtype=False)


@requires_data
def test_forced_capacities_cost_in_full_in_simulation(run_dem):
    base = run_dem({})
    model = run_dem(_FORCED)
    costs = model.total_cost()['monetary_breakdown']
    for tech in _FORCED:
        inst = model.tech_instances[tech]
        if tech == 'tes':
            cap = inst.get_cap()
        else:
            cap = inst.get_installed_cap()
            assert inst.get_output().max() < 1e5, tech  # not operated at the forced capacity
        assert cap == pytest.approx(1e5, rel=1e-9), tech
        assert inst.get_total_capex() == pytest.approx(inst._capex*(1e5 - inst.existing), rel=1e-9), tech
        assert inst.get_total_maintenance() == pytest.approx(inst._maintenance_cost*1e5, rel=1e-9), tech
        assert costs[tech]['annualized_capex'] > 0, tech
        assert costs[tech]['opex'] > 0 or inst._maintenance_cost == 0, tech  # tes: maintenance_cost 0
    assert cost_overview(model)['monetary']['total'] > cost_overview(base)['monetary']['total']
    pd.testing.assert_frame_equal(model.hourly_results()[base.hourly_results().columns], base.hourly_results(),
                                  check_dtype=False)


def _total_renovation_only(year, **demand_side):
    return {'scenarios': {'demand_side': True},
            'demand_side': {'simulation_year': {'type': 'future', 'future_year': year},
                            'heat_generator_renovation': False, 'total_renovation': True,
                            'use_constant_total_renovation_rate': True, **demand_side}}


@requires_data
def test_total_renovation_without_generator_renovation_existing_is_remaining_stock(run_dem):
    # A13: with total renovation but without heat generator renovation, no heat generator reaches its
    # end of life (no one-to-one replacement). The capex-free existing capacity is the share of the
    # old heat generators left after total renovation, applied to the peak after the demand side
    # scenario; heat generators reassigned by total renovation are new capacity at full capex.
    year = 2040
    model = run_dem(_total_renovation_only(year), days=365)
    trf = _constant_total_renovation_flag(model, year)
    assert 0 < trf.max() < 1
    # Without end of life, old stock = replacement + existing share of the A6 split (1 - trf per building):
    rates, existing = _expected_generator_rates(model, year, trf)
    ds = model.scen_techs['demand_side']
    assert all(v == 0.0 for v in ds['heat_generator_replacement_rates'].values())
    expected = {k: rates[k] + existing[k] for k in rates}
    assert ds['heat_generator_existing_rates'] == pytest.approx(expected, rel=1e-9, abs=1e-12)
    costs = model.total_cost()['monetary_breakdown']
    for k, tech in [('ob', 'oil_boiler'), ('gb', 'gas_boiler'), ('wb', 'wood_boiler'), ('hp', 'heat_pump')]:
        t = model.tech_instances[tech]
        peak = t.get_output().max()
        ex = expected[f'v_h_{k}']
        assert 0.0 < ex < 1.0, tech  # reassigned heat generators are new
        assert t.get_replacement_reference_peak() == pytest.approx(peak, rel=1e-9)
        assert t.needs_replacement == 0.0, tech
        assert t.existing == pytest.approx(ex * peak, rel=1e-9), tech
        assert costs[tech]['annualized_capex'] > 0, tech  # new heat generators in renovated buildings


@requires_data
def test_total_renovation_without_generator_renovation_fossil_heater_retrofit(run_dem):
    # A13: the fossil heater retrofit (factor f) removes old heaters: existing rate e' = max(e - f, 0).
    f = 0.3
    model = run_dem(_total_renovation_only(2040) | {
        'scenarios': {'demand_side': True, 'fossil_heater_retrofit': True},
        'fossil_heater_retrofit': {'oil_boiler_replacement_factor': f, 'gas_boiler_replacement_factor': f,
                                   'electric_boiler_replacement_factor': f}})
    ds = model.scen_techs['demand_side']
    for k, tech in [('ob', 'oil_boiler'), ('gb', 'gas_boiler')]:
        t = model.tech_instances[tech]
        e = ds['heat_generator_existing_rates'][f'v_h_{k}']
        assert t.get_replacement_rate() == 0.0
        assert t.get_existing_rate() == pytest.approx(max(e - f, 0.0), rel=1e-12), tech
        assert t.existing == pytest.approx(max(e - f, 0.0) * t.get_replacement_reference_peak(), rel=1e-9), tech


@requires_data
def test_without_total_renovation_existing_is_base_peak(run_dem):
    # Without total renovation and without heat generator renovation nothing changes (A13 scope).
    cfg = _total_renovation_only(2040, total_renovation=False)
    model = run_dem(cfg)
    assert 'heat_generator_existing_rates' not in model.scen_techs['demand_side']
    assert model.tech_instances['oil_boiler'].get_existing_rate() is None


@requires_data
def test_central_heat_pump_spf_adjustment_uses_the_recomputed_heat_demand(run_dem, tmp_path):
    # A36: the central heat pump COP with cop_mode 'from_file_adjusted_to_spf' was scaled to
    # the target SPF with the base heat demand profile, before the demand-side scenario
    # recomputed it. The SPF weighted with the final profile must equal the target.
    from district_energy_model import dem_helper
    hours = np.arange(8760)
    cop_file = tmp_path / 'cop_hpcp.feather'
    pd.DataFrame({'cop': 3.0 + 1.5 * np.cos(2 * np.pi * (hours / 8760 - 0.55))}).to_feather(cop_file)
    hpcp = {'deployment': True, 'cop_mode': 'from_file_adjusted_to_spf',
            'cop_timeseries_file_path': str(cop_file), 'spf_to_target': 3.5}
    model = run_dem({'heat_pump_cp': hpcp, 'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}}},
                    days=365)
    profile = np.asarray(model.energy_demand._d_h_profile, dtype=float)
    (inst,) = dem_helper.get_heat_pump_cp_instances(model.tech_instances)
    cop = np.asarray(inst.get_cop(), dtype=float)
    assert len(cop) == len(profile) == 8760
    assert profile.sum() / (profile / cop).sum() == pytest.approx(3.5, rel=1e-9)


@requires_data
@pytest.mark.parametrize('cop_mode', ['from_file', 'constant'])
def test_central_heat_pump_cop_without_spf_adjustment_not_recomputed(run_dem, tmp_path, cop_mode):
    # A36: only 'from_file_adjusted_to_spf' depends on the heat demand profile.
    from district_energy_model import dem_helper
    cop_values = 2.5 + np.arange(8760) % 24 / 24
    cop_file = tmp_path / 'cop_hpcp.feather'
    pd.DataFrame({'cop': cop_values}).to_feather(cop_file)
    hpcp = {'deployment': True, 'cop_mode': cop_mode, 'cop_timeseries_file_path': str(cop_file),
            'cop_constant_value': 3.2}
    model = run_dem({'heat_pump_cp': hpcp, 'scenarios': {'demand_side': True},
                     'demand_side': {'simulation_year': {'type': 'future', 'future_year': 2050}}},
                    days=365)
    (inst,) = dem_helper.get_heat_pump_cp_instances(model.tech_instances)
    expected = cop_values if cop_mode == 'from_file' else np.full(8760, 3.2)
    np.testing.assert_allclose(inst.get_cop(), expected, rtol=1e-12)


def _wood_supply(model):
    s = model.supply
    return (np.asarray(s.get_s_wd_pot(), dtype=float), np.asarray(s.get_s_wd(), dtype=float),
            np.asarray(s.get_s_wd_rem(), dtype=float), np.asarray(s.get_m_wd(), dtype=float))


@requires_data
def test_local_wood_is_an_annual_budget_in_simulations(run_dem):
    # A42: local wood is storable; over the full year the demand (2.39 GWh) is below
    # the local potential (2.93 GWh), so no wood is imported (before: 0.73 GWh
    # imported in winter while 1.27 GWh local wood stayed unused).
    model = run_dem(days=365)
    pot, s_wd, rem, m_wd = _wood_supply(model)
    u_wd = np.asarray(model.tech_instances['wood_boiler'].get_u_wd(), dtype=float)
    assert u_wd.sum() < pot.sum()
    assert m_wd.sum() == pytest.approx(0.0, abs=1e-6)
    assert s_wd == pytest.approx(u_wd, rel=1e-12)
    assert (s_wd > pot + 1e-9).any()  # local wood shifted to winter hours
    assert (rem >= 0).all()
    assert rem.sum() == pytest.approx(pot.sum() - s_wd.sum(), rel=1e-9)


@requires_data
def test_local_wood_budget_exceeded_constant_local_share(run_dem):
    # A42: in a winter week the demand exceeds the (pro-rata) budget; the budget is
    # used completely, with the same local share in every hour.
    model = run_dem(days=7)
    pot, s_wd, rem, m_wd = _wood_supply(model)
    u_wd = np.asarray(model.tech_instances['wood_boiler'].get_u_wd(), dtype=float)
    assert u_wd.sum() > pot.sum()
    assert s_wd.sum() == pytest.approx(pot.sum(), rel=1e-9)
    assert s_wd + m_wd == pytest.approx(u_wd, rel=1e-9)
    share = pot.sum() / u_wd.sum()
    assert s_wd == pytest.approx(u_wd * share, rel=1e-9)
    assert rem == pytest.approx(np.zeros_like(rem), abs=1e-6)


# Rooftop PV roof data with 10 roof groups (column prefix per_group_combined_grouping):
# group 0 = existing installations, groups 1-9 = 3 irradiation classes x 3 roof sizes.
# Not every municipality has every group (Allschwil 2762 has no group 3).
ROOF_DIR = ROOT / 'data/tech_solar_pv/roof_data_per_com'
CONST_TARIFF = {'grid_supply': {'tariff_mode': 'const'}}


def _roof_paths():
    import types
    return types.SimpleNamespace(
        pv_roof_dir=str(ROOF_DIR),
        pv_epps_unassigned_path=str(ROOT / 'data/tech_solar_pv/solar_epps_not_assigned_to_roofs_powers.feather'))


def _roof_groups_in_data(com_nr):
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    cols = pd.read_feather(ROOF_DIR / f'{com_nr}_pv_profiles_dach.feather').columns
    return [g for g in range(sp.NUM_GROUPS) if f'{sp.GROUPING_PREFIX}_group_{g}_sumprofile' in cols]


@requires_data
def test_rooftop_pv_has_ten_roof_groups(run_dem):
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    assert sp.NUM_GROUPS == 10
    present = _roof_groups_in_data(2762)
    assert present == [0, 1, 2, 4, 5, 6, 7, 8, 9]  # group 3 missing in Allschwil
    model = run_dem(CONST_TARIFF)
    pv = model.tech_instances['solar_pvrooftop']
    assert len(pv._installations) == 10
    assert len(model.tech_instances['solarthermal_rooftop']._installations) == 10
    for g, inst in enumerate(pv._installations):
        assert (inst.get_resource().max() > 0) == (g in present), g
    df = model.hourly_results()
    assert np.isfinite(df.select_dtypes('number').to_numpy()).all()
    assert df['v_e_pvrooftop_pot'].sum() > df['v_e_pvrooftop'].sum() > 0


@requires_data
@pytest.mark.parametrize('com_nr', [2762, 1211, 2549])  # missing groups: 3 / 3, 6, 9 / 0, 3
def test_missing_roof_group_has_no_potential(com_nr):
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    present = _roof_groups_in_data(com_nr)
    assert len(present) < sp.NUM_GROUPS
    res = sp.obtain_com_roof_profile(com_nr, 0.2, _roof_paths())
    for g in range(sp.NUM_GROUPS):
        profile, capex_factor = res[g]
        assert np.isfinite(profile).all() and np.isfinite(capex_factor)
        if g not in present:
            assert np.max(profile) == 0 and capex_factor == 100.0


@requires_data
def test_custom_district_with_missing_roof_group():
    # A municipality without group 3 (2762) in a custom district used to raise
    # KeyError: 'per_group_..._group_3_sumprofile'.
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    paths, eta = _roof_paths(), 0.23 * 0.95
    b2762 = pd.read_feather(ROOF_DIR / '2762_building_pv_dach.feather')
    b351 = pd.read_feather(ROOF_DIR / '351_building_pv_dach.feather')
    egids = list(b2762.index[:200]) + list(b351.index[:200])
    res = sp.obtain_custom_district_roof_profile([2762, 351], egids, eta, paths)
    assert sorted(res) == list(range(sp.NUM_GROUPS))
    for g in range(sp.NUM_GROUPS):
        assert np.isfinite(np.asarray(res[g][0])).all() and np.isfinite(res[g][1])
    # group 3 comes from 351 only:
    only351 = sp.obtain_custom_district_roof_profile([351], egids, eta, paths)
    assert np.asarray(res[3][0]) == pytest.approx(np.asarray(only351[3][0]))

    # Custom district of all buildings of 2762 reproduces the municipality's
    # profiles of groups 1-9 (group 0 differs: the municipality adds the PV
    # installations not assigned to roofs); also via the manual-district files.
    com = sp.obtain_com_roof_profile(2762, eta, paths)
    cd = sp.obtain_custom_district_roof_profile([2762], list(b2762.index), eta, paths)
    manual = sp.obtain_custom_district_roof_profile(
        ['MANUAL'], list(b2762.index), eta, paths,
        manual_district_df_solar_rooftop_profiles_path=str(ROOF_DIR / '2762_pv_profiles_dach.feather'),
        manual_district_df_solar_rooftop_building_data_path=str(ROOF_DIR / '2762_building_pv_dach.feather'))
    for g in range(1, sp.NUM_GROUPS):
        assert np.sum(cd[g][0]) == pytest.approx(np.sum(com[g][0]), rel=5e-3, abs=1e-6), g
        assert np.asarray(manual[g][0]) == pytest.approx(np.asarray(cd[g][0])), g
    assert np.max(cd[3][0]) == 0 and cd[3][1] == 100.0


@requires_data
def test_custom_district_with_missing_roof_group_runs(run_dem):
    model = run_dem(CONST_TARIFF | {'meta_data': {'custom_district': {
        'implemented': True, 'EGID_List': _egids(2762) + _egids(351)[:300],
        'custom_district_name': 'roof_groups'}}}, days=1)
    assert len(model.tech_instances['solar_pvrooftop']._installations) == 10
    df = model.hourly_results()
    assert np.isfinite(df.select_dtypes('number').to_numpy()).all()
    assert df['v_e_pvrooftop_pot'].sum() > 0


@requires_data
def test_solarthermal_share_without_roof_potential(run_dem):
    # Group 3 (missing in 2762) has no potential: share_occupied was 0/0 = NaN.
    import warnings
    with warnings.catch_warnings():
        warnings.filterwarnings('error', category=RuntimeWarning, module=r'.*dem_tech_solar')
        model = run_dem(CONST_TARIFF)
    shares = [i._share_occupied for i in model.tech_instances['solarthermal_rooftop']._installations]
    assert np.isfinite(shares).all()
    assert shares[3] == 0.0
    assert model.annual_results()['v_h_solarthermalrooftop_yr'] > 0


@requires_data
def test_rooftop_capex_and_maintenance_per_roof_group(run_dem):
    from district_energy_model.input_files import inputs as inp
    capex = inp.scen_techs['solar_pvrooftop']['base_capex']
    maint = inp.scen_techs['solar_pvrooftop']['base_maintenance_cost']
    assert len(capex) == 9 and len(maint) == 10  # groups 1-9 / 0-9
    pv = run_dem(CONST_TARIFF).tech_instances['solar_pvrooftop']  # 2762: group 3 missing
    assert pv._installations[0]._capex == 0  # existing installations
    for g in range(1, 10):
        assert pv._installations[g]._capex == pytest.approx(capex[g - 1] * pv._capex_scaling[g]), g
    for g in range(10):
        assert pv._installations[g]._maintenance_cost == pytest.approx(maint[g] * pv._capex_scaling[g]), g


@requires_data
@pytest.mark.parametrize('param, value', [('base_capex', [2000.0] * 10),
                                          ('base_maintenance_cost', [37.0] * 9)])
def test_rooftop_cost_list_of_wrong_length_raises(run_dem, param, value):
    with pytest.raises(ValueError, match=param):
        run_dem(CONST_TARIFF | {'solar_pvrooftop': {param: value}}, days=1)


@requires_data
def test_pv_integration_factors_for_all_roof_groups(run_dem):
    from district_energy_model.input_files import inputs as inp
    assert len(inp.scen_techs['pv_integration']['potential_integration_factor']['solar_pvrooftop']) == 10
    base = run_dem(CONST_TARIFF).annual_results()
    integ = run_dem(CONST_TARIFF | {'scenarios': {'pv_integration': True}}).annual_results()
    assert integ['v_e_pvrooftop_yr'] >= base['v_e_pvrooftop_yr']


@requires_data
def test_existing_solarthermal_in_high_irradiation_small_roof_group(run_dem):
    # Existing rooftop solar thermal goes to roof group 7 (high irradiation,
    # small roof faces) instead of group 1 (low irradiation, small).
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    assert sp.EXISTING_SOLARTHERMAL_GROUP == 7
    st = run_dem(CONST_TARIFF).tech_instances['solarthermal_rooftop']
    assert st.get_existing_installation() == 7
    shares = [i._share_occupied for i in st._installations]
    assert 0 < shares[7] <= 1
    assert all(s == 0 for g, s in enumerate(shares) if g != 7)
    v_h = [np.sum(i.get_v_h()) for i in st._installations]
    assert v_h[7] > 0 and all(v == 0 for g, v in enumerate(v_h) if g != 7)


def _zero_roof_groups(monkeypatch, groups):
    from district_energy_model import dem_solar_preprocessing_switzerland as sp
    orig = sp.obtain_com_roof_profile

    def patched(*args, **kwargs):
        res = orig(*args, **kwargs)
        for g in groups:
            res[g] = (0 * np.asarray(res[g][0]), 100.0)
        return res
    monkeypatch.setattr(sp, 'obtain_com_roof_profile', patched)


@requires_data
def test_existing_solarthermal_fallback_without_group_potential(run_dem, monkeypatch):
    # Group 7 without potential (e.g. custom districts): existing solar thermal
    # goes to the group with the largest potential (not the existing PV group 0).
    base = run_dem(CONST_TARIFF)
    _zero_roof_groups(monkeypatch, [7])
    import warnings
    with warnings.catch_warnings():
        warnings.filterwarnings('error', category=RuntimeWarning, module=r'.*dem_tech_solar')
        model = run_dem(CONST_TARIFF)
    st = model.tech_instances['solarthermal_rooftop']
    pot = [i._max_profile_yr_tot for i in st._installations]
    assert pot[7] == 0
    expected = max(range(1, 10), key=lambda g: pot[g])
    assert st.get_existing_installation() == expected != 7
    shares = [i._share_occupied for i in st._installations]
    assert np.isfinite(shares).all() and 0 < shares[expected] <= 1
    assert all(s == 0 for g, s in enumerate(shares) if g != expected)
    assert model.annual_results()['v_h_solarthermalrooftop_yr'] == pytest.approx(
        base.annual_results()['v_h_solarthermalrooftop_yr'], rel=1e-9)
    assert np.isfinite(model.hourly_results().select_dtypes('number').to_numpy()).all()


@requires_data
def test_existing_solarthermal_without_any_roof_potential(run_dem, monkeypatch):
    # No potential in groups 1-9: kept in group 7 with share 0 (no NaN); the
    # existing production still counts in the heat balance.
    _zero_roof_groups(monkeypatch, range(1, 10))
    model = run_dem(CONST_TARIFF)
    st = model.tech_instances['solarthermal_rooftop']
    assert st.get_existing_installation() == 7
    assert [i._share_occupied for i in st._installations] == [0.0] * 10
    assert model.annual_results()['v_h_solarthermalrooftop_yr'] > 0
    assert np.isfinite(model.hourly_results().select_dtypes('number').to_numpy()).all()


@requires_data
def test_existing_solarthermal_fallback_in_custom_district_without_group_7(run_dem):
    # Custom district of the Allschwil buildings without roofs of group 7.
    b = pd.read_feather(ROOF_DIR / '2762_building_pv_dach.feather')
    egids = [int(e) for e in b.index[b['per_group_combined_grouping_group_7_energysum'] == 0]]
    model = run_dem(CONST_TARIFF | {'meta_data': {'custom_district': {
        'implemented': True, 'EGID_List': egids, 'custom_district_name': 'no_group_7'}}}, days=1)
    st = model.tech_instances['solarthermal_rooftop']
    pot = [i._max_profile_yr_tot for i in st._installations]
    assert pot[7] == 0
    g = st.get_existing_installation()
    assert g == max(range(1, 10), key=lambda k: pot[k])
    shares = [i._share_occupied for i in st._installations]
    assert 0 < shares[g] <= 1 and sum(shares) == shares[g]
    assert np.isfinite(model.hourly_results().select_dtypes('number').to_numpy()).all()
