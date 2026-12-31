# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Analysis of the Morris screening. Files in <STUDY_DIR>/morris/analysis/:
    key_outputs.csv              parameters and outputs of every run
    morris_indices.csv           mu*, mu, sigma and the 95 % bootstrap interval
                                 of mu* per municipality, output and parameter
    morris_<municipality>.html   mu*-sigma charts, one panel per output
    morris_overview.html         relative importance (mu*/largest mu*)

Parameter values are normalised to 0..1 over their range. mu* is therefore the
mean absolute change of an output, extrapolated to the whole range of the
parameter, in the unit of the output. A large sigma compared with mu* means
that the effect is non-linear or depends on other parameters.

The analysis can be made before all runs are completed: an elementary effect
is used if both of its runs are completed.
"""

from collections import defaultdict

import numpy as np
import pandas as pd

from sensitivity.analysis_common import (
    INK_SECONDARY, MUTED, SEQUENTIAL, SERIES, SURFACE,
    analysis_dir, file_name, load_runs, style, update_axes, write_page, write_table)

BOOTSTRAP_SAMPLES = 1000
PANEL_COLUMNS = 3
PANEL_SIZE = (380, 280) # approximate size of a panel [px], used to place the labels
LABEL_MIN_RELATIVE = 0.1 # labels: only parameters with at least this share of the largest mu*


def elementary_effects(runs, outputs):
    """Yield (municipality, parameter, output, effect) for each step with two completed runs."""
    morris = runs[runs['morris'].notna()].copy()
    morris['trajectory'] = [m['trajectory'] for m in morris['morris']]
    morris['step'] = [m['step'] for m in morris['morris']]
    for (municipality, _), trajectory in morris.sort_values('step').groupby(
            ['municipality', 'trajectory'], sort=True):
        records = trajectory.to_dict('records')
        for previous, current in zip(records, records[1:]):
            if current['step'] != previous['step'] + 1:
                continue
            meta = current['morris']
            name = meta['changed']
            dx = (meta['levels'][name] - previous['morris']['levels'][name])/(meta['n_levels'] - 1)
            for output in outputs:
                y0, y1 = previous[output], current[output]
                if np.isfinite(y0) and np.isfinite(y1):
                    yield municipality, name, output, (y1 - y0)/dx

def morris_indices(runs, names, outputs):
    """
    Morris indices of all municipalities, outputs and parameters.

    Parameters
    ----------
    runs : pandas dataframe
        See analysis_common.load_runs().
    names : list
        Names of the parameters.
    outputs : list
        Names of the outputs.

    Returns
    -------
    pandas dataframe
    """
    effects = defaultdict(list)
    for municipality, name, output, effect in elementary_effects(runs, outputs):
        effects[(municipality, output, name)].append(effect)
    rng = np.random.default_rng(0)
    rows = []
    for municipality in runs['municipality'].unique():
        for output in outputs:
            for name in names:
                ee = np.array(effects.get((municipality, output, name), []), dtype=float)
                row = {'municipality': municipality, 'output': output, 'parameter': name,
                       'n_effects': len(ee), 'mu': np.nan, 'mu_star': np.nan, 'sigma': np.nan,
                       'mu_star_ci_low': np.nan, 'mu_star_ci_high': np.nan}
                if len(ee):
                    samples = np.abs(rng.choice(ee, size=(BOOTSTRAP_SAMPLES, len(ee)))).mean(axis=1)
                    row.update(mu=ee.mean(), mu_star=np.abs(ee).mean(),
                               sigma=ee.std(ddof=1) if len(ee) > 1 else np.nan,
                               mu_star_ci_low=np.percentile(samples, 2.5),
                               mu_star_ci_high=np.percentile(samples, 97.5))
                rows.append(row)
    table = pd.DataFrame(rows)
    group = table.groupby(['municipality', 'output'])['mu_star']
    top = group.transform('max')
    table['mu_star_relative'] = np.where(top > 0, table['mu_star']/top, 0.0)
    table.loc[table['mu_star'].isna(), 'mu_star_relative'] = np.nan
    table['rank'] = group.rank(ascending=False, method='min')
    return table


def place_labels(names, x, y, relative, extent):
    """
    Labels of the points of a panel and their positions. The most influential
    parameters are labelled first; a label that would cover another label is
    left out (all parameters are named in the tooltips).
    """
    width, height = PANEL_SIZE
    texts, positions, placed = ['']*len(names), ['top center']*len(names), []
    for i in sorted(range(len(names)), key=lambda i: -relative[i]):
        if relative[i] < LABEL_MIN_RELATIVE:
            break
        w, px, py = 6*len(names[i]), x[i]/extent*width, y[i]/extent*height
        for position, left, bottom in (
                ('top center', px - w/2, py + 6), ('top left', px - w, py + 6), ('top right', px, py + 6),
                ('middle right', px + 8, py - 7), ('middle left', px - w - 8, py - 7)):
            box = (left, bottom, left + w, bottom + 14)
            free = all(box[2] < b[0] or b[2] < box[0] or box[3] < b[1] or b[3] < box[1] for b in placed)
            if free and box[0] > -20 and box[2] < width + 20:
                texts[i], positions[i] = names[i], position
                placed.append(box)
                break
    return texts, positions

def municipality_figure(table, municipality, titles, labels):
    """mu*-sigma chart with one panel per output."""
    from plotly.subplots import make_subplots
    import plotly.graph_objects as go
    n_rows = -(-len(titles)//PANEL_COLUMNS)
    height = 130 + 350*n_rows
    fig = make_subplots(rows=n_rows, cols=PANEL_COLUMNS, subplot_titles=list(titles.values()),
                        horizontal_spacing=0.08, vertical_spacing=90/height)
    for i, output in enumerate(titles):
        data = table[(table['municipality'] == municipality) & (table['output'] == output)
                     & table['mu_star'].notna()]
        row, col = i//PANEL_COLUMNS + 1, i % PANEL_COLUMNS + 1
        if data.empty:
            continue
        names = [labels[p] for p in data['parameter']]
        sigma = data['sigma'].fillna(0.0)
        # The same range on both axes keeps the line sigma = mu* at 45 degrees:
        extent = 1.3*float(max(data['mu_star_ci_high'].max(), data['mu_star'].max(), sigma.max()))
        extent = extent if extent > 0 else 1.0
        shown, positions = place_labels(names, data['mu_star'].tolist(), sigma.tolist(),
                                        data['mu_star_relative'].tolist(), extent)
        fig.add_trace(go.Scatter(x=[0, extent], y=[0, extent], mode='lines', hoverinfo='skip',
                                 line=dict(color=MUTED, width=1, dash='dot')), row=row, col=col)
        fig.add_trace(go.Scatter(
            x=data['mu_star'], y=sigma, mode='markers+text', text=shown, cliponaxis=False,
            textposition=positions, textfont=dict(color=INK_SECONDARY, size=11),
            marker=dict(size=10, color=SERIES, line=dict(color=SURFACE, width=2)),
            error_x=dict(type='data', symmetric=False, color=MUTED, thickness=1, width=0,
                         array=data['mu_star_ci_high'] - data['mu_star'],
                         arrayminus=data['mu_star'] - data['mu_star_ci_low']),
            customdata=list(zip(names, data['n_effects'], data['mu'], data['rank'])),
            hovertemplate=('<b>%{customdata[0]}</b><br>μ* = %{x:,.4g}<br>σ = %{y:,.4g}'
                           '<br>μ = %{customdata[2]:,.4g}<br>rank %{customdata[3]:.0f}'
                           '<br>effects used: %{customdata[1]}<extra></extra>')), row=row, col=col)
        update_axes(fig, 'x', title_text='μ* (mean absolute effect)', range=[0, extent], row=row, col=col)
        update_axes(fig, 'y', title_text='σ (spread of effects)', range=[0, extent], row=row, col=col)
    style(fig, None, height)
    fig.update_layout(margin=dict(t=50))
    return fig

def overview_figure(table, municipality, titles, labels):
    """Heatmap of mu* relative to the largest mu* of each output."""
    import plotly.graph_objects as go
    data = table[table['municipality'] == municipality]
    relative = data.pivot(index='parameter', columns='output', values='mu_star_relative')
    relative = relative.reindex(index=list(labels), columns=list(titles))
    details = {c: data.pivot(index='parameter', columns='output', values=c).reindex_like(relative).to_numpy()
               for c in ('mu_star', 'mu')}
    fig = go.Figure(go.Heatmap(
        z=relative.to_numpy(), x=[t.split(' [')[0] for t in titles.values()], y=list(labels.values()),
        zmin=0, zmax=1, colorscale=SEQUENTIAL, xgap=2, ygap=2,
        colorbar=dict(title=dict(text='μ* / max μ*', font=dict(color=INK_SECONDARY)),
                      tickfont=dict(color=INK_SECONDARY)),
        customdata=np.dstack([details['mu_star'], details['mu']]),
        hovertemplate=('<b>%{y}</b> → %{x}<br>relative μ* = %{z:.2f}<br>μ* = %{customdata[0]:,.4g}'
                       '<br>μ = %{customdata[1]:,.4g}<extra></extra>')))
    style(fig, None, 200 + 28*len(labels))
    fig.update_layout(margin=dict(t=20))
    update_axes(fig, 'x', showgrid=False, tickangle=-40, automargin=True)
    update_axes(fig, 'y', showgrid=False, autorange='reversed', automargin=True)
    return fig


def analyse(study):
    """Write the tables and charts of the Morris screening. Returns False if there are no runs."""
    manifest, runs = load_runs(study, 'morris')
    if manifest is None:
        return False
    names = list(manifest['parameters'])
    labels = {n: manifest['parameters'][n]['label'] for n in names}
    titles = {n: output.title for n, output in study.outputs.items()}
    folder = analysis_dir(study, 'morris')

    write_table(runs.drop(columns=['morris', 'sweep']), folder/'key_outputs.csv')
    table = morris_indices(runs, names, list(titles))
    write_table(table, folder/'morris_indices.csv')

    municipalities = list(runs['municipality'].unique())
    for municipality in municipalities:
        write_page(
            folder/f'morris_{file_name(municipality)}.html', f'Morris screening – {municipality}',
            'μ*: mean absolute effect of a parameter on the output, for a change over its whole range. '
            'σ: spread of the effects (non-linearity, interactions). Dotted line: σ = μ*. Horizontal bars: '
            '95 % bootstrap interval of μ*. Labels: parameters with at least 10 % of the largest μ*, where there '
            'is space. All parameters and values are shown in the tooltips and in morris_indices.csv.',
            [('', [municipality_figure(table, municipality, titles, labels)])])
        print(f"\n{municipality}: three most influential parameters (μ*)")
        for output, title in titles.items():
            data = table[(table['municipality'] == municipality) & (table['output'] == output)]
            data = data[data['mu_star'] > 0].sort_values('mu_star', ascending=False).head(3)
            ranking = ', '.join(f'{labels[p]} ({m:.3g})' for p, m in zip(data['parameter'], data['mu_star']))
            print(f"  {title}: {ranking or 'no effect'}")
    write_page(
        folder/'morris_overview.html', 'Morris screening – relative importance of the parameters',
        'μ* of each parameter relative to the largest μ* of the output in the municipality '
        '(1 = most influential parameter for this output). Absolute values: morris_indices.csv.',
        [(m, [overview_figure(table, m, titles, labels)]) for m in municipalities])
    print(f"\nTables and charts: {folder}")
    return True
