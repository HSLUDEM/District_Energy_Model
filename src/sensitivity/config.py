# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Read and check the config file of a sensitivity study.

The config file is a Python file with the settings below as variables (see
sensitivity_config_default.py for a commented example). Variables with other
names are ignored, so that the config file can use its own constants.
"""

import importlib.util
import sys
from pathlib import Path

from sensitivity import designs
from sensitivity.outputs import select_outputs
from sensitivity.parameters import ParameterSet, deep_update, full_configuration

REQUIRED = object()

SETTINGS = {
    # Study:
    'ROOT_DIR': REQUIRED,        # directory containing the 'data' folder
    'STUDY_DIR': REQUIRED,       # results of the study (relative to ROOT_DIR)
    'MUNICIPALITIES': REQUIRED,  # {name: BFS number}
    'PARAMETERS': REQUIRED,      # {name: factor(...) or value(...)}
    'OUTPUTS': REQUIRED,         # [name or output, ...]
    # DEM input:
    'CONFIG_DICT': {},           # input deviating from input_files/inputs.py
    'CONFIG_FILES_DIR': '',      # directory with YAML config files (applied before CONFIG_DICT)
    'MASTER_DATA_SUFFIX': '',
    'HIST_DATA_YEAR': 2016,
    'CURRENT_YEAR': 2026,
    # Designs:
    'MORRIS': {},
    'SWEEPS': {},
    'REFERENCE_VARIANTS': {},    # {name: input deviating from the reference}
    'MAX_RUNS': 1000,            # per design (all municipalities)
    # Execution:
    'N_PARALLEL_RUNS': 10,
    'THREADS_PER_RUN': 8,
    'RAM_LIMIT_PERCENT': 85.0,   # system-wide physical RAM
    'RUN_TIMEOUT_MIN': 610.0,    # whole run (the solver time limit is a DEM input)
    'MAX_UNMET_DEMAND_KWH': 0.1, # per year; runs above are treated as failed
    'SAVE_DEM_OUTPUT': False,    # also save the standard output files of DEM
    }


class Study:
    """Settings of a study (attributes: names in SETTINGS in lower case)."""

    def __init__(self, settings, config_file):
        self.config_file = Path(config_file)
        for name, default in SETTINGS.items():
            item = settings.get(name, default)
            if item is REQUIRED:
                raise ValueError(f"{self.config_file.name}: {name} is missing.")
            setattr(self, name.lower(), item)

        base = self.config_file.parent
        self.root_dir = (base/self.root_dir).resolve()
        self.study_dir = (self.root_dir/self.study_dir).resolve()
        if self.config_files_dir:
            self.config_files_dir = str((base/self.config_files_dir).resolve())
        if not (self.root_dir/'data').is_dir():
            raise FileNotFoundError(f"ROOT_DIR must contain the folder 'data': {self.root_dir}")
        if not self.municipalities:
            raise ValueError("MUNICIPALITIES is empty.")
        for name in ('n_parallel_runs', 'threads_per_run'):
            if getattr(self, name) < 1:
                raise ValueError(f"{name.upper()} must be at least 1.")
        if not 0 < self.ram_limit_percent <= 100:
            raise ValueError("RAM_LIMIT_PERCENT must be between 0 and 100.")

        self.outputs = select_outputs(self.outputs)
        self.dem_config = self._dem_config()
        self.parameter_set = ParameterSet(self.parameters, self.dem_config)
        for name, update in self.reference_variants.items():
            full_configuration(deep_update(self.config_dict, update), self.config_files_dir) # checks the keys

    def _dem_config(self):
        config = full_configuration(self.config_dict, self.config_files_dir)
        if not config['optimisation']['enabled'] or config['optimisation']['pareto_monetary_co2']:
            raise ValueError("A sensitivity study requires a single optimisation: optimisation.enabled: True, "
                             "optimisation.pareto_monetary_co2: False.")
        config['simulation']['generate_plots'] = False
        config['simulation']['save_results'] = bool(self.save_dem_output)
        return config

    def cases(self, design):
        """Cases of a design ('morris' or 'sweeps'), see designs.py."""
        build = {'morris': designs.morris_cases, 'sweeps': designs.sweep_cases}[design]
        settings = {'morris': self.morris, 'sweeps': self.sweeps}[design]
        return build(self.parameters, self.parameter_set.reference, settings, tuple(self.reference_variants))

    def run_input(self, case, bfs, solver_threads):
        """
        Complete input of one run.

        Returns
        -------
        config : dict
            Complete DEM configuration.
        special : dict
            Changes that are not part of the DEM configuration (see worker.py).
        """
        config, special = self.parameter_set.configuration(case['parameters'])
        if 'variant' in case:
            config = deep_update(config, self.reference_variants[case['variant']])
        config['simulation']['district_number'] = bfs
        config['optimisation']['solver_option_Threads'] = solver_threads
        return config, special


def load_study(config_file):
    """Read a config file and return the Study."""
    path = Path(config_file).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    # The config file can import modules from its own directory:
    if str(path.parent) not in sys.path:
        sys.path.append(str(path.parent))
    spec = importlib.util.spec_from_file_location('sensitivity_study_config', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return Study(vars(module), path)
