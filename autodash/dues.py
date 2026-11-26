"""What is coming due for each car you own (inspection, registration, oil change, insurance,
warranty), and its mileage over time from every odometer reading on record."""

import calendar
import re
from datetime import date, timedelta


def parse(d, end=False):
    """A date from 'YYYY-MM-DD', 'YYYY-MM' or 'YYYY'. A partial one is the start of its month or
    year, or with end=True its last day."""
    if not d:
        return None
    m = re.match(r'^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$', str(d))
    if not m:
        return None
    y = int(m[1])
    if m[3]:
        return date(y, int(m[2]), int(m[3]))
    if m[2]:
        mo = int(m[2])
        return date(y, mo, calendar.monthrange(y, mo)[1] if end else 1)
    return date(y, 12, 31) if end else date(y, 7, 1)


def add_months(d, n, end_of_month=False):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    last = calendar.monthrange(y, m)[1]
    return date(y, m, last if end_of_month else min(d.day, last))


def _is_oil(e):
    return e['kind'] == 'service' and 'oil' in ' '.join(str(e.get(k) or '') for k in ('title', 'items', 'notes')).lower()


def _latest(evs, test):
    hits = [e for e in evs if test(e) and parse(e['date'])]
    return max(hits, key=lambda e: (parse(e['date']), e['id'])) if hits else None


def dues(vehicles, events, settings, trips=(), today=None):
    """[{vehicle_id, what, due, due_miles, last, last_id, status, note}], most urgent first. Only for
    cars you still own. status is overdue, soon, ok or unknown (nothing on record yet)."""
    today = today or date.today()
    soon = timedelta(days=settings.get('soon_days', 30))
    miles = mileage(vehicles, events, trips, today=today)
    out = []
    for v in vehicles:
        if v.get('status') != 'owned':
            continue
        mine = [e for e in events if e['vehicle_id'] == v['id']]
        now_miles = (miles.get(v['id']) or {}).get('estimate')

        def item(what, ev, due, due_miles=None, note=''):
            st = 'unknown'
            if due:
                st = 'overdue' if due < today else 'soon' if due - today <= soon else 'ok'
            if due_miles and now_miles is not None:
                if now_miles >= due_miles:
                    st = 'overdue'
                elif due_miles - now_miles <= 500 and st != 'overdue':
                    st = 'soon'
            out.append({'vehicle_id': v['id'], 'what': what, 'due': due.isoformat() if due else None,
                        'due_miles': due_miles, 'now_miles': now_miles, 'last': ev['date'] if ev else None,
                        'last_id': ev['id'] if ev else None, 'status': st, 'note': note})

        ins = _latest(mine, lambda e: e['kind'] == 'inspection')
        if ins:
            due = parse(ins['expires'], end=True) or add_months(parse(ins['date']), settings['inspection_months'], True)
            item('Inspection', ins, due)
        else:
            undated = any(e['kind'] == 'inspection' for e in mine)
            item('Inspection', None, None, note='add the date to its inspection record' if undated else 'no inspection on record')

        reg = _latest(mine, lambda e: e['kind'] == 'registration' and 'turned in' not in (e['title'] or '').lower())
        if reg:
            due = parse(reg['expires'], end=True) or add_months(parse(reg['date']), settings['registration_months'], True)
            item('Registration', reg, due, note='' if reg['expires'] else 'expiry estimated; add it from the sticker')
        else:
            undated = any(e['kind'] == 'registration' for e in mine)
            item('Registration', None, None, note='add the date and expiry to its registration record' if undated else 'no registration on record')

        oil = _latest(mine, _is_oil)
        if oil:
            months = v.get('oil_months') or settings['oil_months']
            every = v.get('oil_miles') or settings['oil_miles']
            due = add_months(parse(oil['date']), months)
            item('Oil change', oil, due, (oil['odometer'] + every) if oil.get('odometer') else None,
                 f'every {months} months or {every:,} miles')
        else:
            item('Oil change', None, None, note='no oil change on record')

        for kind, what in (('insurance', 'Insurance'), ('warranty', 'Warranty')):
            ev = _latest(mine, lambda e, k=kind: e['kind'] == k and e.get('expires'))
            if ev:
                item(what, ev, parse(ev['expires'], end=True))
    rank = {'overdue': 0, 'soon': 1, 'unknown': 2, 'ok': 3}
    out.sort(key=lambda x: (rank[x['status']], x['due'] or '9999'))
    return out


def mileage(vehicles, events, trips, today=None):
    """{vehicle_id: {readings: [{date, miles, source, id}], estimate, per_year, by_year, trip_miles}}:
    every odometer reading of a car (from service, inspection and other records, trips, and when it
    was bought and sold), about how many miles a year it is driven, and a guess at its odometer today."""
    today = today or date.today()
    out = {}
    for v in vehicles:
        rs = []
        if v.get('acquired_miles') is not None and parse(v.get('acquired')):
            rs.append({'date': v['acquired'], 'miles': v['acquired_miles'], 'source': 'bought'})
        if v.get('disposed_miles') is not None and parse(v.get('disposed')):
            rs.append({'date': v['disposed'], 'miles': v['disposed_miles'], 'source': 'sold'})
        for e in events:
            if e['vehicle_id'] == v['id'] and e.get('odometer') is not None and parse(e['date']):
                rs.append({'date': e['date'], 'miles': e['odometer'], 'source': e['kind'], 'id': e['id'],
                           'title': e.get('title')})
        trip_miles = {}
        for t in trips:
            if t['vehicle_id'] != v['id']:
                continue
            y = (t['date'] or '')[:4]
            trip_miles.setdefault(y, {}).setdefault(t['purpose'] or 'personal', 0)
            trip_miles[y][t['purpose'] or 'personal'] += (t['miles'] or 0)
            if t.get('start_odometer') is not None:
                rs.append({'date': t['date'], 'miles': t['start_odometer'], 'source': 'trip', 'trip': t['id']})
            if t.get('end_odometer') is not None:
                rs.append({'date': t.get('end_date') or t['date'], 'miles': t['end_odometer'], 'source': 'trip', 'trip': t['id']})
        rs.sort(key=lambda r: (parse(r['date']), r['miles']))
        info = {'readings': rs, 'estimate': None, 'per_year': None, 'by_year': {}, 'trip_miles': trip_miles}
        if rs:
            first, last = rs[0], rs[-1]
            d0, d1 = parse(first['date']), parse(last['date'])
            days = (d1 - d0).days
            if days >= 30 and last['miles'] > first['miles']:
                # recent pace: the last ~18 months of readings when there are enough of them
                recent = [r for r in rs if (d1 - parse(r['date'])).days <= 548]
                r0 = recent[0] if len(recent) >= 2 and (d1 - parse(recent[0]['date'])).days >= 60 else first
                span = (d1 - parse(r0['date'])).days or days
                per_day = (last['miles'] - r0['miles']) / span
                info['per_year'] = round(per_day * 365)
                if v.get('status') == 'owned':
                    info['estimate'] = round(last['miles'] + per_day * max(0, (today - d1).days))
                else:
                    info['estimate'] = last['miles']
            else:
                info['estimate'] = last['miles']
            # miles driven each calendar year, from the readings at either end of it
            years = {}
            for r in rs:
                years.setdefault(r['date'][:4], []).append(r['miles'])
            ys = sorted(years)
            for a, b in zip(ys, ys[1:]):
                info['by_year'][b] = max(years[b]) - max(years[a])
        out[v['id']] = info
    return out


def fuel_stats(vehicles, events):
    """{vehicle_id: {fills: {event id: mpg}, avg_mpg, last_mpg, best_mpg, worst_mpg, gallons, cost,
    cost_per_mile, miles}}. MPG is worked out tank to tank: the miles from one full fill-up to the
    next, over all the gallons put in after the first (so a partial fill counts toward the next
    full one). Fill-ups with no odometer reading only count toward gallons and cost."""
    out = {}
    for v in vehicles:
        fills = sorted((e for e in events if e['vehicle_id'] == v['id'] and e['kind'] == 'fuel' and parse(e['date'])),
                       key=lambda e: (parse(e['date']), e.get('odometer') or 0, e['id']))
        if not fills:
            continue
        mpg = {}
        last_full, pending = None, 0.0
        tot_mi = tot_gal = 0.0
        for e in fills:
            gal = e.get('gallons') or 0
            if e.get('odometer') is None:
                pending += gal   # no reading: the next full tank's gallons still include it
                continue
            pending += gal
            if not e.get('partial'):
                if last_full is not None and e['odometer'] > last_full and pending > 0:
                    miles = e['odometer'] - last_full
                    mpg[e['id']] = round(miles / pending, 1)
                    tot_mi += miles
                    tot_gal += pending
                last_full, pending = e['odometer'], 0.0
        gallons = sum(e.get('gallons') or 0 for e in fills)
        cost = sum(e.get('cost') or 0 for e in fills)
        odos = [e['odometer'] for e in fills if e.get('odometer') is not None]
        span = (max(odos) - min(odos)) if len(odos) > 1 else 0
        # fuel bought before the last reading moved the car over that span; the last fill-up's
        # gallons are still in the tank
        last_cost = (fills[-1].get('cost') or 0) if fills[-1].get('odometer') is not None else 0
        vals = list(mpg.values())
        out[v['id']] = {
            'fills': mpg, 'avg_mpg': round(tot_mi / tot_gal, 1) if tot_gal else None,
            'last_mpg': vals[-1] if vals else None, 'best_mpg': max(vals) if vals else None,
            'worst_mpg': min(vals) if vals else None, 'gallons': round(gallons, 2), 'cost': round(cost, 2),
            'miles': span, 'cost_per_mile': round((cost - last_cost) / span, 3) if span else None,
        }
    return out
