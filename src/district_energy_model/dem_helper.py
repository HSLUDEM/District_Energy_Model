# -*- coding: utf-8 -*-
"""
Created on Mon Mar 20 11:46:14 2023

@author: UeliSchilt
"""

import copy
import pandas as pd
import numpy as np
import pyarrow.compute as pa_compute
import pyarrow.feather as pa_feather
# import sys
import os
import json
import math
import warnings
import re
import yaml
import warnings
from numbers import Number
# from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any

# from district_energy_model import dem_constants as C
from district_energy_model import dem_hp_cop_calculation

class _ConfigLoader(yaml.SafeLoader):
    """
    YAML loader for configuration files. PyYAML (YAML 1.1) reads numbers in
    scientific notation without a decimal point (e.g. 1e5) as strings; they
    are read as floats here (as in YAML 1.2).
    """

_ConfigLoader.add_implicit_resolver(
    'tag:yaml.org,2002:float',
    re.compile(r'''^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+]?[0-9]+)?
    |[-+]?(?:[0-9][0-9_]*)(?:[eE][-+]?[0-9]+)
    |\.[0-9_]+(?:[eE][-+]?[0-9]+)?
    |[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*
    |[-+]?\.(?:inf|Inf|INF)
    |\.(?:nan|NaN|NAN))$''', re.X),
    list('-+0123456789.'))

def get_heat_pump_cp_instances(tech_instances):
    """
    Return all central heat pump instances (HeatPumpCP) in tech_instances.

    Central heat pumps can have several instances, stored under the keys
    'heat_pump_cp_<instance key>' (e.g. 'heat_pump_cp_instance_1'), never
    under 'heat_pump_cp'. The low-temperature central heat pump
    ('heat_pump_cp_lt', class HeatPumpCPLT) is a separate tech and is not
    included.
    """
    from district_energy_model.techs.dem_tech_heat_pump_cp import HeatPumpCP
    return [
        inst for inst in tech_instances.values()
        if isinstance(inst, HeatPumpCP)
        ]

def _normalise_inf(value):
    """
    Return value with infinite floats replaced by 'inf', the notation for
    unlimited values used throughout the model (e.g. YAML .inf or
    float('inf') in config_dict).
    """
    if isinstance(value, dict):
        return {k: _normalise_inf(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalise_inf(v) for v in value]
    if isinstance(value, float) and math.isinf(value) and value > 0:
        return 'inf'
    return value

def _add_new_config_key(dst, tmpl, key):
    """
    Check whether a key that does not exist in scen_techs may be added.

    Allowed are any keys in a dict that is empty by default (e.g.
    meta_data.custom_district.scaling_factors).

    Parameters
    ----------
    dst : dict
        Node of scen_techs to be updated.
    tmpl : dict
        Corresponding node of the default scen_techs (before any update).
    key : str
        Key to be added.

    Returns
    -------
    bool
        True if the key may be added.
    """
    return isinstance(tmpl, dict) and len(tmpl) == 0

def _config_template_child(tmpl, key):
    """Return the default node for key (see _add_new_config_key)."""
    if not isinstance(tmpl, dict):
        return {}
    return tmpl.get(key, {})


def _is_mobility_mix_path(path):
    """A mix is a complete override or an automatic-selection sentinel.

    Replace this field as a whole: merging {} would retain a stale mix, and
    merging individual shares could silently combine two different mixes.
    Validation of explicit shares remains in dem_mobility.
    """
    return tuple(path) == ('mobility', 'baseline_shares_percent')

def expand_list_parameters(tech_dict, tech_name):
    """
    Split a tech dict whose parameters may be lists into one dict per
    instance (e.g. heat_pump_cp). Single values apply to all instances.

    Parameters
    ----------
    tech_dict : dict
        Technology parameters (subset of scen_techs).
    tech_name : str
        Name of the technology in scen_techs (for error messages).

    Raises
    ------
    ValueError
        If lists of different lengths or empty lists are given.

    Returns
    -------
    list of dict
        One tech dict per instance (with single values only).
    """
    list_lengths = {
        k: len(v) for k, v in tech_dict.items() if isinstance(v, list)
        }
    n_instances = set(list_lengths.values()) - {1}
    if 0 in n_instances or len(n_instances) > 1:
        raise ValueError(
            f"{tech_name}: all parameters given as lists must have the same "
            f"(non-zero) length. List lengths: {list_lengths}"
            )
    n_instances = n_instances.pop() if n_instances else 1

    return [
        {
            k: (v[0] if len(v) == 1 else v[i]) if isinstance(v, list) else v
            for k, v in tech_dict.items()
            }
        for i in range(n_instances)
        ]

def update_scen_techs_from_config(scen_techs: Dict[str, Any],
                                  config_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Update a nested scen_techs dict with values from config_dict.

    - Only replaces values where the full key path exists in scen_techs.
    - If a key or downstream key in config_dict does not exist in scen_techs,
      a KeyError is raised (same as for YAML configuration files).
    - If an upstream key exists, only the specified downstream keys are updated;
      other downstream keys in scen_techs are kept as-is.
    - Exception: keys in dicts that are empty by default (see
      _add_new_config_key).
    - mobility.baseline_shares_percent is replaced as a whole, including
      transitions between an explicit mix and automatic selection (None/{}).

    Parameters
    ----------
    scen_techs : dict
        Original nested configuration, modified in-place and also returned.
    config_dict : dict
        Nested configuration with override values.

    Returns
    -------
    dict
        The updated scen_techs (same object, for convenience).
    """

    templates = copy.deepcopy(scen_techs)

    def _update_recursive(scen_node: Dict[str, Any],
                          cfg_node: Dict[str, Any],
                          path: List[str],
                          tmpl_node: Dict[str, Any]) -> None:
        for key, cfg_value in cfg_node.items():
            new_path = path + [str(key)]
            path_str = " -> ".join(new_path)

            if key not in scen_node and _add_new_config_key(scen_node, tmpl_node, key):
                if key not in scen_node:
                    # Key in a dict that is empty by default:
                    scen_node[key] = _normalise_inf(copy.deepcopy(cfg_value))
                    continue

            if key not in scen_node:
                raise KeyError(
                    f"config_dict: unknown key path '{path_str}'. "
                    f"Allowed keys: {sorted(scen_node.keys())}"
                )

            if _is_mobility_mix_path(new_path):
                scen_node[key] = _normalise_inf(copy.deepcopy(cfg_value))
                continue

            if isinstance(cfg_value, dict):
                # Expect a nested dict in scen_node at the same key
                if not isinstance(scen_node[key], dict):
                    raise KeyError(
                        f"config_dict: key path '{path_str}' in scen_techs is not a dict; "
                        f"cannot apply nested overrides from config_dict"
                    )

                _update_recursive(scen_node[key], cfg_value, new_path,
                                  _config_template_child(tmpl_node, key))

            else:
                scen_node[key] = _normalise_inf(cfg_value)

    _update_recursive(scen_techs, config_dict, [], templates)
    return scen_techs


def update_scen_techs_from_yaml(input_files_dir, scen_techs):
    """
    Update entries in scen_techs based on YAML files in input_files_dir.

    Behaviour:
    1) If a file named 'technologies.yaml' (or .yml) exists, its top-level keys are
       interpreted as technology names (i.e., top keys in scen_techs). For each such
       key, only the listed subkeys are replaced/added in scen_techs[top_key].
    2) Individual files named after a top-level key in scen_techs (e.g., 'simulation.yaml')
       are then applied, again only replacing/adding the listed subkeys in
       scen_techs[top_key]. These per-technology files override values from 'technologies.yaml'.
    3) mobility.baseline_shares_percent replaces the previous mix as a whole;
       None/{} restore automatic year selection.

    Parameters
    ----------
    input_files_dir : str or Path
        Directory containing the YAML files.
    scen_techs : dict
        Dictionary to update in-place.

    Returns
    -------
    scen_techs : dict
        Updated dictionary (same object).
    """

    def deep_merge(dst, src, path):
        """Recursively merge src into dst."""
        for k, v in src.items():
            new_path = path + (k,)
            if _is_mobility_mix_path(new_path):
                dst[k] = copy.deepcopy(v)
            elif isinstance(v, dict) and isinstance(dst.get(k), dict):
                deep_merge(dst[k], v, new_path)
            else:
                dst[k] = v

    templates = copy.deepcopy(scen_techs)

    # helper to validate that all keys in src already exist in dst
    # (exceptions: see _add_new_config_key)
    def _validate_keys_exist(dst, src, tmpl, *, context, path):
        if not isinstance(src, dict):
            return
        for k, v in src.items():
            if k not in dst and _add_new_config_key(dst, tmpl, k):
                if k not in dst:
                    continue # key in a dict that is empty by default
            if k not in dst:
                raise KeyError(f"{context}: unknown key '{k}'. Allowed keys: {sorted(dst.keys())}")
            new_path = path + (k,)
            if _is_mobility_mix_path(new_path):
                continue  # Complete replacement; dem_mobility validates the mix.
            if isinstance(v, dict):
                if not isinstance(dst.get(k), dict):
                    raise KeyError(f"{context}: key '{k}' is not a dict in scen_techs, cannot have subkeys.")
                _validate_keys_exist(dst[k], v, _config_template_child(tmpl, k),
                                     context=f"{context}.{k}", path=new_path)

    input_dir = Path(input_files_dir)
    if not input_dir.exists():
        raise FileNotFoundError(f"Directory not found: {input_dir}")

    # 1) Apply 'technologies.yaml' (or .yml) first, if present.
    for techs_filename in ("technologies.yaml", "technologies.yml"):
        techs_path = input_dir / techs_filename
        if techs_path.exists():
            with open(techs_path, "r", encoding="utf-8") as f:
                technologies_content = _normalise_inf(yaml.load(f, Loader=_ConfigLoader) or {})
            if not isinstance(technologies_content, dict):
                raise ValueError(
                    f"YAML file {techs_path.name} must contain a dictionary at top level."
                )
            # Each top-level key acts like a per-technology file; merge into scen_techs[top_key].
            for top_key, subcontent in technologies_content.items():
                if not isinstance(subcontent, dict):
                    raise ValueError(
                        f"In {techs_path.name}, top-level key '{top_key}' must map to a dictionary."
                    )

               # technologies.yml may only reference existing technologies in scen_techs
                if top_key not in scen_techs:
                    raise KeyError(
                        f"{techs_path.name}: unknown technology '{top_key}'. "
                        f"Allowed technologies: {sorted(scen_techs.keys())}"
                    )
                if not isinstance(scen_techs.get(top_key), dict):
                    raise TypeError(
                        f"{techs_path.name}: scen_techs['{top_key}'] must be a dict, got {type(scen_techs.get(top_key))}."
                    )

                # no new subkeys allowed
                _validate_keys_exist(
                    scen_techs[top_key],
                    subcontent,
                    templates[top_key],
                    context=f"{techs_path.name}:{top_key}",
                    path=(top_key,),
                )
                
                deep_merge(scen_techs[top_key], subcontent, (top_key,))
            break  # Only one of .yaml/.yml is needed

    # 2) Apply individual per-technology files (override technologies.yaml where overlapping).
    for file in input_dir.glob("*.y*ml"):
        # Skip the technologies file(s) - already handled
        if file.name in ("technologies.yaml", "technologies.yml"):
            continue

        top_key = file.stem

        if top_key.startswith("EXAMPLE_"):
            continue

        with open(file, "r", encoding="utf-8") as f:
            content = _normalise_inf(yaml.load(f, Loader=_ConfigLoader) or {})

        if not isinstance(content, dict):
            raise ValueError(f"YAML file {file.name} must contain a dictionary at top level.")

        # per-technology file must correspond to existing top_key in scen_techs
        if top_key not in scen_techs:
            raise KeyError(
                f"{file.name}: unknown top-level key '{top_key}'. "
                f"Allowed top-level keys: {sorted(scen_techs.keys())}"
            )
        if not isinstance(scen_techs.get(top_key), dict):
            raise TypeError(
                f"{file.name}: scen_techs['{top_key}'] must be a dict, got {type(scen_techs.get(top_key))}."
            )

        # no new subkeys allowed
        _validate_keys_exist(
            scen_techs[top_key],
            content,
            templates[top_key],
            context=f"{file.name}:{top_key}",
            path=(top_key,),
        )

        deep_merge(scen_techs[top_key], content, (top_key,))

    return scen_techs


# def update_scen_techs_from_yaml(input_files_dir, scen_techs):
#     """
#     Update entries in scen_techs based on YAML files in input_files_dir.
    
#     Each YAML file must be named after a top-level key in scen_techs
#     (e.g., 'heat_pump.yaml'). If the file exists, only the listed subkeys
#     are replaced or added in scen_techs[top_key].
    
#     Parameters
#     ----------
#     input_files_dir : str or Path
#         Directory containing the YAML files.
#     scen_techs : dict
#         Dictionary to update in-place.
    
#     Returns
#     -------
#     scen_techs : dict
#         Updated dictionary (same object).
#     """

#     def deep_merge(dst, src):
#         """Recursively merge src into dst."""
#         for k, v in src.items():
#             if isinstance(v, dict) and isinstance(dst.get(k), dict):
#                 deep_merge(dst[k], v)
#             else:
#                 dst[k] = v

#     input_dir = Path(input_files_dir)
#     if not input_dir.exists():
#         raise FileNotFoundError(f"Directory not found: {input_dir}")

#     for file in input_dir.glob("*.y*ml"):
#         top_key = file.stem
#         with open(file, "r", encoding="utf-8") as f:
#             content = yaml.safe_load(f) or {}

#         if not isinstance(content, dict):
#             raise ValueError(f"YAML file {file.name} must contain a dictionary at top level.")

#         if top_key not in scen_techs:
#             scen_techs[top_key] = {}

#         deep_merge(scen_techs[top_key], content)

#     return scen_techs


def update_df_results(
        energy_demand,
        supply,
        building_inertia_flex,
        tech_instances,
        df_results
        ):
    
    # Remove obsolete hourly traffic columns when refreshing an existing frame.
    traffic_columns = [col for col in df_results.columns
                       if col in ('m_petrol', 'm_diesel', 'm_petrol_l', 'm_diesel_l',
                                  'd_e_mobility_reference')
                       or col.startswith(('d_mobility_', 'm_co2_petrol_', 'm_co2_diesel_'))]
    df_results.drop(columns=traffic_columns, inplace=True)
    # Setting all values to 0
    df_results.loc[:, :] = 0
    
    # Update demand data:
    df_results = energy_demand.update_df_results(df_results)
    
    # Update supply data:
    df_results = supply.update_df_results(df_results)
    
    # Update flexibility (building inertia) data:
    if building_inertia_flex is not None:
        df_results = building_inertia_flex.update_df_results(df_results)
    
    # Update tech data:
    for tech_name, tech_instance in tech_instances.items():
        df_results = tech_instance.update_df_results(df_results)

    # CO2 emissions of the fossil share of municipal solid waste:
    if 'waste_to_energy' in tech_instances:
        df_results['m_co2_msw'] = (
            np.array(tech_instances['waste_to_energy'].get_u_msw())
            * supply.supply_tech_dict['co2_content_msw']
            * supply.supply_tech_dict['msw_share_fossile']
            )

    # Allocate fixed fossil traffic emissions uniformly over the simulated hours.
    # This is an accounting allocation, not the timing of driving or refuelling.
    n_hours = len(df_results)
    mobility_co2 = sum(supply.get_mobility_period_emissions(n_hours).values())
    df_results['m_co2_mobility'] = mobility_co2 / n_hours if n_hours else 0.0
    co2_columns = [col for col in df_results.columns
                   if col != 'v_co2_tot'
                   and (col.startswith('v_co2') or col.startswith('m_co2'))]
    df_results['v_co2_tot'] = df_results[co2_columns].sum(axis=1)

        
def reduce_timeframes(energy_demand, supply, tech_instances, n_days):
    
    # Update demand data:
    energy_demand.reduce_timeframe(n_days)
    
    # Update supply data:
    supply.reduce_timeframe(n_days)
    
    # Update tech data:
    for tech_name, tech_instance in tech_instances.items():
         tech_instance.reduce_timeframe(n_days)
         

def positive_values_test(df_values, description, error_accepted=-1e-3):
    
    """
    Checks if all values in a dataframe column are positive. Raises an
    exception if one or more values are negative.
    
    Parameters
    ----------
    df_values : pandas dataframe column
        Values to be checked.
    description : string
        Description of technology / energy type / ... (used for error message).
    error_accepted : float
        Accepted error (e.g. a value of -3e-14 counts as 0).

    Returns
    -------
    n/a
    """
            
    negative_check = (df_values < error_accepted).any()
            
    if negative_check == True:
        print(f"Positive value test for {description} not successful!")
        print(f"Min. value: {df_values.min()}")
        raise Exception(f"{description} contains negative values!")
        

# def positive_values_test_df(df_values, description, error_accepted=C.NEG_ACC):
def positive_values_test_df(
        df_values,
        description,
        error_accepted=-0.1,
        exempted_columns=[],
        relative_error_accepted=0.0,
        ):
    
    """
    Checks if all values in a dataframe are positive. Raises an
    exception if one or more values are negative and prints the column headers
    of columns containing negative values.
    
    Parameters
    ----------
    df_values : pandas dataframe (can contain multiple columns)
        Values to be checked.
    description : string
        Description of technology / energy type / ... (used for error message).
    error_accepted : float
        Accepted error (e.g. a value of -3e-14 counts as 0).
    exempted_columns : list of strings
        List containing the column header that are exempted from the test (i.e.
        they can contain negative values.)
    relative_error_accepted : float
        Additional accepted error relative to the largest absolute value of
        the tested columns (e.g. 1e-6 for the accuracy of an optimisation
        solver, whose tolerances are relative).

    Returns
    -------
    n/a
    """
    
    # Initialize an empty list to store column headers with negative values
    negative_columns = []

    if relative_error_accepted > 0.0:
        tested = df_values[[c for c in df_values.columns if c not in exempted_columns]]
        max_abs = tested.select_dtypes('number').abs().max().max()
        if np.isfinite(max_abs):
            error_accepted -= relative_error_accepted*max_abs
    
    # Iterate through each column in the DataFrame
    for column in df_values.columns:
        if column in exempted_columns:
            pass
        
        elif (df_values[column] < error_accepted).any():
        # Check if any value in the column is negative
            negative_columns.append(column)
     
    if len(negative_columns) > 0:
        print(f"Positive value test for {description} not successful!")
        raise Exception(f"{description} contains negative values in the following columns: {negative_columns}")

def unmet_demand_test(df_scen, share_accepted=1e-3):

    """
    Checks if the annual unmet demand of the optimisation exceeds the accepted
    share of the annual demand. Unmet demand is penalised with bigM and should
    therefore not occur; large values indicate that the solver returned an
    invalid solution (e.g. due to numerical issues).

    Parameters
    ----------
    df_scen : pandas dataframe
        Results dataframe containing the columns 'd_e', 'd_h', 'd_e_unmet',
        'd_h_unmet' and 'd_h_unmet_dhn'.
    share_accepted : float
        Accepted share of annual unmet demand in annual demand [-].

    Returns
    -------
    n/a
    """

    unmet = {
        'electricity':(
            df_scen['d_e_unmet'].clip(lower=0).sum(),
            df_scen['d_e'].sum()
            ),
        'heat':(
            df_scen['d_h_unmet'].clip(lower=0).sum()
            + df_scen['d_h_unmet_dhn'].clip(lower=0).sum(),
            df_scen['d_h'].sum()
            ),
        }

    for carrier, (unmet_yr, demand_yr) in unmet.items():
        if unmet_yr > share_accepted*demand_yr:
            print(f"Unmet demand test for {carrier} not successful!")
            raise Exception(
                f"Unmet {carrier} demand of {unmet_yr:.0f} kWh exceeds "
                f"{share_accepted:.1%} of annual {carrier} demand "
                f"({demand_yr:.0f} kWh)."
                )


def cost_consistency_test(dict_total_costs, rel_accepted=1e-6):

    """
    Checks after an optimisation that the total costs of the optimiser
    (monetary and CO2, from Calliope) match the cost module (Kostenmodul,
    computed by DEM from the energy flows). A difference means that one of
    the two calculations is wrong, e.g. a cost that Calliope did not
    receive.

    Parameters
    ----------
    dict_total_costs : dictionary
        Total costs of the optimisation, with the keys 'monetary', 'co2' and
        'Kostenmodul' (see DistrictEnergyModel.__process_optimisation_results).
    rel_accepted : float
        Accepted difference relative to the larger absolute value [-].

    Returns
    -------
    n/a
    """

    cost_overview = dict_total_costs['Kostenmodul']['cost_overview']
    totals = {
        'monetary [CHF]':(
            dict_total_costs['monetary']['total'],
            cost_overview['monetary']['total']
            ),
        'CO2 [kg]':(
            dict_total_costs['co2']['total'],
            cost_overview['co2']
            ),
        }

    for name, (total_opt, total_km) in totals.items():
        diff = total_opt - total_km
        if abs(diff) > rel_accepted*max(abs(total_opt), abs(total_km), 1.0):
            print(f"Cost consistency test for {name} not successful!")
            raise Exception(
                f"Total {name} of the optimiser ({total_opt:.2f}) differs from "
                f"the cost module ({total_km:.2f}) by {diff:.2f} "
                f"(accepted: {rel_accepted:.0e} relative)."
                )


def create_results_directory(arg_path, arg_results_dir_name):

    base_path = Path(arg_path)

    for i in range(100000):

        if i == 0:
            dirname = arg_results_dir_name
        else:
            dirname = f"{arg_results_dir_name} ({i})"

        full_path = base_path / dirname

        if not full_path.exists():
            full_path.mkdir(parents=True)
            return str(full_path)

    raise RuntimeError("Could not create unique directory")
    
def create_directory_if_not(dir_path):
    full_path = Path(dir_path)
    full_path.mkdir(parents=True, exist_ok=True)
    return full_path

# def save_values_to_txt(arg_results_dir, arg_filename, arg_dict_data):
    
#     """
#     Writes values with respective keys to a .txt file and stores it in
#     arg_results_dir directory.
#     """
    
#     #dictionary = dict(zip(arg_keys_list, arg_values_list))
#     dictionary = arg_dict_data
    
#     file = arg_results_dir + '/' + arg_filename
    
#     with open(file, 'w') as f: 
#         for key, value in dictionary.items():
#             f.write('%s: %s\n' % (key, value))
     

# def input_data_to_file(arg_results_dir, arg_filename, arg_input_data_list):
    
#     # OBSOLETE (REPLACED BY input_to_file() in dem_helper.py)
    
#     """
#     Writes inputs values that have been saved in a list to a file as a
#     dataframe and stores it in arg_results_dir directory.
    
#     Parameters
#     ----------
#     arg_results_dir: string
#         Path to directory where results shall be stored (e.g. 'model/results')
#     arg_filename: string
#         Name of file name, incl. extension (will be created) (e.g. 'data.txt')
#     arg_input_data_list: list
#         List containing input data. Each entry of the list is a list of the
#         following form: ['parameter', parameter_value, 'description']

#     Returns
#     -------
#     n/a
#     """
    
#     df = pd.DataFrame(arg_input_data_list, columns=['parameter','value','description'])
    
#     if arg_results_dir == '':
#         file = arg_filename
#     else:
#         file = arg_results_dir + '/' + arg_filename
    
#     df.to_csv(file)


# def compute_hp_input(arg_v_h_hp, arg_cop):

    
#     """
#     Computes the share of electricity and environmental energy input of the
#     heat pump based on the thermal output using a fixed cop.
    
#     Parameters
#     ----------
#     arg_v_h_hp : float
#         Thermal output of heat pump [kWh].
#     arg_cop : float
#         Fixed Coefficient Of Performance (COP) [-]. 

#     Returns
#     -------
#     list
#         a list of length=2 with the input energy.
#         Item 0: electricity input [kWh]
#         Item 1: environmental input [kWh]
#     """
    
#     '''
#     TO BE ADDED:
#         - Temperature dependent COP
#     '''
    
#     u_e_hp = arg_v_h_hp/arg_cop # [kWh] electricity input to heat pump
#     u_env_hp = arg_v_h_hp - u_e_hp # [kWh] environmental input (air, water, ground) to hp
    
#     return [u_e_hp, u_env_hp]


# def d_e_hr_split(arg_d_e_hr, arg_d_h_e_hr):
    
    
#     """
#     Splits the electricity profile in two parts: direct and heating. Direct part
#     is used for electric appliances directly (e.g. lighting, ...).
    
#     Parameters
#     ----------
#     arg_d_e_hr : pandas dataseries (e.g. column of a dataframe)
#         Electricity load profile (total, incl. hp etc...) [kWh].
#     arg_d_h_e_hr : pandas dataseries (e.g. column of a dataframe)
#         Electricity load profile for heating (hp, eh, ...) [kWh]. 

#     Returns
#     -------
#     list
#         List with direct electricity load profile [kWh].
#     """
#     if len(arg_d_e_hr) == len(arg_d_h_e_hr):
#         df_d_e_direct_hr = arg_d_e_hr - arg_d_h_e_hr
    
#     else:
#         sys.exit("Error in d_e_hr_split(): input arguments must be of same length!")
    
#     list_d_e_direct_hr = df_d_e_direct_hr.tolist()
    
#     return list_d_e_direct_hr


def distance_between_coord(lat1, lon1, lat2, lon2):
    
    lat1 = float(lat1)
    lon1 = float(lon1)
    lat2 = float(lat2)
    lon2 = float(lon2)
    
    """
    Calculates the distance between two coordinates in decimal degrees
    using the Haversine formula.
    
    Parameters
    ----------
    lat1: float
        latitude of location 1 as decimal number (e.g. 47.556)
    lon1: float
        longitude of location 1 as decimal number
    lat2: float
        latitude of location 2 as decimal number (e.g. 47.556)
    lon2: float
        longitude of location 2 as decimal number

    Returns
    -------
    float
        distance between to coordinate points [km].
    """
    
    R = 6371  # radius of the earth in km
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2)**2 + \
        math.cos(phi1) * math.cos(phi2) * \
        math.sin(delta_lambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    # return distance in km
    dist = R*c
    
    return dist


def check_tech_for_scenario(techs, scenario, scen_techs, replaced_techs=()):
    """
    Raise a ValueError if a specific technology required for a scenario is not
    deployed.

    Parameters
    ----------
    techs : list of str
        List with names of required technologies as found in scen_techs
        (e.g. ['heat_pump','solar_pv']).
    scenario : str
        Name of scenario as found in scen_techs (e.g. 'pv_integration').
    scen_techs : dictionary
        Dictionary containing info about technologies. Input to
        dem.DistrictEnergyModel.generate_scenario().
    replaced_techs : list of str
        Technologies that are switched off because they are replaced by
        national generators. They are kept in the simulation with zero
        generation and are therefore not required to be deployed.

    Raises
    ------
    ValueError
        If required technology is not deployed, a ValueError is raised.

    Returns
    -------
    None.

    """
    
    for tech in techs:

        if scen_techs[tech]['deployment'] == False and tech not in replaced_techs:

            printout = (
                f"'{scenario}' scenario could not be computed "
                f"because scen_techs['{tech}']['deployment'] = False. "
                "Change to 'True' in order to "
                "compute this scenario. If working with .yaml input files, "
                "this can be changed in technologies.yaml\n"
                )
            
            raise ValueError(printout)


def active_combined_storages(scen_techs):
    """
    Storages that take part in scenario_battery_plus_thermal_energy_storage:
    those whose technology is deployed and whose scenario size
    (scenario_battery_plus_thermal_energy_storage.storages.<tech>.capacity_kWh)
    is > 0. Returns a list in the order bes, tes_decentralised.
    """
    storages = scen_techs['scenario_battery_plus_thermal_energy_storage']['storages']
    return [
        tech for tech in ('bes', 'tes_decentralised')
        if scen_techs[tech]['deployment'] is True
        and storages[tech]['capacity_kWh'] > 0
        ]


def validate_scenario_battery_plus_thermal_energy_storage(scen_techs,
                                                         warn_single_storage=True):
    """Validate the configuration of the combined manual storage scenario.

    The activation boolean belongs to
    ``scen_techs['scenarios']['scenario_battery_plus_thermal_energy_storage']``.
    Settings belong to
    ``scen_techs['scenario_battery_plus_thermal_energy_storage']``.
    A missing or disabled scenario is ignored. With no active storage, warn
    and continue without storage dispatch. ``storages`` holds the size
    (``capacity_kWh``, finite, >= 0) and the initial charge (``initial_charge``,
    0-1) of ``bes`` and ``tes_decentralised`` in this scenario; a storage is
    active if its technology is deployed and its capacity_kWh is > 0 (see
    active_combined_storages). capacity_kWh > 0 for a technology that is not
    deployed is an error. The technologies' capacity_kWh_max is only the
    optimiser's maximum and is not used here. With only one active storage
    unit, emit a UserWarning and continue (unless warn_single_storage is False: used when
    a legacy single-storage scenario runs through this scenario). This
    function does not change the configuration.

    ``electricity_supply_order`` must include all deployed supported local
    generators; absent supported names may remain in the list and are skipped.
    Grid supply and storage units are not local generators in this list.
    ``storage_priority`` contains charge and discharge orders, each listing
    bes and tes_decentralised exactly once. Disabled storage units remain in
    the configured lists and are skipped during dispatch.
    ``heat_pump_tes_min_electric_power_kW`` is a finite nonnegative electrical
    power threshold that additional HP-driven TES charging must exceed
    (0 disables it). HP is the only charging path in this manual scenario.
    ``heat_pump_tes_capacity_factor`` is finite and at least 1. It multiplies
    the annual HP building-heating peak, before any storage operation, to
    bound total HP output. Building heating uses that capacity first.

    This validates configuration only; conversion paths, capacity limits and
    energy balances must also be enforced by the scenario implementation.

    Raises
    ------
    ValueError
        If an enabled configuration is inconsistent or has invalid types.
    """
    scenario = 'scenario_battery_plus_thermal_energy_storage'

    def fail(message):
        raise ValueError(f"{scenario}: {message}")

    if not isinstance(scen_techs, dict):
        fail('scen_techs must be a dictionary.')
    scenarios = scen_techs.get('scenarios', {})
    if not isinstance(scenarios, dict):
        fail('scenarios must be a dictionary.')
    if scenario not in scenarios:
        return
    enabled = scenarios[scenario]
    if not isinstance(enabled, bool):
        fail('scenario activation in scenarios must be a boolean.')
    if not enabled:
        return
    # A manual priority controller must not pre-dispatch storage for Gurobi;
    # the optimiser determines its own storage operation and conversion paths.
    # (The model ignores the scenario in optimisations with a warning and
    # does not call this validator then; this guards direct calls.)
    if scen_techs.get('optimisation', {}).get('enabled', False):
        fail('This is a manual scenario. Disable optimisation, or disable '
             'the combined scenario when running the optimiser.')
    config = scen_techs.get(scenario)
    if not isinstance(config, dict):
        fail('scenario settings must be a separate top-level dictionary.')
    # Do not silently reinterpret old direct-heater or source-order settings
    # as HP-only operation. Existing YAML files must remove these options.
    obsolete = {'tes_charge_heat_source_order', 'tes_direct_max_electric_power_kW'}
    if obsolete.intersection(config):
        fail('TES charging now uses only the heat pump. Remove obsolete settings: '
             + ', '.join(sorted(obsolete.intersection(config))) + '.')

    def deployed(tech):
        settings = scen_techs.get(tech)
        if not isinstance(settings, dict):
            fail(f"Missing technology settings for '{tech}'.")
        value = settings.get('deployment')
        if not isinstance(value, bool):
            fail(f"{tech}.deployment must be a boolean.")
        return value

    def ordered_sources(key, supported):
        value = config.get(key)
        if not isinstance(value, list) or any(
                not isinstance(item, str) for item in value):
            fail(f'{key} must be a list of technology names.')
        if len(value) != len(set(value)):
            fail(f'{key} contains duplicate technologies.')
        unknown = sorted(set(value) - set(supported))
        if unknown:
            fail(f'{key} contains unknown or unsupported technologies: {unknown}.')
        return value

    # Sizes and initial charges of this scenario (not the technologies'
    # capacity_kWh_max, which is only the optimiser's maximum):
    storages = config.get('storages')
    if (not isinstance(storages, dict)
            or set(storages) != {'bes', 'tes_decentralised'}):
        fail('storages must contain exactly bes and tes_decentralised.')
    for tech in ('bes', 'tes_decentralised'):
        size = storages[tech]
        if not isinstance(size, dict) or set(size) != {'capacity_kWh', 'initial_charge'}:
            fail(f'storages.{tech} must contain exactly capacity_kWh and initial_charge.')
        for key in ('capacity_kWh', 'initial_charge'):
            value = size[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                fail(f'storages.{tech}.{key} must be a finite nonnegative number.')
        if size['initial_charge'] > 1:
            fail(f'storages.{tech}.initial_charge must be in [0, 1].')
        if size['capacity_kWh'] > 0 and not deployed(tech):
            fail(f'storages.{tech}.capacity_kWh is {size["capacity_kWh"]} but '
                 f'{tech}.deployment is false. Deploy {tech} or set its '
                 'capacity_kWh to 0.')

    for tech in ('bes', 'tes_decentralised'):
        deployed(tech)  # type check of the deployment flags
    active = active_combined_storages(scen_techs)
    bes_active = 'bes' in active
    tes_active = 'tes_decentralised' in active
    # Grid supply accounts for residual electricity and its import mix.
    if not deployed('grid_supply'):
        fail('grid_supply.deployment must be true for residual electricity.')

    # Manual dispatch needs valid storage parameters.
    for tech in active:
        settings = scen_techs[tech]
        for key in ('chg_dchg_per_cap_max',
                    'eta_chg_dchg', 'bes_gamma' if tech == 'bes' else 'tes_gamma'):
            value = settings[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                fail(f'{tech}.{key} must be a finite nonnegative number.')
        if not 0 < settings['eta_chg_dchg'] <= 1:
            fail(f'{tech}.eta_chg_dchg must be in (0, 1].')
        loss_key = 'bes_gamma' if tech == 'bes' else 'tes_gamma'
        if settings[loss_key] > 1:
            fail(f'{tech}.{loss_key} must be in [0, 1].')

    for old_scenario in ('battery_energy_storage', 'thermal_energy_storage'):
        if scenarios.get(old_scenario, False):
            fail(f"Disable the legacy scenario '{old_scenario}' to avoid "
                 'running multiple storage controllers.')

    if 'prioritize_tes_over_bes' in config:
        fail('prioritize_tes_over_bes has been replaced by storage_priority: '
             'use charge and discharge lists.')
    priorities = config.get('storage_priority')
    if not isinstance(priorities, dict):
        fail('storage_priority must contain charge and discharge lists.')
    if set(priorities) != {'charge', 'discharge'}:
        fail('storage_priority must contain exactly charge and discharge.')
    for direction in ('charge', 'discharge'):
        order = priorities[direction]
        if (not isinstance(order, list)
                or any(not isinstance(tech, str) for tech in order)
                or len(order) != 2
                or set(order) != {'bes', 'tes_decentralised'}):
            fail(f'storage_priority.{direction} must list bes and '
                 'tes_decentralised exactly once.')

    threshold = config.get('heat_pump_tes_min_electric_power_kW')
    if (isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(threshold)
            or threshold < 0):
        fail('heat_pump_tes_min_electric_power_kW must be a finite '
             'nonnegative number in kW (0 disables the threshold).')

    # A factor below one would put the inferred fleet capacity below its own
    # annual building-heating peak. Reserve above that peak must be explicit.
    factor = config.get('heat_pump_tes_capacity_factor')
    if (isinstance(factor, bool) or not isinstance(factor, (int, float))
            or not math.isfinite(factor) or factor < 1):
        fail('heat_pump_tes_capacity_factor must be a finite number >= 1.')

    generators = ('solar_pvrooftop', 'solar_pvalpine', 'wind_power',
                  'biomass', 'hydro_power')
    order = ordered_sources('electricity_supply_order', generators)
    active_generators = {tech for tech in generators if deployed(tech)}
    missing = sorted(active_generators - set(order))
    # Keep disabled/absent supported names in the order so deployment changes
    # do not require rewriting it; the mix function skips absent objects.
    if missing:
        fail(f'electricity_supply_order omits deployed generators: {missing}.')

    if tes_active:
        # As in the TES-only scenario, discharge always replaces HP heat;
        # no separate list of eligible building heating technologies is needed.
        if not deployed('heat_pump'):
            fail('TES charging and discharge require heat_pump.deployment=true.')
        if not scen_techs['tes_decentralised']['connections']['heat_pump']:
            fail('TES charging and discharge require the TES heat_pump connection.')
        # Zero means no extra HP power; infinity means no configured power cap.
        hp_limit = scen_techs['heat_pump']['kW_th_max']
        try:
            hp_limit = float(hp_limit)
        except (ValueError, TypeError):
            fail('heat_pump.kW_th_max must be nonnegative or inf.')
        if math.isnan(hp_limit) or hp_limit < 0:
            fail('heat_pump.kW_th_max must be nonnegative or inf.')

    # Zero capacity is a valid no-storage reference case, including legacy BES.
    # Keep all other validation above, then report that dispatch will be skipped.
    if not active:
        warnings.warn(
            f'{scenario}: No storage is active; continuing without storage dispatch.',
            UserWarning, stacklevel=2)
    elif warn_single_storage and (not bes_active or not tes_active):
        inactive = 'bes' if not bes_active else 'tes_decentralised'
        warnings.warn(
            f'{scenario}: {inactive} is not active (deployment=False or '
            f'storages.{inactive}.capacity_kWh=0). The scenario will run '
            'without this storage unit. Check whether activation was forgotten.',
            UserWarning,
            stacklevel=2,
        )


# def multi_objective_weights(steps):
#     """
#     Return weights for two objectives in a multi-objective optimisation, used
#     for generating a pareto front. The weights sweep from 1.0 to 0.0 and vice
#     versa.

#     Parameters
#     ----------
#     steps : int
#         Number of steps to sweep through the weights. The first weight is not
#         counted as a step. Example: 2 steps equates to weights [0.0, 0.5, 1.0]

#     Returns
#     -------
#     obj_1_steps : list
#         List of weights for objective 1, sweeping from 1.0 to 0.0.
#     obj_2_steps : list
#         List of weight for objective 2, sweeping from 0.0 to 1.0.

#     """
    
#     multi_obj_steps = steps
    
#     obj_1_steps = []
#     obj_2_steps = []

#     # Compute number of optimisations runs:

#     stepsize = 1.0/multi_obj_steps

#     # Initialise objective weights:
#     obj_1_weight = 1.0
#     obj_2_weight = 0.0

#     for i in range(multi_obj_steps + 1):
        
#         if i < multi_obj_steps:
#             # Update weights:
#             obj_1_weight = 1.0 - i*stepsize
#             obj_2_weight = 1 - obj_1_weight
#         elif i == multi_obj_steps:
#             # Assign last step to avoid rounding errors:
#             obj_1_weight = 0.0
#             obj_2_weight = 1.0
            
#         obj_1_weight = round(obj_1_weight, 4)
#         obj_2_weight = round(obj_2_weight, 4)
        
#         obj_1_steps.append(obj_1_weight)
#         obj_2_steps.append(obj_2_weight)
        
#     return obj_1_steps, obj_2_steps


def save_to_pickle(obj, dir_path, filename):
    """
    Save an object to a pickle file.

    Parameters
    ----------
    obj : var
        Python object to be saved to pickle file.
    dir_path : str
        Path to directory where the file shall be saved (e.g 'data/results').
    filename : str
        Name of pickle file, without extension (e.g. 'my_data').

    Returns
    -------
    None.

    """
    
    import pickle
    
    filepath = f"{dir_path}/{filename}.pkl"

    with open(filepath, 'wb') as handle:
        pickle.dump(obj, handle, protocol=pickle.HIGHEST_PROTOCOL)
        
def load_from_pickle(dir_path, filename):
    """
    Return object that is loaded form a pickle file.

    Parameters
    ----------
    dir_path : str
        Path to directory where pickle file is stored (e.g 'data/results').
    filename : str
        Name of pickle file, without extension (e.g. 'my_data').

    Returns
    -------
    obj : var
        Python object to be read from pickle file.

    """
    
    import pickle
    
    filepath = f"{dir_path}/{filename}.pkl"
    
    with open(filepath, 'rb') as handle:
        obj = pickle.load(handle)
        
    return obj


# def days_between_dates(start_date, end_date):
#     """
#     Calculate the number of days between two dates (inclusive).

#     Parameters
#     ----------
#     start_date : str
#         The start date in the format 'YYYY-MM-DD'.
#     end_date : str
#         The end date in the format 'YYYY-MM-DD'.

#     Returns
#     -------
#     int
#         The number of days between the start and end dates, inclusive.

#     """

#     # Convert the date strings to datetime objects
#     start_date = datetime.strptime(start_date, '%Y-%m-%d')
#     end_date = datetime.strptime(end_date, '%Y-%m-%d')
    
#     # Calculate the difference between the dates
#     delta = end_date - start_date
    
#     # Return the number of days (including both start and end dates)
#     return delta.days + 1


# def number_of_timesteps(start_date, end_date, ts_resolution=60):
#     """
#     Calculate the number of timesteps in a given simulation timeframe.

#     Parameters
#     ----------
#     start_date : str
#         The start date in the format 'YYYY-MM-DD'.
#     end_date : str
#         The end date in the format 'YYYY-MM-DD'.
#     ts_resolution : int
#         Timestemp resolution (i.e. length of one timestep) in minutes.

#     Returns
#     -------
#     no_ts : int
#         Number of timesteps in given timeframe (rounded to int).

#     """
    
#     # Calculate number of days in given timeframe (incl. first and last day):
#     days = days_between_dates(start_date, end_date)
    
#     # Calculate no of timesteps per hour:
#     num_ts_hours = 60.0 / ts_resolution
    
#     # Number of timesteps in given timeframe:
#     num_ts = int(days*24*num_ts_hours)
    
#     return num_ts


# def electricity_production_plant_data(epp_file_path, plant_type):
#     """
#     Write data of electricity production plants for specific plant type
#     (e.g. wind power, solar pv, ...) to a pandas dataframe.
#     Data is taken from BFE database on electricity production plants
#     (Elektrizitätsproduktionsanlagen).
    
#     To be implemented:
#         Municipality name is adjusted according to names found in metafile.
    

#     Parameters
#     ----------
#     file_path : str
#         Path to ElectricityProductionPlant.csv file, which is obtained from
#         BFE database.
#     plant_type : str
#         Type of electricity production plant (e.g. wind power).

#     Raises
#     ------
#     Exception
#         If the chose electricity production plant is invalid. This means either
#         it doesn't exist or hasn't been implemented in the method yet.

#     Returns
#     -------
#     df_epp : pandas dataframe
#         Dataset reduced for chosen plant type.

#     """
    
#     # Select plant type:
#     if plant_type == 'wind_power':
#         maincat = 'maincat_2'
#         subcat = 'subcat_3'
#     else:
#         raise Exception("plant_type invalid.")
    
#     # ADD OTHERS HERE WHERE REQUIRED
        
#     # Read file:
#     df_epp_all = pd.read_csv(epp_file_path)
    
#     # Filter for specified plant type:
#     cat_filter = (
#         df_epp_all['MainCategory'] == maincat)\
#         & (df_epp_all['SubCategory'] == subcat
#               )
#     df_epp = df_epp_all[cat_filter]
    
    
#     # df_epp = df_epp_all
    
#     return df_epp


# def epp_installed_cap_by_munic(df_epp, df_meta, plant_type, file_dir='', to_csv=True):
    
#     '''
#     Generate csv file with installed capacity of electricity production plant
#     aggregated by municipalities.
    
    
#     - Sum per municipality
#     - Keep:
#         - Municipality
#         - Canton
#         - TotalPower
#     '''
    
#     # Initialize new dataframe to store installed capacity for each munic:
#     df_epp_all_munics = df_meta['Municipality'].copy()
    
#     # Reduce existing epp dataframe to only keep relevant columns:
#     # df_reduced = df_epp[['Municipality', 'Canton', 'PV_TotalPower']]
#     df_reduced = df_epp[['Municipality', 'PV_TotalPower']]
    
#     # Aggregate by municipality:
#     # df_epp_munic = df_reduced.groupby(['Municipality', 'Canton']).sum()
#     df_epp_munic = df_reduced.groupby(['Municipality']).sum()
#     df_epp_munic.reset_index(inplace=True)
    
#     # Merge dataframes on 'Municipality' column
#     df_epp_inst = pd.merge(df_epp_all_munics, df_epp_munic, on='Municipality', how='left')
    
#     # Fill missing values with 0
#     df_epp_inst['p_kW'] = df_epp_inst['PV_TotalPower'].fillna(0)
    
#     # Drop 'PV_TotalPower' column
#     df_epp_inst.drop('PV_TotalPower', axis=1, inplace=True)
    
    
#     if to_csv:
#         csv_file = file_dir + f'p_installed_kW_{plant_type}.csv'
#         df_epp_inst.to_csv(csv_file)
    
#     return df_epp_inst


# def munic_name(names, names_file_path):
#     """
#     ___ !!! UNDER CONSTRUCTION !!! ___

#     Take a list of municipality names and return the correct name as per
#     metafile.

#     Parameters
#     ----------
#     names : list or dataframe
#         List of municipality names to be checked.
#     names_file_path : str
#         Path to excel file with list of invalid names and corresponding
#         names acc. to metafile.

#     Returns
#     -------
#     df_names_correct : pandas dataframe
#         Dataframe with the following columns:
#             - 'invalid_name': names from input list 'names'
#             - 'metafile_names': corresponding names acc. metafile

#     """
    
#     df_names_correct = ...
    
#     return df_names_correct

def check_dataseries_lengths(*dataseries):
    lengths = [len(ds) for ds in dataseries]
    # for l in lengths:
    #     print(l)
    if len(set(lengths)) != 1:
        raise ValueError("All dataseries must have the same length")


def save_calliope_dicts_to_yaml(
        dir_path,
        model_dict,
        tech_groups_dict,
        techs_dict,
        loc_dict,
        links_dict,
        run_dict
        ):
    
    import yaml
    import os
    
    def save_dict_to_yaml(data, file_path):
        """Save a dictionary to a YAML file."""
        with open(file_path, 'w') as file:
            yaml.dump(data, file, default_flow_style=False)
    
    def save_dicts_to_yaml(
            dir_path,
            model_dict,
            tech_groups_dict,
            techs_dict,
            loc_dict,
            links_dict,
            run_dict
            ):
        """Convert and save dicts to YAML files in the specified directory."""
        # Create the directory if it doesn't exist
        os.makedirs(dir_path, exist_ok=True)
    
        # Define the dictionary names and corresponding filenames
        dicts = {
            'model': model_dict,
            'tech_groups': tech_groups_dict,
            'techs': techs_dict,
            'locations': loc_dict,
            'links': links_dict,
            'run': run_dict
        }
    
        # Save each dictionary as a YAML file
        for name, data in dicts.items():
            file_path = os.path.join(dir_path, f"{name}.yaml")
            save_dict_to_yaml(data, file_path)
    
    save_dicts_to_yaml(
        dir_path,
        model_dict,
        tech_groups_dict,
        techs_dict,
        loc_dict,
        links_dict,
        run_dict
        )
    
def _get_master_files_info(master_file_general_path, master_file_year_path):
    """
    Return file name, size and modification time of the general and the
    year-specific master file. Stored next to a community file to detect
    whether the master data changed since the community file was created.
    """
    info = {}
    for key, path in [
            ('master_file_general', master_file_general_path),
            ('master_file_year', master_file_year_path),
            ]:
        stat = os.stat(path)
        info[key] = {
            'file': os.path.basename(path),
            'size': stat.st_size,
            'mtime_ns': stat.st_mtime_ns,
            }
    return info

def _read_master_files_info(master_info_path):
    """
    Return the master files info stored next to a community file, or None if
    the file is missing or cannot be read.
    """
    try:
        with open(master_info_path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None

def get_com_files(com_nr,
                 master_data_dir,
                 com_data_dir,
                 # master_file, 
                 # meta_file,
                 master_file_general,
                 meta_file_general,
                 master_file_year,
                 meta_file_year,
                 ):
    
    # meta_file_path = master_data_dir + meta_file
    # df_meta = pd.read_feather(meta_file_path)
    meta_file_general_path = master_data_dir + meta_file_general
    df_meta_general = pd.read_feather(meta_file_general_path)
    
    meta_file_year_path = master_data_dir + meta_file_year
    df_meta_year = pd.read_feather(meta_file_year_path)
    
    # Merge general with year-specific meta data:
    df_meta = df_meta_general.merge(
        df_meta_year,
        on="GGDENR",
        how="left"
    )
    
    if not (df_meta['GGDENR'] == com_nr).any():
        raise ValueError(
            f"district_number {com_nr} not found in {meta_file_general}. "
            "For Swiss municipalities, use the BFS commune number.")
    com_name = df_meta.loc[df_meta['GGDENR']==com_nr,'Municipality'].iloc[0]
    com_kt = df_meta.loc[df_meta['GGDENR']==com_nr,'Canton'].iloc[0]
    
    com_yr_file_name = df_meta.loc[df_meta['Municipality'] == com_name, 'Filename'].item() + '.csv'
    com_yr_file_path = com_data_dir + com_yr_file_name
    
    create_directory_if_not(com_data_dir)

    master_file_general_path = master_data_dir + master_file_general
    master_file_year_path = master_data_dir + master_file_year

    # The community file is a cache of the municipality's rows of the master
    # files. Next to it, the size and modification time of the master files
    # it was built from are stored. If they differ from the current master
    # files (or are missing), the community file is rebuilt:
    master_info_path = com_yr_file_path[:-len('.csv')] + '.master_data.json'
    master_info = _get_master_files_info(
        master_file_general_path,
        master_file_year_path
        )

    file_exist = os.path.isfile(com_yr_file_path)
    file_up_to_date = (
        file_exist
        and _read_master_files_info(master_info_path) == master_info
        )

    if not file_up_to_date:
        if file_exist:
            print(
                f"Master data changed since {com_yr_file_name} was created. "
                "The community file is rebuilt.")

        # Read the municipality's rows of the general master file (filtering
        # before converting to pandas avoids loading all buildings):
        tbl_master_general = pa_feather.read_table(master_file_general_path)
        tbl_master_general = tbl_master_general.filter(
            pa_compute.equal(tbl_master_general['GGDENR'], com_nr)
            )
        df_master_general = tbl_master_general.to_pandas()

        df_master_year = pd.read_feather(master_file_year_path)

        # Merge to the community data:
        df_com_yr = df_master_general.merge(
            df_master_year,
            on="EGID",
            how="left"
        )

        # Write to temporary files first, so that an interrupted run cannot
        # leave an incomplete community file behind. The master data info is
        # written last, so that an interrupted run leads to a rebuild:
        com_yr_file_path_tmp = f"{com_yr_file_path}.{os.getpid()}.tmp"
        df_com_yr.to_csv(com_yr_file_path_tmp)
        os.replace(com_yr_file_path_tmp, com_yr_file_path)

        master_info_path_tmp = f"{master_info_path}.{os.getpid()}.tmp"
        with open(master_info_path_tmp, 'w') as f:
            json.dump(master_info, f, indent=4)
        os.replace(master_info_path_tmp, master_info_path)

    else:
        # read community file:
        df_com_yr = pd.read_csv(com_yr_file_path)
    
    # com_name for wind_power File:
    # com_name_wp = com_name
        
    # Change com_name containing forward slash (e.g. Biel/Bienne --> Biel_Bienne)
    if com_name == r"C'za Cadenazzo/Monteceneri": # Special case
        com_name = "Comunanza Cadenazzo_Monteceneri"
        
    if '/' in com_name:
        com_name = com_name.replace('/', '_')
        
    # # Change com_name in df_meta:
    df_meta.loc[df_meta['GGDENR']==com_nr, 'Municipality'] = com_name
        
    return com_name, com_kt, df_meta, df_com_yr

def get_df_simulation_profiles(
        df_simulation_profiles_general,
        df_simulation_profiles_year,
        ):
    
    if not df_simulation_profiles_general.index.equals(
        df_simulation_profiles_year.index
    ):
        raise ValueError("DataFrames do not have matching indices.")
    
    df_simulation_profiles_combined = pd.concat(
        [df_simulation_profiles_general, df_simulation_profiles_year],
        axis=1
    )
    
    return df_simulation_profiles_combined

def create_mobility_daily_results(energy_demand, supply, n_hours):
    mobility = energy_demand.get_mobility()
    if mobility is None:
        return pd.DataFrame(index=pd.RangeIndex(0, name='day'))
    return mobility.get_daily_results(n_hours).join(
        supply.get_mobility_daily_results(n_hours))


def create_dict_yr(df_base, energy_demand=None, supply=None):
    """Simulated-period sums, including uniformly allocated fossil traffic CO2.

    Historical `_yr` names are retained, including for shorter simulations.
    Summing hourly `v_co2_tot` already includes fossil traffic exactly once.
    """
    columns = df_base.columns
    dict_yr = {}
    
    for column in columns:
        if column == 'd_e_mobility_reference':
            continue  # Retired unscaled input profile, not a model demand.
        dict_yr[column + '_yr'] = df_base[column].sum()

    if energy_demand is not None and supply is not None:
        daily = create_mobility_daily_results(energy_demand, supply, len(df_base))
        if not daily.empty:
            for column in daily.columns:
                dict_yr[column + '_yr'] = float(daily[column].sum())
            emissions = supply.get_mobility_period_emissions(len(df_base))
            if 'm_co2_mobility_yr' in dict_yr:
                # A slice of an hourly frame retains the original uniform
                # allocation, rather than reverting to the fuel timing profile.
                emissions = supply.get_mobility_period_emissions()
                total = sum(emissions.values())
                factor = dict_yr['m_co2_mobility_yr'] / total if total else 0.0
                emissions = {name: value * factor for name, value in emissions.items()}
            for name, value in emissions.items():
                dict_yr['m_co2_' + name + '_yr'] = value
            if 'm_co2_mobility_yr' not in dict_yr:
                # Compatibility with frames created before hourly allocation.
                dict_yr['m_co2_mobility_yr'] = sum(emissions.values())
                dict_yr['v_co2_tot_yr'] += dict_yr['m_co2_mobility_yr']
            dict_yr['v_co2_excl_mobility_fuels_yr'] = (
                dict_yr['v_co2_tot_yr'] - dict_yr['m_co2_mobility_yr'])
        
    return dict_yr


# def update_electricity_mix_file(
#         df_change,
#         outfile_dir,
#         strom_profiles_2050_file,
#         electricity_mix_totals_file
#         ):
    
#     file = pd.read_feather(outfile_dir + strom_profiles_2050_file).reset_index(drop = True)
    
#     cons = file.iloc[:, -1]
    
#     totals = pd.read_feather(outfile_dir + electricity_mix_totals_file)
    
#     columns = df_change.columns
#     if columns.isin(totals.columns).sum() != len(columns):
#         raise(Exception('There columns are not valid!'))
#     else:
#         for col in columns:
#             totals[col] = df_change[col]
            
#     shares = totals.div(totals.sum(axis = 1), axis = 0)
    
    
#     import_file = pd.DataFrame(index = range(8760))
#     import_file['percent'] = 1 - totals.sum(axis = 1)/cons
#     import_file.loc[import_file['percent'] < 0, 'percent'] = 0
    
#     totals.columns = totals.columns.astype(str)
#     shares.columns = shares.columns.astype(str)
#     import_file.columns = import_file.columns.astype(str)
    
#     # print(shares)
    
#     totals_filename = 'CH_production_totals.feather'
#     shares_filename = 'CH_production_shares.feather'
#     import_filename = 'import_percentage_profile.feather'
    
#     totals.to_feather(outfile_dir + totals_filename)
#     shares.to_feather(outfile_dir + shares_filename)
#     import_file.to_feather(outfile_dir + import_filename)
    
    

# def create_electricity_mix_file(
#         outfile_dir,
#         strom_profiles_2050_file
#         ):

#     file = pd.read_feather(outfile_dir + strom_profiles_2050_file).reset_index(drop = True)

#     shares = pd.DataFrame(index = range(8760))
#     totals = pd.DataFrame(index = range(8760))

#     production_sum = file.iloc[:, [0, 1, 2, 3, 5, 6, 7]].sum(axis = 1)
#     consumption_sum = file.iloc[:, 12]

#     shares['hydro_share'] = file.iloc[:, :3].sum(axis = 1)/production_sum
#     shares['nuclear_share'] = file.iloc[:, 3]/production_sum
#     shares['wind_share'] = file.iloc[:, 5]/production_sum
#     shares['biomass_share'] = file.iloc[:, 6]/production_sum
#     shares['other_share'] = file.iloc[:, 7]/production_sum
    
#     totals['hydro_share'] = file.iloc[:, :3].sum(axis = 1)
#     totals['nuclear_share'] = file.iloc[:, 3]
#     totals['wind_share'] = file.iloc[:, 5]
#     totals['biomass_share'] = file.iloc[:, 6]
#     totals['other_share'] = file.iloc[:, 7]
    
#     import_file = pd.DataFrame(index = range(8760))
#     import_file['percent'] = 1 - production_sum/consumption_sum
#     import_file.loc[import_file['percent'] < 0] = 0
    
#     totals.columns = totals.columns.astype(str)
#     shares.columns = shares.columns.astype(str)
#     import_file.columns = import_file.columns.astype(str)
    
#     totals_filename = 'CH_production_totals.feather'
#     shares_filename = 'CH_production_shares.feather'
#     import_filename = 'import_percentage_profile.feather'
    
#     totals.to_feather(outfile_dir + totals_filename)
#     shares.to_feather(outfile_dir + shares_filename)
#     import_file.to_feather(outfile_dir + import_filename)
    
def get_m_e_ch_sum(tech_grid_supply):
    
    sum_a = (
        sum(tech_grid_supply.get_m_e_ch_hydro())
        + sum(tech_grid_supply.get_m_e_ch_nuclear())
        + sum(tech_grid_supply.get_m_e_ch_wind())
        + sum(tech_grid_supply.get_m_e_ch_biomass())
        + sum(tech_grid_supply.get_m_e_ch_other())
        )
    
    # sum_a = df_scen['m_e_ch_hydro'].sum() +\
    #         df_scen['m_e_ch_nuclear'].sum() +\
    #         df_scen['m_e_ch_wind'].sum() +\
    #         df_scen['m_e_ch_biomass'].sum() +\
    #         df_scen['m_e_ch_other'].sum()
            
    return sum_a

# def generate_e_mix(df_scen, el_mix_filename_path):
    
#     df_interim = pd.DataFrame(index = range(8760))
    
#     tmp_df = pd.read_feather(el_mix_filename_path)
#     df_interim['Hydro_share'] = tmp_df['hydro_share']
#     df_interim['Nuclear_share'] = tmp_df['nuclear_share']
#     df_interim['Wind_share'] = tmp_df['wind_share']
#     df_interim['Biomass_share'] = tmp_df['biomass_share']
#     df_interim['Other_share'] = tmp_df['other_share']
#     # print(df_interim.sum(axis = 1).sum())
#     del tmp_df
      
#     # Generate hourly profiles:
#     df_scen['m_e_ch_hydro'] = df_interim['Hydro_share']*df_scen['m_e_ch']
#     df_scen['m_e_ch_nuclear'] = df_interim['Nuclear_share']*df_scen['m_e_ch']
#     df_scen['m_e_ch_wind'] = df_interim['Wind_share']*df_scen['m_e_ch']
#     df_scen['m_e_ch_biomass'] = df_interim['Biomass_share']*df_scen['m_e_ch']
#     df_scen['m_e_ch_other'] = df_interim['Other_share']*df_scen['m_e_ch']
    
#     return df_scen

# def check_if_scenario_active(scen_techs):
#     """
#     Returns True if at least on of the scenario is activated.

#     Parameters
#     ----------
#     scen_techs : dictionary
#         Dictionary containing info about technologies. Input to
#         dem.DistrictEnergyModel.generate_scenario().

#     Returns
#     -------
#     check : bool
#         Returns True if at least one of the scenarios is activated.

#     """
    
#     list_scens = []
    
#     list_scens.append(scen_techs['optimisation']['enabled'])
    
#     for val in scen_techs['scenarios'].values():
#         list_scens.append(val)
    
#     check = any(list_scens)
    
#     # print(check)
    
#     return check

def get_plot_infos_RT():
    opac = 1.0
    opac_red_factor = 0.5 # reduced opacity 
    
    col_pv = f'rgba(238,238,0,{opac})' # 'yellow2'
    col_pv_exp = f'rgba(238,238,0,{opac*opac_red_factor})' # 'yellow2'
    col_wp =  f'rgba(51,51,255,{opac})'
    col_wp_exp =  f'rgba(51,51,255,{opac*opac_red_factor})'
    col_bm = f'rgba(0,112,0,{opac})'
    col_bm_exp = f'rgba(0,112,0,{opac*opac_red_factor})'
    col_hydro = f'rgba(0,0,255,{opac})'
    col_hydro_exp = f'rgba(0,0,255,{opac*opac_red_factor})'
    col_chp_gt = f'rgba(22,255,202,{opac})'

    # col_local_import = f'rgba(30,144,255,{opac})' # 'dodgerblue1'

    col_cross_border_import = f'rgba(119,136,153,{opac})' # 'lightslategray'
    col_CH_hydro = f'rgba(0,178,238,{opac})' # 'deepskyblue2'
    col_CH_nuclear = f'rgba(205,133,0,{opac})' # 'orange3'
    col_CH_wind =  f'rgba(140,20,252,{opac*opac_red_factor})'
    col_CH_biomass = f'rgba(50,205,50,{opac})' # 'limegreen'
    col_CH_other = f'rgba(162,205,90,{opac})' # 'darkolivegreen3'

    col_heat_pump = f'rgba(134, 7, 32,{opac})' # '#860720'
    col_tes_chg = f'rgba(239, 0, 140,{opac*opac_red_factor})' # '#EF008C'
    col_tes_dchg = f'rgba(239, 0, 140,{opac})' # '#EF008C'
    col_bes_chg = f'rgba(34, 153, 84,{opac*opac_red_factor})' # '#EF008C'
    col_bes_dchg = f'rgba(34, 153, 84,{opac})' # '#EF008C'
    col_gtes_chg = f'rgba(0, 0, 0,{opac*opac_red_factor})' # '#EF008C'
    col_gtes_dchg = f'rgba(0, 0, 0,{opac})' # '#EF008C'
    col_ws_chg = f'rgba(0, 0, 0,{opac*opac_red_factor})' # '#EF008C'
    col_ws_dchg = f'rgba(0, 0, 0,{opac})' # '#EF008C'

    col_hes_chg = f'rgba(135, 206, 235,{opac*opac_red_factor})' # '#EF008C'
    col_hes_dchg = f'rgba(135, 206, 235,{opac})' # '#EF008C'

    col_electric_heater = f'rgba(102,205,170,{opac})' # aquamarine3
    col_oil_boiler = f'rgba(255,64,64,{opac})' # brown1
    col_gas_boiler = f'rgba(255,97,3,{opac})' # cadmiumorange
    col_wood_boiler = f'rgba(205,133,0,{opac})' # 'orange3'
    col_district_heating = f'rgba(0,178,238,{opac})' # 'deepskyblue2'
    col_solar_thermal = f'rgba(238,238,0,{opac})' # 'yellow2'
    col_other =  f'rgba(119,136,153,{opac})' # 'lightslategray'
    
    col_wet_bm = f'rgba(139,69,19,{opac})'
    col_wet_bm_exp = f'rgba(139,69,19,{opac*opac_red_factor})'
    
    plot_dict = {
        'Electricity Profile Daily':{
            'column_headers':[
                'v_e_pv_cons',
                'v_e_pv_exp',
                'v_e_wp_cons',
                'v_e_wp_exp',
                'v_e_hydro_cons',
                'v_e_hydro_exp',
                'm_e_ch_hydro',
                'v_e_bm_cons',
                'v_e_bm_exp',
                'v_e_chp_gt',
                'm_e_ch_nuclear',
                'm_e_ch_wind',
                'm_e_ch_biomass',
                'm_e_ch_other',
                'm_e_cbimport',
                'v_e_bes',
                'u_e_bes'
                ],
            'column_labels':[
                'Solar',
                'Solar Einspeisung',
                'Wind',
                'Wind Einspeisung',
                'Wasser (lokal)',
                'Wasser Einspeisung',
                'Wasser',
                'Biomasse (lokal)',
                'Biomasse Einspeisung',
                'Gaskombikraftwerk',
                'Nuklear',
                'Wind',
                'Biomasse',
                'Andere Erneuerbare',
                'Ausland Import',
                'Batteriespeicher Entladen',
                'Battersiespeicher Laden'
                ],
            'colors':[
                col_pv,
                col_pv_exp,
                col_wp,
                col_wp_exp,
                col_hydro,
                col_hydro_exp,
                col_CH_hydro,
                col_bm,
                col_bm_exp,
                col_chp_gt,
                col_CH_nuclear,
                col_CH_wind,
                col_CH_biomass,
                col_CH_other,
                col_cross_border_import,
                col_bes_dchg,
                col_bes_chg
                ]
            },
        'Electricity Profile Weekly':{
            'column_headers':[
                'v_e_pv_cons',
                'v_e_pv_exp',
                'v_e_wp_cons',
                'v_e_wp_exp',
                'v_e_hydro_cons',
                'v_e_hydro_exp',
                'm_e_ch_hydro',
                'v_e_bm_cons',
                'v_e_bm_exp',
                'v_e_chp_gt',
                'm_e_ch_nuclear',
                'm_e_ch_wind',
                'm_e_ch_biomass',
                'm_e_ch_other',
                'm_e_cbimport',
                'v_e_bes',
                'u_e_bes'
                ],
            'column_labels':[
                'Solar',
                'Solar Einspeisung',
                'Wind',
                'Wind Einspeisung',
                'Wasser (lokal)',
                'Wasser Einspeisung',
                'Wasser',
                'Biomasse (lokal)',
                'Biomasse Einspeisung',
                'Gaskombikraftwerk',
                'Nuklear',
                'Wind',
                'Biomasse',
                'Andere Erneuerbare',
                'Ausland Import',
                'Batteriespeicher Entladen',
                'Battersiespeicher Laden'
                ],
            'colors':[
                col_pv,
                col_pv_exp,
                col_wp,
                col_wp_exp,
                col_hydro,
                col_hydro_exp,
                col_CH_hydro,
                col_bm,
                col_bm_exp,
                col_chp_gt,
                col_CH_nuclear,
                col_CH_wind,
                col_CH_biomass,
                col_CH_other,
                col_cross_border_import,
                col_bes_dchg,
                col_bes_chg
                ]
            },
        'Electricity Total Consumption':{
            'column_headers':[
                'v_e_pv_cons',
                'v_e_wp_cons',
                'v_e_hydro_cons',
                'm_e_ch_hydro',
                'v_e_bm_cons',
                'v_e_chp_gt',
                'm_e_ch_nuclear',
                'm_e_ch_wind',
                'm_e_ch_biomass',
                'm_e_ch_other',
                'm_e_cbimport'
                ],
            'column_labels':[
                'Solar',
                'Wind',
                'Wasser (lokal)',
                'Wasser',
                'Biomasse (lokal)',
                'Gaskombikraftwerk (lokal)',
                'Nuklear',
                'Wind',
                'Biomasse',
                'Andere Erneuerbare',
                'Ausland Import'
                ],
            'colors':[
                col_pv,
                col_wp,
                col_hydro,
                col_CH_hydro,
                col_bm,
                col_chp_gt,
                col_CH_nuclear,
                col_CH_wind,
                col_CH_biomass,
                col_CH_other,
                col_cross_border_import,       
                ]
            },
        'Electricity Total Production':{
            'column_headers':[
                'v_e_pv',
                'v_e_wp',
                'v_e_hydro',
                'v_e_bm',
                'v_e_chp_gt',
                ],
            'column_labels':[
                'PV Produktion',
                'Wind Produktion',
                'Lokal Wasser Produktion',
                'Biomasse Produktion',
                'Gaskombikraftwerk Produktion',
                ],
            'colors':[
                col_pv,
                col_wp,
                col_hydro,
                col_bm,
                col_chp_gt,
                ]
            },
        'Heat Profile Daily':{
            'column_headers':[
                'v_h_hp',
                'v_h_eh',
                'v_h_ob',
                'v_h_gb',
                'v_h_wb',
                'v_h_dh',
                'v_h_solar',
                'v_h_chp_gt',
                'v_h_other',
                'v_h_bm',
                'v_h_tes',
                'u_h_tes'
                ],
            'column_labels':[
                'Wärmepumpe',
                'Elektrische Heizung',
                'Ölheizung',
                'Gasheizung',
                'Holzofen',
                'Fernwärme',
                'Solarthermie',
                'Gaskombikraftwerk',
                'Andere',
                'Biomasse',
                'TES Entladen',
                'TES Laden'
                ],
            'colors':[
                col_heat_pump,
                col_electric_heater,
                col_oil_boiler,
                col_gas_boiler,
                col_wood_boiler,
                col_district_heating,
                col_solar_thermal,
                col_chp_gt,
                col_other,
                col_bm,
                col_tes_dchg,
                col_tes_chg
                ]
            },
        'Heat Profile Weekly':{
            'column_headers':[
                'v_h_hp',
                'v_h_eh',
                'v_h_ob',
                'v_h_gb',
                'v_h_wb',
                'v_h_dh',
                'v_h_solar',
                'v_h_chp_gt',
                'v_h_other',
                'v_h_bm',
                'v_h_tes',
                'u_h_tes'
                ],
            'column_labels':[
                'Wärmepumpe',
                'Elektrische Heizung',
                'Ölheizung',
                'Gasheizung',
                'Holzofen',
                'Fernwärme',
                'Solarthermie',
                'Gaskombikraftwerk',
                'Andere',
                'Biomasse',
                'TES Entladen',
                'TES Laden'
                ],
            'colors':[
                col_heat_pump,
                col_electric_heater,
                col_oil_boiler,
                col_gas_boiler,
                col_wood_boiler,
                col_district_heating,
                col_solar_thermal,
                col_chp_gt,
                col_other,
                col_bm,
                col_tes_dchg,
                col_tes_chg
                ]
            },
        'Heat Generation Total':{
            'column_headers':[
                'v_h_hp',
                'v_h_eh',
                'v_h_ob',
                'v_h_gb',
                'v_h_wb',
                'v_h_dh',
                'v_h_solar',
                'v_h_chp_gt',
                'v_h_other',
                'v_h_bm',
                'v_h_tes',
                'u_h_tes'
                ],
            'column_labels':[
                'Wärmepumpe',
                'Elektrische Heizung',
                'Ölheizung',
                'Gasheizung',
                'Holzofen',
                'Fernwärme',
                'Solarthermie',
                'Gaskombikraftwerk',
                'Andere',
                'Biomasse',
                'TES Entladen',
                'TES Laden'
                ],
            'colors':[
                col_heat_pump,
                col_electric_heater,
                col_oil_boiler,
                col_gas_boiler,
                col_wood_boiler,
                col_district_heating,
                col_solar_thermal,
                col_chp_gt,
                col_other,
                col_bm,
                col_tes_dchg,
                col_tes_chg
                ]
            },
        'PV Potential Total':{
            # 'column_headers':[
            #     'v_e_pv',
            #     'v_e_pv_pot',
            #     'v_e_pv_pot_fas'
            #     ],
            'column_headers':[
                'PV Consumed',
                'PV Dach Potenzial',
                'PV Fassade Potenzial'
                ],
            'colors':[
                col_bm,
                col_pv,
                col_pv
                ]
            },
        'Biomass Potential Total':{
            # 'column_headers':[
            #     's_wd',
            #     's_wd_rem',
            #     's_wet_bm',
            #     's_wet_bm_rem'
            #     ],
            'column_headers':[
                'Holz Potenzial',
                'Holz Übrig',
                'Nasse Biomasse Potenzial',
                'Nasse Biomasse Übrig',
                ],
            'colors':[
                col_wet_bm,
                col_wet_bm_exp,
                col_bm,
                col_bm_exp
                ]
            },
        'Wind Potential Total':{
            # 'column_headers':[
            #     'v_e_wp',
            #     'v_e_wp_pot'
            #     ],
            'column_headers':[
                'Wind Gebrauch',
                'Wind Potenzial'
                ],
            'colors':[
                col_wp,
                col_wp_exp
                ]
            }
        }
    return plot_dict

def hourly_array_to_daily(hourly_array):
    """
    Sum up hourly values to daily values in an numpy array.
    """
    x = hourly_array
    if x.size % 24 != 0:
        raise ValueError("Array length must be a multiple of 24.")
    daily_array = x.reshape(-1, 24).sum(axis=1)
    
    return np.array(daily_array)

def get_acronym(full_name):
    
    acronyms = {
        'heat_pump':'hp',
        'district_heating':'dh',
        'electric_heater':'eh'
        # TO BE EXTENDED AS NEEDED
        }
    
    return acronyms[full_name]

    
def add_missing_keys(df_scen, tes_sites_plotting_inf = {}):
    missing_keys = [
        'u_h_vs_hp',
        'u_h_vs_dh',
        'v_h_vs_hp',
        'v_h_vs_dh',
        'd_h_m',
        'u_h_tes',
        'u_h_tesdc',
        'v_h_tes',
        'v_h_tesdc',
        'q_h_tes',
        'q_h_tesdc',
        'l_u_h_tes',
        'l_u_h_tesdc',
        'l_v_h_tes',
        'l_v_h_tesdc',
        'l_q_h_tes',
        'l_q_h_tesdc',
        'v_h_chpgt',
        'v_h_chpgt_con',
        'v_h_chpgt_waste',
        'v_h_st',
        'v_h_st_con',
        'v_h_st_waste',
        'v_h_st_gtcp',
        'v_h_st_gtcp_con',
        'v_h_st_gtcp_waste',
        'v_h_st_wbsg',
        'v_h_st_wbsg_con',
        'v_h_st_wbsg_waste',
        'v_h_wte',
        'v_h_wte_con',
        'v_h_wte_waste',
        'v_h_hpcp',
        'v_h_hpcplt',
        'v_h_obcp',
        'v_h_ehcp',
        'v_h_wbcp',
        'v_h_wh',
        'v_h_dgt',
        'v_h_gbcp',
        'u_e_aguh',
        'm_h_dh',
        'v_e_pv',
        'v_e_pv_cons',
        'v_e_pv_exp',
        'v_e_pvrooftop',
        'v_e_pvrooftop_cons',
        'v_e_pvrooftop_exp',
        'v_e_pvalpine',
        'v_e_pvalpine_cons',
        'v_e_pvalpine_exp',
        'u_e_bes',
        'v_e_bes',
        'q_e_bes',
        'l_u_e_bes',
        'l_v_e_bes',
        'l_q_e_bes',
        'v_e_chpgt',
        'v_e_gtcp',
        'v_e_st',
        'v_e_st_gtcp',
        'v_e_st_wbsg',
        'v_e_wte',
        'u_e_hpcp',
        'u_e_ehcp',
        'u_e_hpcplt',
        'u_e_aguh',
        'u_e_wgu',
        'u_e_wguh',
        'u_e_hydp',
        'v_e_nat',
        'v_e_nat_pot',
        ]

    for k in tes_sites_plotting_inf.keys():
        for k2 in tes_sites_plotting_inf[k].keys():
            if k2 != 'color':
                for x in tes_sites_plotting_inf[k][k2]:
                    if x not in missing_keys:
                        missing_keys.append(x)

    for k in missing_keys:
        if k in df_scen.columns:
            pass
        else:
            df_scen[k] = 0

    return df_scen


def check_number(value, var_name, check_positive=False):
    """
    Raises a TypeError if value is not a numeric type.
    """
    if not isinstance(value, Number):
        raise TypeError(
            f"Expected a numeric value for {var_name}, got {type(value).__name__}."
        )
    
    if check_positive:
        if value <= 0:
            raise ValueError(
                f"Expected a positive value for {var_name}. "
                f"Selected value: {value}."
                )
    
    return value


def check_grid_inputs(scen_techs):
    """
    Check the inputs of the grid connection (grid_supply, grid_export).

    - Optimisation requires grid_supply (it provides the grid connection,
      i.e. the power line to the grid node). An error is raised if
      optimisation is enabled and grid_supply.deployment is False.
    - grid_export.kW_max is not used: the capacity of the grid connection is
      grid_supply.kW_max and limits import and export. A warning is printed
      if grid_export.kW_max is set (other than None or 'inf').
    - grid_export.tech_tariffs (own feed-in tariffs of technologies) is only
      used in optimisations. A warning is printed if it is set in a
      simulation. Its entries are checked by the GridExport technology.

    Parameters
    ----------
    scen_techs : dict
        Dictionary with the scenario inputs.

    Returns
    -------
    None
    """
    if (
            scen_techs['optimisation']['enabled']
            and not scen_techs['grid_supply']['deployment']
            ):
        raise ValueError(
            "grid_supply is required for optimisation (it provides the grid "
            "connection). Set grid_supply.deployment: True."
            )

    kW_max_export = scen_techs['grid_export'].get('kW_max')
    if kW_max_export is not None and kW_max_export != 'inf':
        warnings.warn(
            f"grid_export.kW_max ({kW_max_export}) is not used. The grid "
            "connection capacity is set by grid_supply.kW_max and limits "
            "import and export.",
            UserWarning,
            stacklevel=2,
            )

    tech_tariffs = scen_techs['grid_export'].get('tech_tariffs') or {}
    if len(tech_tariffs) > 0 and not scen_techs['optimisation']['enabled']:
        warnings.warn(
            "grid_export.tech_tariffs is only used in optimisations. In "
            "simulations, exported electricity is not remunerated (see "
            "doc/grid_export_tech_tariffs.md).",
            UserWarning,
            stacklevel=2,
            )


def check_pareto_inputs(optimisation_enabled, N_pareto):
    """
    Check the inputs for the computation of a pareto front
    (optimisation.pareto_monetary_co2 = True).

    Parameters
    ----------
    optimisation_enabled : bool
        Value of optimisation.enabled.
    N_pareto : int
        Number of points on the pareto front (optimisation.N_pareto).

    Returns
    -------
    n/a
    """
    if not optimisation_enabled:
        raise ValueError(
            "optimisation.pareto_monetary_co2 = True requires "
            "optimisation.enabled = True (the pareto front is computed with "
            "optimisations)."
            )

    # The first and the last point are the two single-objective optima:
    if isinstance(N_pareto, bool) or not isinstance(N_pareto, int) or N_pareto < 2:
        raise ValueError(
            "optimisation.N_pareto must be an integer of at least 2. "
            f"Selected value: {N_pareto!r}."
            )


def check_temperature_data_gaps(weather_file, years, allow_gaps=False):
    """
    Check the temperature data of the given years for gaps (NaN values).
    In hours without temperature data, the heat pump COP is set to a constant
    value (see dem_hp_cop_calculation.COP_TEMPERATURE_GAP).

    Years without any temperature data are not checked here (they raise an
    error in dem_demand).

    Parameters
    ----------
    weather_file : str
        Path of the feather file with the hourly temperatures (one column
        per year).
    years : list of int
        Years (columns) to be checked.
    allow_gaps : bool, optional
        If False (default), gaps raise an error. If True, a warning (in red)
        is shown instead (scen_techs['simulation']['allow_temperature_data_gaps']).

    Returns
    -------
    None.

    """
    df_temperature = pd.read_feather(weather_file)

    gaps = []
    for year in dict.fromkeys(years):
        if year not in df_temperature.columns:
            continue
        nan_hours = df_temperature[year].isna()
        if nan_hours.all() or not nan_hours.any():
            continue
        idx = np.flatnonzero(nan_hours.to_numpy())
        gaps.append(
            f"  - {year}: {len(idx)} hours without data "
            f"(between hours {idx[0]} and {idx[-1]})"
            )

    if len(gaps) == 0:
        return

    line = "!" * 79
    msg = (
        f"\n{line}\n"
        f"FAULTY TEMPERATURE DATA in {weather_file}:\n"
        + "\n".join(gaps) + "\n"
        )
    consequences = (
        "the heat pump COP is set to "
        f"{dem_hp_cop_calculation.COP_TEMPERATURE_GAP} in these hours and no "
        "space heating demand\n"
        "is assigned to them (it is moved to the other hours).\n"
        )

    if allow_gaps:
        warnings.warn(
            "\033[91m" + msg
            + "The model continues (allow_temperature_data_gaps: true), but\n"
            + consequences + line + "\033[0m",
            stacklevel=2,
            )
    else:
        raise ValueError(
            msg
            + "To run the model anyway, set "
            "simulation: allow_temperature_data_gaps: true\n"
            "Then " + consequences + line
            )
