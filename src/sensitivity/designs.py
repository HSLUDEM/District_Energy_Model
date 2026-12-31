# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Designs of a sensitivity study: the parameter combinations (cases) to be run.

morris   Morris screening: trajectories in which one parameter changes per
         step. Selection of well-spread trajectories (Campolongo et al. 2007).
sweeps   Parameter sweeps in four blocks:
           sweep        every parameter over its range, others at reference
           fine         selected parameters with more points
           conditional  a parameter over its range, while a second parameter is
                        held at its lowest and highest value
           grid         all combinations of two parameters
         A combination needed by several blocks is run once.

Each case is a dict:
    case        name, unique within the design
    group       'reference', 'variant', 'morris', 'sweep', 'fine', 'conditional' or 'grid'
    parameters  {parameter name: value}
    morris      (Morris only) trajectory, step, changed parameter, levels
    sweep       (sweeps only) swept parameter, condition or grid
    variant     (variants only) name of the entry in REFERENCE_VARIANTS
"""

import math
import random

MORRIS_DEFAULTS = {
    'trajectories': 15, # number of trajectories; runs = trajectories*(parameters + 1)
    'levels': 4,        # number of values per parameter (even number)
    'candidates': 100,  # random trajectories, from which the trajectories are selected
    'seed': 20260923,
    }
SWEEP_DEFAULTS = {
    'points': 7,                # values per parameter over its range
    'points_per_parameter': {}, # {parameter: points}, if different from 'points'
    'fine': [],                 # [parameter, ...]
    'fine_points': 13,
    'conditional': [],          # [(swept parameter, second parameter), ...]
    'conditional_points': 7,
    'grids': [],                # [(parameter 1, parameter 2), ...]
    'grid_points': 6,           # values per parameter
    }


def settings_with_defaults(settings, defaults, name):
    unknown = set(settings) - set(defaults)
    if unknown:
        raise ValueError(f"{name}: unknown setting(s) {sorted(unknown)}. Allowed: {sorted(defaults)}.")
    return {**defaults, **settings}

def combination(parameters):
    """Hashable identifier of a parameter combination."""
    return tuple(sorted((name, round(float(v), 10)) for name, v in parameters.items()))

def _references(reference, variants):
    cases = [{'case': 'reference', 'group': 'reference', 'parameters': dict(reference)}]
    for name in variants:
        cases.append({'case': 'reference_' + name, 'group': 'variant',
                      'parameters': dict(reference), 'variant': name})
    return cases


# =============================================================================
# Morris screening
# =============================================================================

def morris_trajectories(names, trajectories, levels, candidates, seed):
    """
    Select trajectories for the Morris screening.

    Random trajectories are generated on a grid with the given number of
    levels per parameter; each step moves one parameter by levels/2 levels.
    From these candidates, the trajectories are selected step by step: first
    the pair with the largest distance, then always the candidate with the
    largest sum of distances to the selected ones. The selection of n
    trajectories is therefore the beginning of the selection of n+1.

    Returns
    -------
    list of trajectories; a trajectory is a list of (levels of all parameters,
    changed parameter), starting with the base point (changed parameter: None).
    """
    if levels < 2 or levels % 2:
        raise ValueError("MORRIS: 'levels' must be an even number >= 2.")
    if not 1 <= trajectories <= candidates:
        raise ValueError("MORRIS: 1 <= 'trajectories' <= 'candidates' is required.")
    k, jump = len(names), levels//2
    rng = random.Random(seed)
    pool = []
    for _ in range(candidates):
        base = [rng.randrange(levels - jump) for _ in range(k)]
        up = [rng.random() < 0.5 for _ in range(k)]
        point = [b if u else b + jump for b, u in zip(base, up)]
        order = list(range(k))
        rng.shuffle(order)
        steps = [(list(point), None)]
        for i in order:
            point[i] += jump if up[i] else -jump
            steps.append((list(point), names[i]))
        pool.append(steps)

    n = len(pool)
    distance = [[0.0]*n for _ in range(n)]
    for a in range(n):
        for b in range(a + 1, n):
            distance[a][b] = distance[b][a] = sum(
                math.dist(x, y) for x, _ in pool[a] for y, _ in pool[b])
    if n == 1:
        chosen = [0]
    else:
        chosen = list(max(((a, b) for a in range(n) for b in range(a + 1, n)),
                          key=lambda pair: distance[pair[0]][pair[1]]))
    while len(chosen) < trajectories:
        chosen.append(max((c for c in range(n) if c not in chosen),
                          key=lambda c: sum(distance[c][s] for s in chosen)))
    return [pool[c] for c in chosen[:trajectories]]

def morris_cases(definitions, reference, settings, variants=()):
    """Cases of the Morris screening: reference, variants and trajectories."""
    s = settings_with_defaults(settings, MORRIS_DEFAULTS, 'MORRIS')
    names = list(definitions)
    cases = _references(reference, variants)
    for t, steps in enumerate(morris_trajectories(names, **s), 1):
        for i, (levels, changed) in enumerate(steps):
            values = {}
            for name, level in zip(names, levels):
                p = definitions[name]
                values[name] = round(p.low + (p.high - p.low)*level/(s['levels'] - 1), 10)
            cases.append({
                'case': f't{t:02d}_s{i:02d}', 'group': 'morris', 'parameters': values,
                'morris': {'trajectory': t, 'step': i, 'changed': changed,
                           'levels': dict(zip(names, levels)), 'n_levels': s['levels']}})
    return cases


# =============================================================================
# Parameter sweeps
# =============================================================================

def sweep_values(parameter, points):
    if points < 2:
        raise ValueError("SWEEPS: every sweep needs at least 2 points.")
    return [round(parameter.low + (parameter.high - parameter.low)*i/(points - 1), 10)
            for i in range(points)]

def sweep_cases(definitions, reference, settings, variants=()):
    """Cases of the parameter sweeps: reference, variants and blocks 1 to 4."""
    s = settings_with_defaults(settings, SWEEP_DEFAULTS, 'SWEEPS')
    pairs = [tuple(p) for p in s['conditional']] + [tuple(p) for p in s['grids']]
    if any(len(p) != 2 or p[0] == p[1] for p in pairs):
        raise ValueError("SWEEPS: 'conditional' and 'grids' need pairs of two different parameters.")
    used = [*s['points_per_parameter'], *s['fine'], *(name for p in pairs for name in p)]
    unknown = sorted(set(used) - set(definitions))
    if unknown:
        raise ValueError(f"SWEEPS: not in PARAMETERS: {', '.join(unknown)}.")

    cases = _references(reference, variants)
    seen = {combination(reference)}

    def tag(name, number):
        return f'{name}_{number:.6g}'

    def add(case, group, meta, values):
        parameters = {**reference, **values}
        if combination(parameters) not in seen:
            seen.add(combination(parameters))
            cases.append({'case': case, 'group': group, 'parameters': parameters, 'sweep': meta})

    for name, p in definitions.items():
        for v in sweep_values(p, s['points_per_parameter'].get(name, s['points'])):
            add('sw_' + tag(name, v), 'sweep', {'parameter': name}, {name: v})
    for name in s['fine']:
        for v in sweep_values(definitions[name], s['fine_points']):
            add('sw_' + tag(name, v), 'fine', {'parameter': name}, {name: v})
    for name, second in s['conditional']:
        for role in ('low', 'high'):
            bound = getattr(definitions[second], role)
            for v in sweep_values(definitions[name], s['conditional_points']):
                add(f'cond_{tag(name, v)}__{tag(second, bound)}', 'conditional',
                    {'parameter': name, 'condition': {second: bound}, 'role': role},
                    {name: v, second: bound})
    for name_x, name_y in s['grids']:
        xs = sweep_values(definitions[name_x], s['grid_points'])
        ys = sweep_values(definitions[name_y], s['grid_points'])
        for x in xs:
            for y in ys:
                # All values of the axes are stored, because points shared
                # with other blocks are not repeated in this block:
                add(f'grid_{tag(name_x, x)}__{tag(name_y, y)}', 'grid',
                    {'grid': [name_x, name_y], 'grid_values': [xs, ys]}, {name_x: x, name_y: y})
    return cases
