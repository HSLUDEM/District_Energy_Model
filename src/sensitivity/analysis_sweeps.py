# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Analysis of the parameter sweeps. Files in <STUDY_DIR>/sweeps/analysis/:
    key_outputs.csv              parameters and outputs of every run
    sweep_curves.csv             output against parameter for every sweep
    tornado.csv                  range of each output over each parameter
    sweeps_<municipality>.html   per output: tornado chart, one panel per
                                 parameter, 2D grids

A curve consists of all completed runs in which only the swept parameter
differs from the reference (or from the reference with the condition of a
conditional sweep). Points of different blocks and of later extensions are
therefore combined. The analysis can be made before all runs are completed.
"""

import numpy as np
import pandas as pd

from sensitivity.analysis_common import (
    INK, INK_SECONDARY, MUTED, SEQUENTIAL, SERIES, SURFACE,
    analysis_dir, file_name, load_runs, style, update_axes, write_page, write_table)

ROLE_COLOURS = {'reference': SERIES, 'low': '#eb6834', 'high': '#1baf7a'}
PANEL_COLUMNS = 4


def curve(runs, parameter, base, output):
    """Completed runs in which only the parameter differs from base, sorted by the parameter."""
    selected = runs[output].notna() & (runs['group'] != 'variant')
    for other, number in base.items():
        if other != parameter:
            selected &= np.isclose(runs[other].astype(float), number, rtol=0, atol=1e-9)
    return runs[selected].sort_values(parameter)

def conditions(runs):
    """{(swept parameter, second parameter, value of the second parameter): 'low' or 'high'}"""
    found = {}
    for meta in runs['sweep'].dropna():
        if 'condition' in meta:
            (second, number), = meta['condition'].items()
            found[(meta['parameter'], second, float(number))] = meta['role']
    return found

def grids(runs):
    """{(parameter 1, parameter 2): (values 1, values 2)} of the 2D grids."""
    found = {}
    for meta in runs['sweep'].dropna():
        if 'grid' in meta:
            values = found.setdefault(tuple(meta['grid']), (set(), set()))
            for i in (0, 1):
                values[i].update(round(float(v), 10) for v in meta['grid_values'][i])
    return found

def sweep_tables(runs, reference, outputs):
    """Curves (one row per point) and tornado table (range of each output over each parameter)."""
    curve_rows, tornado_rows = [], []
    all_conditions = conditions(runs)
    for municipality in runs['municipality'].unique():
        local = runs[runs['municipality'] == municipality]
        for output in outputs:
            for name in reference:
                bases = [('reference', reference)] + [
                    (f'{second} = {number:g}', {**reference, second: number})
                    for (swept, second, number) in all_conditions if swept == name]
                for condition, base in bases:
                    data = curve(local, name, base, output)
                    for run_id, x, y in zip(data['run_id'], data[name], data[output]):
                        curve_rows.append({'municipality': municipality, 'output': output, 'parameter': name,
                                           'condition': condition, 'parameter_value': x, 'output_value': y,
                                           'run_id': run_id})
                    if condition == 'reference' and len(data) >= 2:
                        y = data[output]
                        tornado_rows.append({
                            'municipality': municipality, 'output': output, 'parameter': name,
                            'n_points': len(data), 'min': y.min(), 'max': y.max(), 'range': y.max() - y.min(),
                            'at_lowest_value': y.iloc[0], 'at_highest_value': y.iloc[-1]})
    return (pd.DataFrame(curve_rows, columns=['municipality', 'output', 'parameter', 'condition',
                                              'parameter_value', 'output_value', 'run_id']),
            pd.DataFrame(tornado_rows, columns=['municipality', 'output', 'parameter', 'n_points', 'min', 'max',
                                                'range', 'at_lowest_value', 'at_highest_value']))


def tornado_figure(tornado, title, labels, reference_value):
    """Bars from the lowest to the highest output over the range of each parameter."""
    import plotly.graph_objects as go
    data = tornado.sort_values('range')
    fig = go.Figure(go.Bar(
        y=[labels[p] for p in data['parameter']], x=data['range'], base=data['min'], orientation='h',
        marker=dict(color=SERIES, line=dict(color=SURFACE, width=2)),
        customdata=data[['min', 'max', 'at_lowest_value', 'at_highest_value', 'n_points']].to_numpy(),
        hovertemplate=('<b>%{y}</b><br>min %{customdata[0]:,.4g} – max %{customdata[1]:,.4g}'
                       '<br>at lowest parameter value: %{customdata[2]:,.4g}'
                       '<br>at highest parameter value: %{customdata[3]:,.4g}'
                       '<br>points: %{customdata[4]}<extra></extra>')))
    if reference_value is not None:
        fig.add_vline(x=reference_value, line=dict(color=MUTED, width=1, dash='dot'),
                      annotation_text='reference', annotation_position='top', annotation_font_color=INK_SECONDARY)
    style(fig, 'Range over each parameter (others at reference)', 150 + 28*len(data))
    update_axes(fig, 'x', rangemode='normal', title_text=title)
    update_axes(fig, 'y', rangemode='normal', gridcolor=SURFACE, automargin=True)
    return fig

def panels_figure(local, output, title, unit, parameters, reference, all_conditions):
    """Output against each parameter; one y-axis for all panels, so that slopes can be compared."""
    from plotly.subplots import make_subplots
    import plotly.graph_objects as go
    n_rows = -(-len(reference)//PANEL_COLUMNS)
    height = 200 + 280*n_rows
    fig = make_subplots(rows=n_rows, cols=PANEL_COLUMNS, shared_yaxes='all',
                        subplot_titles=[parameters[p]['label'] for p in reference],
                        horizontal_spacing=0.03, vertical_spacing=90/height)
    in_legend = set()
    for i, name in enumerate(reference):
        row, col = i//PANEL_COLUMNS + 1, i % PANEL_COLUMNS + 1
        bases = [('reference', 'Others at reference', reference)] + [
            (role, f"{parameters[second]['label']}: {number:g} ({role})", {**reference, second: number})
            for (swept, second, number), role in all_conditions.items() if swept == name]
        for role, legend, base in bases:
            data = curve(local, name, base, output)
            if data.empty:
                continue
            fig.add_trace(go.Scatter(
                x=data[name], y=data[output], mode='lines+markers', name=legend, legendgroup=legend,
                showlegend=legend not in in_legend, line=dict(color=ROLE_COLOURS[role], width=2),
                marker=dict(size=8, color=ROLE_COLOURS[role], line=dict(color=SURFACE, width=2)),
                hovertemplate=(f"<b>{parameters[name]['label']}</b> = %{{x:.4g}} {parameters[name]['unit']}"
                               f'<br>{title}: %{{y:,.4g}}<extra>{legend}</extra>')), row=row, col=col)
            in_legend.add(legend)
        run = local[(local['group'] == 'reference') & local[output].notna()]
        if not run.empty:
            fig.add_trace(go.Scatter(
                x=[reference[name]], y=[run[output].iloc[0]], mode='markers', name='Reference run',
                legendgroup='Reference run', showlegend='Reference run' not in in_legend, hoverinfo='skip',
                marker=dict(size=14, symbol='circle-open', color=INK, line=dict(width=2))), row=row, col=col)
            in_legend.add('Reference run')
        update_axes(fig, 'x', title_text=parameters[name]['unit'], row=row, col=col)
    style(fig, 'Output against each parameter', height)
    fig.update_layout(showlegend=True, margin=dict(t=140), legend=dict(
        orientation='h', x=0, y=1 + 30/(height - 200), yanchor='bottom', font=dict(color=INK_SECONDARY)))
    update_axes(fig, 'x', rangemode='normal')
    update_axes(fig, 'y', rangemode='normal')
    update_axes(fig, 'y', title_text=unit, col=1)
    return fig

def grid_figure(local, output, title, labels, reference, pair, values):
    """Heatmap of the output over two parameters; None if no run is completed."""
    import plotly.graph_objects as go
    name_x, name_y = pair
    selected = local[output].notna() & (local['group'] != 'variant')
    selected &= local[name_x].astype(float).round(10).isin(values[0])
    selected &= local[name_y].astype(float).round(10).isin(values[1])
    for other, number in reference.items():
        if other not in pair:
            selected &= np.isclose(local[other].astype(float), number, rtol=0, atol=1e-9)
    if not selected.any():
        return None
    table = local[selected].pivot_table(index=name_y, columns=name_x, values=output)
    fig = go.Figure(go.Heatmap(
        z=table.to_numpy(), x=[f'{v:.4g}' for v in table.columns], y=[f'{v:.4g}' for v in table.index],
        colorscale=SEQUENTIAL, xgap=2, ygap=2,
        colorbar=dict(title=dict(text=title, font=dict(color=INK_SECONDARY)), tickfont=dict(color=INK_SECONDARY)),
        hovertemplate=(f'{labels[name_x]} = %{{x}}<br>{labels[name_y]} = %{{y}}'
                       f'<br>{title}: %{{z:,.4g}}<extra></extra>')))
    style(fig, f'{labels[name_x]} × {labels[name_y]} (others at reference)', 460)
    update_axes(fig, 'x', title_text=labels[name_x], type='category', showgrid=False)
    update_axes(fig, 'y', title_text=labels[name_y], type='category', showgrid=False)
    return fig


def analyse(study):
    """Write the tables and charts of the parameter sweeps. Returns False if there are no runs."""
    manifest, runs = load_runs(study, 'sweeps')
    if manifest is None:
        return False
    parameters = manifest['parameters']
    reference = {n: float(p['reference']) for n, p in parameters.items()}
    labels = {n: p['label'] for n, p in parameters.items()}
    folder = analysis_dir(study, 'sweeps')

    write_table(runs.drop(columns=['morris', 'sweep']), folder/'key_outputs.csv')
    curves, tornado = sweep_tables(runs, reference, list(study.outputs))
    write_table(curves, folder/'sweep_curves.csv')
    write_table(tornado, folder/'tornado.csv')

    for municipality in runs['municipality'].unique():
        local = runs[runs['municipality'] == municipality]
        print(f"\n{municipality}: three parameters with the largest range of the output")
        sections = []
        for name, output in study.outputs.items():
            run = local[(local['group'] == 'reference') & local[name].notna()]
            data = tornado[(tornado['municipality'] == municipality) & (tornado['output'] == name)]
            figures = []
            if not data.empty:
                figures.append(tornado_figure(data, output.title, labels,
                                              float(run[name].iloc[0]) if not run.empty else None))
            figures.append(panels_figure(local, name, output.title, output.unit, parameters, reference,
                                         conditions(runs)))
            for pair, values in grids(runs).items():
                fig = grid_figure(local, name, output.title, labels, reference, pair, values)
                if fig is not None:
                    figures.append(fig)
            sections.append((output.title, figures))
            data = data[data['range'] > 0].sort_values('range', ascending=False).head(3)
            ranking = ', '.join(f'{labels[p]} ({r:.3g})' for p, r in zip(data['parameter'], data['range']))
            print(f"  {output.title}: {ranking or 'no effect'}")
        write_page(
            folder/f'sweeps_{file_name(municipality)}.html', f'Parameter sweeps – {municipality}',
            'Per output: range over each parameter (tornado chart), output against each parameter and, if '
            'part of the study, 2D grids. Exact values are shown in the tooltips and in sweep_curves.csv.',
            sections)
    print(f"\nTables and charts: {folder}")
    return True
