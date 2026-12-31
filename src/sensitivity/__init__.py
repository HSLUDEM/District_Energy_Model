# -*- coding: utf-8 -*-
"""
Sensitivity analysis with DEM: Morris screening and parameter sweeps.

Generic package without reference to a specific study. A study is defined in a
config file (see sensitivity_config_default.py and sensitivity_config_OREES.py)
and started with run_sensitivity.py. Documentation: doc/sensitivity_analysis.pdf

    config.py            read and check the config file of a study
    parameters.py        how the value of a parameter changes the DEM input
    designs.py           parameter combinations (Morris trajectories, sweeps)
    runner.py            run the combinations in parallel; resume; RAM limit
    worker.py            one DEM run in its own process
    outputs.py           outputs evaluated in the analysis
    analysis_common.py   read the runs of a study; chart style
    analysis_morris.py   Morris indices and charts
    analysis_sweeps.py   sweep curves, tornado charts and 2D grids
"""
