"""Display-ready pieces for the web page (plain-language headline, key figures, order brief, coverage strip)."""
from datetime import datetime, timedelta

from . import db
from .analysis import _pct


def php(v, d=2):
    return f"PHP {v:,.{d}f}"


def pct1(v):
    """Percent with 2 decimals when small (all-category BM rates are well under 1%)."""
    return f"{v:.2f}%" if v < 1 else f"{v:.1f}%"


def _delta(cur, prev, good_when):
    """Returns dict(text, tone) comparing cur vs prev. good_when: 'down' or 'up'."""
    if not prev:
        return None
    ch = 100.0 * (cur - prev) / prev
    if abs(ch) < 0.5:
        return {'text': 'flat vs previous', 'tone': 'flat'}
    up = ch > 0
    tone = 'good' if (up and good_when == 'up') or (not up and good_when == 'down') else 'bad'
    return {'text': f"{ch:+.1f}% vs previous", 'tone': tone}


def headline(A):
    T, tot, b = A['T'], A['tot'], A['base']
    bdays = (A.get('cfg') or {}).get('baseline_days', 31)
    cur = _pct(T['bmr'], T['sales'])
    if T['bmc'] == 0:
        extra = f" Over the {bdays} days before there was {php(b['T']['bmc'])} of BM." if b and b['T']['bmc'] else ''
        return 'No bad merchandise was recorded in this period.', f"OR sales were {php(T['sales'], 0)} across {T['units']:,.0f} units.{extra}"
    title = f"Bad merchandise cost {php(T['bmc'])}, and its retail value is {pct1(cur)} of sales."
    parts = []
    if b:
        old = _pct(b['T']['bmr'], b['T']['sales'])
        if abs(cur - old) < 0.15:
            parts.append(f"That is about the same as the {bdays} days before ({pct1(old)}).")
        elif cur < old:
            parts.append(f"That is lower than the {bdays} days before ({pct1(old)}).")
        else:
            parts.append(f"That is higher than the {bdays} days before ({pct1(old)}).")
    if T['bmc'] > 0 and T['sales'] > 0 and len(A['groups']) > 1:
        bg = max(A['groups'], key=lambda g: tot[g]['bmc'])
        parts.append(f"{bg} is {_pct(tot[bg]['sales'], T['sales']):.0f}% of sales and {_pct(tot[bg]['bmc'], T['bmc']):.0f}% of the loss.")
    return title, ' '.join(parts)


def kpis(A, order_total, net_order_total=None):
    T, prev, b = A['T'], A['prev'], A['base']
    pv = prev['T'] if prev and A['comparable'] else None
    base_pct = f" (baseline {pct1(_pct(b['T']['bmu'], b['T']['units']))})" if b else ''
    n_orders = sum(1 for r in A['rows'] if r['order'] > 0)
    shown_order = net_order_total if net_order_total is not None else order_total
    has_oh = any(r.get('on_hand') is not None or r.get('pack_size', 1) > 1 for r in A['rows'])
    sub_order = f"Across {n_orders:,} products" + (f" (raw {order_total:,.0f})" if has_oh and shown_order != order_total else '')
    return [
        {'label': 'BM loss at cost', 'value': php(T['bmc']), 'sub': f"Retail value {php(T['bmr'])}", 'delta': _delta(T['bmc'], pv['bmc'] if pv else None, 'down')},
        {'label': 'Units written off', 'value': f"{T['bmu']:,.0f}", 'sub': f"{pct1(_pct(T['bmu'], T['units']))} of units sold{base_pct}", 'delta': None},
        {'label': 'OR sales', 'value': php(T['sales'], 0), 'sub': f"{T['units']:,.0f} units, {T['skus']:,.0f} products in {len(A['groups'])} categor{'ies' if len(A['groups']) != 1 else 'y'}",
         'delta': _delta(T['sales'], pv['sales'] if pv else None, 'up')},
        {'label': 'Suggested order, next 7 days', 'value': f"{shown_order:,.0f} units", 'sub': sub_order, 'delta': None},
    ]


def order_brief(rows):
    inc = sorted([r for r in rows if r['action'] == 'INCREASE'], key=lambda r: -r['order'])
    tc = sorted([r for r in rows if r['action'] in ('TRIM', 'CUT')], key=lambda r: -r['bmcost'])
    pz = sorted([r for r in rows if r['action'] == 'PAUSE'], key=lambda r: -r['bmcost'])
    return {'inc': inc, 'tc': tc, 'pz': pz}


def category_orders(A):
    """Per category: product count, expected weekly demand, suggested order, net order, est. received (perishables only)."""
    out = {}
    for r in A['rows']:
        x = out.setdefault(r['group'], {'products': 0, 'demand': 0.0, 'order': 0, 'net_order': 0, 'est': 0.0, 'perishable': r['perishable'], 'daily_pars': [0] * 7})
        x['products'] += 1 if r['sold'] > 0 else 0
        x['demand'] += r['D']; x['order'] += r['order']; x['net_order'] += r.get('net_order', r['order'])
        x['est'] += r['est_received'] * 7.0 / A['n']
        for i, p in enumerate(r.get('daily_pars') or (0,) * 7):
            x['daily_pars'][i] += p
    return [(g, out[g]) for g in A['groups'] if g in out]


def coverage_strip(con, days=70, store=None):
    dates = set(db.or_dates(con, store=store))
    if not dates:
        return None
    end = max(dates)
    q = 'SELECT date, COUNT(*) FROM bm_slips' + (' WHERE store=?' if store else '') + ' GROUP BY date'
    bm = {r[0]: r[1] for r in con.execute(q, (store,) if store else ())}
    e = datetime.strptime(end, '%Y-%m-%d')
    s = max(e - timedelta(days=days - 1), datetime.strptime(min(dates), '%Y-%m-%d'))
    cells = [None] * s.weekday()  # pad so rows are Mon..Sun
    d = s
    while d <= e:
        iso = d.strftime('%Y-%m-%d')
        cells.append({'date': iso, 'label': f"{d:%a %b} {d.day}", 'or': iso in dates, 'bm': bm.get(iso, 0), 'month': d.day == 1})
        d += timedelta(days=1)
    missing = [c['label'] for c in cells if c and not c['or']]
    return {'cells': cells, 'missing': missing, 'start': f"{s:%b} {s.day}", 'end': f"{e:%b} {e.day}"}


def weekday_heatmap(periods):
    """Daily averages by weekday for dates with OR data, in chronological period order."""
    panels = []
    for key, title, sign in [('sales', 'Sales', 1), ('bmc', 'BM cost', -1)]:
        rows = []
        for label, days in periods:
            bins = [[] for _ in range(7)]
            for day, totals in days.items():
                if totals['sales'] is not None:
                    bins[datetime.fromisoformat(day).weekday()].append(totals[key])
            rows.append((label, [sum(v) / len(v) if v else None for v in bins]))
        numbers = [v for _, row in rows for v in row if v is not None]
        low, high = min(numbers, default=0), max(numbers, default=0)
        def cell(value):
            if value is None:
                return ('-', '', 'No OR report')
            level = round(4 * (value - low) / (high - low)) if high > low else 0
            return (f'{value:,.0f}', f'level-{level}', php(value))
        table = [(label, [cell(v) for v in row]) for label, row in rows]
        if len(rows) == 2:
            changes = []
            for before, now in zip(rows[0][1], rows[1][1]):
                if before is None or now is None:
                    changes.append(cell(None))
                else:
                    diff = round(now - before, 2)
                    tone = 'good' if diff * sign > 0 else 'bad' if diff else ''
                    changes.append((f'{diff:+,.0f}' if abs(diff) >= 0.5 else f'{diff:,.2f}', tone, php(diff)))
            table.append(('Change', changes))
        recent = rows[-1][1]
        peak = max((i for i, v in enumerate(recent) if v is not None), key=recent.__getitem__, default=None)
        panels.append(dict(key=key, title=title, table=table, peak=peak,
                           amount=php(recent[peak]) if peak is not None else None))
    return panels


def daily_heatmap(days, sales_key, bm_key):
    return weekday_heatmap([('Daily average', {
        day['date']: dict(sales=day[sales_key], bmc=day[bm_key]) for day in days if day['has_or']
    })])


def weekly_comparison(data):
    """Shared display values for the browser and PDF."""
    current, previous = data['current'], data['previous']
    complete = all(p['days'] == p['length'] for p in (current, previous))
    coverage = ' '.join(f"Period {name}: {p['label']} ({p['days']}/{p['length']} OR days)."
                        for name, p in [('A', previous), ('B', current)])
    metrics = [
        ('sales', 'OR sales (PHP)'), ('units', 'Units sold'), ('bmc', 'BM cost (PHP)'),
        ('bmu', 'BM units'), ('bmr', 'BM retail (PHP)'), ('rate', 'BM retail / sales'),
    ]
    rows = []
    summary = 'Incomplete sales history. Upload all daily OR reports to compare totals.'
    unequal = current['length'] != previous['length']
    if complete and unequal:
        for p in (current, previous):
            for key in ('sales', 'bmc'):
                p['totals'][key + '_daily'] = p['totals'][key] / p['length']
        metrics.extend([('sales_daily', 'Sales per day (PHP)'), ('bmc_daily', 'BM cost per day (PHP)')])
    for key, label in metrics:
        def display(value, signed=False):
            if value is None:
                return 'N/A'
            value = round(value, 2) or 0
            sign = '+' if signed and value > 0 else ''
            number = f'{value:,.2f}'
            if key in ('units', 'bmu'):
                number = number.rstrip('0').rstrip('.')
            if key == 'rate':
                number += ' pp' if signed else '%'
            return sign + number

        now, before = [p['totals'][key] if p['days'] or key in ('bmc', 'bmu', 'bmr')
                       else None for p in (current, previous)]
        delta = change = 'N/A'
        if complete and now is not None and before is not None:
            diff = round(now - before, 2)
            delta = display(diff, True)
            if key != 'rate' and before > 0:
                change = f'{100 * diff / before:+,.2f}%' if diff else '0.00%'
            if key == 'sales':
                if diff:
                    leader = current if diff > 0 else previous
                    summary = f"{leader['label']} had higher total sales by PHP {abs(diff):,.2f}."
                else:
                    summary = 'Both periods had equal total sales.'
        rows.append([label, display(before), display(now), delta, change])

    periods = (previous, current)
    basis = 'PHP per day' if unequal else 'PHP'
    sections, findings = [], []
    if complete and unequal:
        findings.append('Periods differ in length. Compare daily averages for a fairer view.')

    def add(title, headings, values, text_columns, directions, note=''):
        if values:
            sections.append(dict(title=title, headings=headings, rows=values,
                                 text_columns=text_columns, directions=directions, note=note))

    def dated(metric):
        return [f"{metric}\n{period['label']}" for period in periods]

    value_headers = [*dated('Sales'), 'Sales diff.', *dated('BM cost'), 'BM diff.']
    if complete:
        divisors = [p['length'] if unequal else 1 for p in periods]
        groups = []
        for name, _ in data['all_groups']:
            if data['sel'] is not None and name not in data['sel']:
                continue
            values = [{k: p['groups'].get(name, {}).get(k, 0) / divisor for k in ('sales', 'bmc')}
                      for p, divisor in zip(periods, divisors)]
            groups.append((name, values))
        groups.sort(key=lambda pair: -pair[1][1]['sales'])
        add(f'Categories ({basis})', ['Category', *value_headers],
            [[name, *_comparison_values(*values)] for name, values in groups], 1, {3: 1, 6: -1})
        if groups:
            name, values = max(groups, key=lambda pair: pair[1][1]['sales'] - pair[1][0]['sales'])
            gain = round(values[1]['sales'] - values[0]['sales'], 2)
            if gain > 0:
                findings.append(f"{name} led sales growth, up PHP {gain:,.2f}" + (' per day.' if unequal else '.'))

        for source, field, label, direction in [('sales', 'amt', 'Sales', 1), ('bm', 'cost', 'BM cost', -1)]:
            before, now = [{code: item[field] / divisor for code, item in p[source].items()
                            if data['sel'] is None or item['group'] in data['sel']}
                           for p, divisor in zip(periods, divisors)]
            changes = [(round(now.get(c, 0) - before.get(c, 0), 2), c)
                       for c in sorted(now.keys() | before.keys())]
            for sign, movement in [(1, 'increases'), (-1, 'decreases')]:
                ranked = sorted(((d, c) for d, c in changes if d * sign > 0),
                                key=lambda pair: -abs(pair[0]))[:10]
                products = []
                for diff, code in ranked:
                    item = current[source].get(code) or previous[source][code]
                    products.append([item['name'], code, f'{before.get(code, 0):,.2f}',
                                     f'{now.get(code, 0):,.2f}', f'{diff:+,.2f}'])
                if source == 'bm' and sign == 1 and products:
                    findings.append(f"Review {products[0][0]} for the largest BM cost increase "
                                    f"({products[0][-1]} {basis}).")
                add(f'{label} {movement} by product ({basis}, top 10)',
                    ['Product', 'Code', *dated(label), 'Difference'], products, 2, {4: direction})

    bm = [{code: item for code, item in p['bm'].items()
           if data['sel'] is None or item['group'] in data['sel']} for p in periods]
    products = []
    for code in sorted(bm[0].keys() | bm[1].keys()):
        item = bm[1].get(code) or bm[0][code]
        values = [{key: items.get(code, {}).get(key, 0) for key in ('qty', 'cost')} for items in bm]
        products.append((values[1]['cost'], [item['name'], code,
                         *_comparison_values(*values, keys=('qty', 'cost'), compare=complete)]))
    products.sort(key=lambda pair: -pair[0])
    add('Bad merchandise by product (BM)',
        ['Product', 'Code', *dated('Units'), 'Unit diff.', *dated('Cost'), 'Cost diff.'],
        [row for _, row in products], 2, {4: -1, 7: -1} if not unequal else {},
        'Full period totals from completed slips, sorted by period B cost in PHP. A positive difference means more BM in B.')
    if not products:
        findings.append('No completed BM items on file for these periods and filters.')

    daily = _matched_days(periods)
    add('Day-by-day comparison (PHP)', [*dated('Date'), *value_headers],
        daily, 2, {4: 1, 7: -1},
        'Matches the first Monday with the first Monday, and so on. Dates with only BM slips show N/A for sales.')
    orders = sorted(data['orders'], key=lambda r: (r['action'] == 'HOLD', -r['bmcost'], -r['amt'], r['code']))
    recommendations = []
    for r in orders[:10]:
        action = r['action'] + (' (override)' if r['action_override'] else '')
        recommendations.append([r['name'], action, f"{r['sold']:,.2f}", f"{r['bm']:,.2f}",
                                f"{100 * r['rate']:.1f}%", str(r['order']), str(r['net_order'])])
    if orders and orders[0]['action'] != 'HOLD':
        r = orders[0]
        findings.append(f"{r['action'].capitalize()} orders for {r['name']}. "
                        f"Net order for the 7 days after {datetime.fromisoformat(current['end']):%b %d, %Y} "
                        f"is {r['net_order']:,} {'unit' if r['net_order'] == 1 else 'units'}.")
    risks = [r for r in orders if r['stockout_risk']]
    if risks:
        risk = max(risks, key=lambda r: r['base_wk'])
        findings.append(f"Check availability of {risk['name']}. It sold on only "
                        f"{risk['days']} of {current['days']} days during {current['label']} despite regular past sales.")
    add(f"Suggested orders after {datetime.fromisoformat(current['end']):%b %d, %Y}", ['Product', 'Action', f"Sold\n{current['label']}", f"BM units\n{current['label']}", 'Waste', 'Target 7d', 'Net 7d'],
        recommendations, 2, {},
        'Up to 10 products, adjustments first, then highest BM cost and sales. Waste uses BM units divided by sold plus BM units across the selected recent period and the historical baseline, scaled weekly. Net orders include stock and pack sizes.')
    comparison = dict(text_columns=1, coverage=coverage, summary=summary, findings=findings,
                headings=['Metric', f"Period A\n{previous['label']}", f"Period B\n{current['label']}", 'Difference', 'Change %'],
                rows=rows, sections=sections,
                directions=[0 if unequal and key not in ('rate', 'sales_daily', 'bmc_daily')
                            else 1 if key in ('sales', 'units', 'sales_daily') else -1 for key, _ in metrics],
                note=('Differences show B minus A. Percentage changes use A as the baseline. BM includes only completed slips on file. Zero may mean no slips were uploaded. '
                      'Rate differences use percentage points (pp). N/A means no valid comparison or value.'))

    _comparison_tones(comparison)
    return comparison


def _comparison_values(a, b, keys=('sales', 'bmc'), compare=True):
    cells = []
    for key in keys:
        before, now = [p[key] if p is not None else None for p in (a, b)]
        cells.extend(f'{value:,.2f}' if value is not None else 'N/A' for value in (before, now))
        diff = round(now - before, 2) if compare and None not in (before, now) else None
        cells.append('N/A' if diff is None else f'{diff:+,.2f}' if diff else '0.00')
    return cells


def _matched_days(periods):
    indexed = []
    for p in periods:
        start = datetime.fromisoformat(p['start'])
        days = {}
        for date, values in sorted(p['daily'].items()):
            dt = datetime.fromisoformat(date)
            key = ((dt - start).days // 7, dt.weekday())
            days[key] = (dt.strftime('%a %m/%d/%y'), values)
        indexed.append(days)
    a, b = indexed
    rows = []
    for key in dict.fromkeys([*a, *b]):
        date_a, values_a = a.get(key, ('-', None))
        date_b, values_b = b.get(key, ('-', None))
        rows.append([date_a, date_b, *_comparison_values(values_a, values_b)])
    return rows


def _comparison_tones(comparison):
    """Assign the same favorable and unfavorable signs in HTML and PDF."""
    for table in [comparison, *comparison['sections']]:
        table['tones'] = []
        for index, row in enumerate(table['rows']):
            directions = table['directions']
            if table is comparison:
                directions = {3: directions[index], 4: directions[index]}
            tones = {}
            for column, direction in directions.items():
                sign = {'+': 1, '-': -1}.get(row[column][:1], 0)
                if sign and direction:
                    tones[column] = 'good' if sign == direction else 'bad'
            table['tones'].append(tones)
