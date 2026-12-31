# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Parameters of a sensitivity study: how a parameter value changes the DEM input.

A parameter is defined in the config file of the study with factor() or
value():

    factor(<input>, ..., low=, high=)   the base values of the inputs are
                                        multiplied by the parameter value
    value(<input>, ..., low=, high=)    the inputs are set to the parameter value

<input> is the position of the input in the DEM configuration (scen_techs in
input_files/inputs.py), written with dots, e.g. 'bes.capex'. Wildcards:

    *     any characters within one level: 'heat_pump.quality_factor_*'
    **    any number of levels:            '**.interest_rate'

All inputs matching a parameter are changed together. Lists are changed
element by element. Two parameters need more than a change of the
configuration and have their own names:

    IMPORT_CO2_INTENSITY   CO2 intensity of the grid import (grid_supply),
                           constant or hourly file; factor() only
    SPACE_HEATING_DEMAND   space heating demand of all buildings before and
                           after renovation (domestic hot water unchanged);
                           factor() only
"""

import copy
import fnmatch
import math
from dataclasses import dataclass

IMPORT_CO2_INTENSITY = 'special:import_co2_intensity'
SPACE_HEATING_DEMAND = 'special:space_heating_demand'
SPECIAL_INPUTS = (IMPORT_CO2_INTENSITY, SPACE_HEATING_DEMAND)

# Optional inputs that are not in the DEM configuration unless set by the user:
# {position of the dict containing the entries: {key: value used by DEM if missing}}
OPTIONAL_INPUTS = {
    ('grid_export', 'tech_tariffs'): {'tariff_factor': 1.0},
    ('national_generation', 'generators'): {'cost_CHFpkWh': 'grid_tariff'},
    }

# National generators with this cost follow the grid_supply tariff. They change
# together with it, so a factor must not be applied a second time:
GRID_TARIFF = 'grid_tariff'


@dataclass(frozen=True)
class Parameter:
    kind: str           # 'factor' or 'value'
    inputs: tuple       # positions in the DEM configuration or special inputs
    low: float
    high: float
    reference: float    # None: value in the DEM configuration (only kind 'value')
    label: str
    unit: str


def _parameter(kind, inputs, low, high, reference, label, unit):
    if not inputs or not all(isinstance(i, str) and i for i in inputs):
        raise ValueError(f"{kind}(): at least one input is required, e.g. 'bes.capex'.")
    for number in (low, high) + (() if reference is None else (reference,)):
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            raise ValueError(f"{kind}({inputs[0]!r}): low, high and reference must be finite numbers.")
    if not 0 <= low < high:
        raise ValueError(f"{kind}({inputs[0]!r}): 0 <= low < high is required. Selected: {low}, {high}.")
    return Parameter(
        kind=kind, inputs=tuple(inputs), low=float(low), high=float(high),
        reference=None if reference is None else float(reference),
        label=label or inputs[0], unit=unit
        )

def factor(*inputs, low, high, reference=1.0, label='', unit='× base value'):
    """Parameter that scales the base values of the inputs."""
    return _parameter('factor', inputs, low, high, reference, label, unit)

def value(*inputs, low, high, reference=None, label='', unit=''):
    """
    Parameter that sets the inputs to a value. Default reference: the value in
    the DEM configuration (must be the same for all inputs of the parameter).
    """
    special = [i for i in inputs if i in SPECIAL_INPUTS]
    if special:
        raise ValueError(f"{special[0]} can only be used with factor().")
    return _parameter('value', inputs, low, high, reference, label, unit)


# =============================================================================
# DEM configuration
# =============================================================================

def deep_update(base, update):
    """Return a copy of the nested dict base, updated with the nested dict update."""
    result = copy.deepcopy(base)
    for key, item in update.items():
        if isinstance(item, dict) and isinstance(result.get(key), dict):
            result[key] = deep_update(result[key], item)
        else:
            result[key] = copy.deepcopy(item)
    return result

def full_configuration(config_dict, config_files_dir=''):
    """
    Return the complete DEM configuration: default input (inputs.py), updated
    with the YAML files in config_files_dir (if given) and with config_dict.
    """
    from district_energy_model import dem_helper
    from district_energy_model.input_files import inputs
    config = copy.deepcopy(inputs.scen_techs)
    if config_files_dir:
        config = dem_helper.update_scen_techs_from_yaml(config_files_dir, config)
    return dem_helper.update_scen_techs_from_config(config, config_dict)

def _with_optional_inputs(config):
    """Copy of config, in which optional inputs are set to the value used by DEM."""
    config = copy.deepcopy(config)
    for position, defaults in OPTIONAL_INPUTS.items():
        node = config
        for key in position:
            node = node.get(key, {})
        for entry in node.values():
            if isinstance(entry, dict):
                for key, default in defaults.items():
                    entry.setdefault(key, default)
    return config

def _find(node, levels, position=()):
    """Yield (position, value) of all inputs matching the levels of a pattern."""
    first, rest = levels[0], levels[1:]
    if first == '**':
        yield from _find(node, rest, position)
        for key, item in node.items():
            if isinstance(item, dict):
                yield from _find(item, levels, position + (key,))
        return
    for key, item in node.items():
        if not fnmatch.fnmatchcase(str(key), first):
            continue
        if not rest:
            yield position + (key,), item
        elif isinstance(item, dict):
            yield from _find(item, rest, position + (key,))

def _is_number(item):
    return isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item)

def _set(nested, position, item):
    for key in position[:-1]:
        nested = nested.setdefault(key, {})
    nested[position[-1]] = item


# =============================================================================
# Parameters of a study in a given DEM configuration
# =============================================================================

class ParameterSet:
    """
    Parameters of a study, resolved in the complete DEM configuration of the
    study.

    Attributes
    ----------
    definitions : dict
        {name: Parameter}
    reference : dict
        {name: reference value}
    changed_inputs : dict
        {name: list of (position, base value)}; empty list for special inputs.
    notes : list of str
        Points the user should check.
    """

    def __init__(self, definitions, config):
        if not definitions:
            raise ValueError("PARAMETERS is empty.")
        self.definitions = dict(definitions)
        self.config = config
        self.changed_inputs = {}
        self.reference = {}
        self.notes = []

        used = {}
        for name, parameter in self.definitions.items():
            if not name.replace('_', '').isalnum():
                raise ValueError(f"Parameter name {name!r}: use letters, digits and _ only.")
            self.changed_inputs[name] = self._resolve(name, parameter)
            keys = [position for position, _ in self.changed_inputs[name]]
            keys += [i for i in parameter.inputs if i in SPECIAL_INPUTS]
            for key in keys:
                if key in used:
                    raise ValueError(
                        f"Parameters {used[key]!r} and {name!r} change the same input: "
                        f"{key if isinstance(key, str) else '.'.join(map(str, key))}.")
                used[key] = name
            self.reference[name] = self._reference(name, parameter)
            if not parameter.low <= self.reference[name] <= parameter.high:
                self.notes.append(
                    f"{name}: reference value {self.reference[name]:g} is outside the range "
                    f"{parameter.low:g} to {parameter.high:g}.")

    def _resolve(self, name, parameter):
        config = _with_optional_inputs(self.config)
        found = []
        for pattern in parameter.inputs:
            if pattern in SPECIAL_INPUTS:
                if pattern == IMPORT_CO2_INTENSITY:
                    self._check_import_co2_intensity(name)
                continue
            matches = list(_find(config, pattern.split('.')))
            if not matches:
                raise ValueError(f"Parameter {name!r}: no input {pattern!r} in the DEM configuration.")
            found += [m for m in matches if m[0] not in [f[0] for f in found]]

        entries = []
        for position, base in found:
            if parameter.kind == 'factor' and base == GRID_TARIFF:
                continue # follows the grid_supply tariff
            numbers = base if isinstance(base, list) else [base]
            if not numbers or not all(_is_number(n) for n in numbers):
                raise ValueError(
                    f"Parameter {name!r}: input {'.'.join(map(str, position))} is not a number "
                    f"(or list of numbers), but {base!r}.")
            entries.append((position, base))

        # A parameter without any effect would waste a large number of runs:
        if found and not any(i in SPECIAL_INPUTS for i in parameter.inputs):
            if not entries:
                raise ValueError(
                    f"Parameter {name!r} has no effect: all inputs follow the grid_supply tariff "
                    "(add 'grid_supply.tariff_factor').")
            if all(self.config[p[0]].get('deployment') is False for p, _ in entries):
                raise ValueError(
                    f"Parameter {name!r} has no effect: {', '.join(sorted({p[0] for p, _ in entries}))} "
                    "not deployed.")
            if parameter.kind == 'factor' and not any(
                    n != 0 for _, b in entries for n in (b if isinstance(b, list) else [b])):
                raise ValueError(f"Parameter {name!r} has no effect: a factor is applied to 0. Use value().")
        return entries

    def _check_import_co2_intensity(self, name):
        grid = self.config['grid_supply']
        if grid['co2_intensity_mode'] == 'const' and grid['constant_co2_intensity'] == 0:
            raise ValueError(f"Parameter {name!r} has no effect: grid_supply.constant_co2_intensity is 0.")

    def _reference(self, name, parameter):
        if parameter.reference is not None:
            return parameter.reference
        numbers = {float(n) for _, b in self.changed_inputs[name]
                   for n in (b if isinstance(b, list) else [b])}
        if len(numbers) > 1:
            raise ValueError(
                f"Parameter {name!r}: the inputs have different values in the DEM configuration "
                f"({', '.join(f'{n:g}' for n in sorted(numbers))}). Set reference=... in value().")
        return numbers.pop()

    def configuration(self, values):
        """
        DEM configuration for the given parameter values.

        Parameters
        ----------
        values : dict
            {parameter name: value} of all parameters.

        Returns
        -------
        config : dict
            Complete DEM configuration.
        special : dict
            {special input: factor}, applied by the worker (see worker.py).
        """
        changes, special = {}, {}
        for name, parameter in self.definitions.items():
            number = float(values[name])
            for position, base in self.changed_inputs[name]:
                if parameter.kind == 'factor':
                    item = [b*number for b in base] if isinstance(base, list) else base*number
                else:
                    item = [number]*len(base) if isinstance(base, list) else number
                _set(changes, position, item)
            for pattern in parameter.inputs:
                if pattern == IMPORT_CO2_INTENSITY and self.config['grid_supply']['co2_intensity_mode'] == 'const':
                    _set(changes, ('grid_supply', 'constant_co2_intensity'),
                         self.config['grid_supply']['constant_co2_intensity']*number)
                elif pattern in SPECIAL_INPUTS:
                    special[pattern] = number
        return deep_update(self.config, changes), special

    def describe(self):
        """Lines describing the parameters and the inputs they change."""
        lines = []
        for name, parameter in self.definitions.items():
            lines.append(f"{name}: {parameter.label}, {parameter.low:g} to {parameter.high:g} "
                         f"{parameter.unit} (reference {self.reference[name]:g})".replace('  ', ' '))
            entries = self.changed_inputs[name]
            for position, base in entries[:4]:
                lines.append(f"    {'.'.join(map(str, position))} (base value: {base})")
            if len(entries) > 4:
                lines.append(f"    ... and {len(entries) - 4} further inputs")
            lines += [f"    {i.split(':')[1]}" for i in parameter.inputs if i in SPECIAL_INPUTS]
        return lines
