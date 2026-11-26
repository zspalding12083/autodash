"""Read a records folder (one sub-folder per car) into the dashboard.

The folder is only ever read, never changed. Each top-level sub-folder named like
`2024_nissan_murano` or `1998_Honda_CRV_crushed` becomes a vehicle; every file in it (and in
its sub-folders) becomes a document of that vehicle. The file's name says the rest:

  2026_04_06_oil_change_murano.pdf      -> 6 Apr 2026, service (oil change)
  2024_10_Nissan_Murano_inspection.pdf  -> Oct 2024, inspection
  09212016_2011_Nissan_Plates_Destroyed -> 21 Sep 2016, registration (plates)
  1HGCM82633A004352-....pdf             -> a VIN history report; the VIN is kept on the vehicle

Documents that say what happened (service, inspection, registration, purchase, sale, title,
loan, insurance, accident, warranty) also get a record on the timeline, marked "needs review"
so you can fill in the cost, mileage and anything the name could not say. Scanned PDFs with no
text are fine: only their names are read. Text, when a PDF has some, is searchable.
"""

import calendar
import difflib
import os
import re
import shutil
import subprocess
from collections import Counter

FILE_EXT = {'.pdf', '.jpg', '.jpeg', '.png', '.heic', '.tif', '.tiff', '.xlsx', '.xls', '.csv', '.doc', '.docx', '.txt'}
SKIP_NAMES = {'.picasa.ini', 'thumbs.db', '.ds_store', 'desktop.ini'}

MAKES = {
    'nissan': 'Nissan', 'nissian': 'Nissan', 'nissia': 'Nissan', 'niisia': 'Nissan', 'nisan': 'Nissan',
    'honda': 'Honda', 'ford': 'Ford', 'saturn': 'Saturn', 'dodge': 'Dodge', 'toyota': 'Toyota',
    'chevrolet': 'Chevrolet', 'chevy': 'Chevrolet', 'buick': 'Buick', 'gmc': 'GMC', 'jeep': 'Jeep',
    'chrysler': 'Chrysler', 'subaru': 'Subaru', 'hyundai': 'Hyundai', 'kia': 'Kia', 'mazda': 'Mazda',
    'volkswagen': 'Volkswagen', 'vw': 'Volkswagen', 'bmw': 'BMW', 'audi': 'Audi', 'tesla': 'Tesla',
    'pontiac': 'Pontiac', 'mercury': 'Mercury', 'lexus': 'Lexus', 'acura': 'Acura', 'ram': 'Ram',
    'cadillac': 'Cadillac', 'lincoln': 'Lincoln', 'volvo': 'Volvo', 'mitsubishi': 'Mitsubishi',
}
MODELS = ['Sentra', 'Murano', 'Altima', 'Rogue', 'Maxima', 'Pathfinder', 'Versa', 'Frontier', 'Kicks',
          'CR-V', 'Civic', 'Accord', 'Pilot', 'Odyssey', 'Fit', 'HR-V', 'Focus', 'Fusion', 'Escape', 'Explorer',
          'F-150', 'Mustang', 'Taurus', 'Edge', 'ION', 'L200', 'SL1', 'SL2', 'Vue', 'Stratus', 'Neon', 'Caravan',
          'Durango', 'Charger', 'Camry', 'Corolla', 'RAV4', 'Prius', 'Highlander', 'Tacoma', 'Malibu', 'Impala',
          'Cruze', 'Equinox', 'Silverado', 'LeSabre', 'Century', 'Regal', 'Enclave', 'Encore', 'LaCrosse',
          'Outback', 'Forester', 'Impreza', 'Elantra', 'Sonata', 'Tucson', 'Wrangler', 'Cherokee', 'Jetta']
MODEL_ALIASES = {'crv': 'CR-V', 'hrv': 'HR-V', 'f150': 'F-150', 'rav4': 'RAV4', 'l200': 'L200', 'ion': 'ION'}
# words in a folder name that are not the model
FOLDER_NOISE = {'purchase', 'purchased', 'crushed', 'scrapped', 'junked', 'sold', 'traded', 'totaled', 'service',
                'car', 'cars', 'records', 'old', 'new'}
STATUS_WORDS = {'crushed': 'scrapped', 'scrapped': 'scrapped', 'junked': 'scrapped', 'sold': 'sold',
                'traded': 'traded', 'totaled': 'totaled'}

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_name) if m})
MONTHS['sept'] = 9

VIN_RE = re.compile(r'(?<![A-Z0-9])([A-HJ-NPR-Z0-9]{17})(?![A-Z0-9])')

# (pattern on the file name, kind, title). First match wins, except that the 'also' rules can add
# a second record (an inspection done with an oil change).
RULES = [
    (r'multi.?point', 'service', 'Multi-point inspection'),
    (r'oil.?(change|charge|ch\b)|oil_ch', 'service', 'Oil change'),
    (r'tire', 'service', 'Tires'),
    (r'brake', 'service', 'Brakes'),
    (r'inspection|inspect', 'inspection', 'State inspection'),
    (r'registration|regist', 'registration', 'Registration'),
    (r'plates?.?(turn.?in|destroy|surrender|return)', 'registration', 'Plates turned in'),
    (r'\bplates?\b', 'registration', 'Plates'),
    (r'lien.?release', 'loan', 'Lien release'),
    (r'paid.?off|payoff', 'loan', 'Loan paid off'),
    (r'financ|finacn|loan|payment|paymnet|credit', 'loan', 'Financing'),
    (r'title', 'title', 'Title'),
    (r'insurance|insur|policy', 'insurance', 'Insurance'),
    (r'accident|collision|collison|deer|claim|loss.?notice|estimate|cert.?of.?repair|repair', 'accident', 'Accident / repair'),
    (r'warranty|service.?contract|road.?side|etch', 'warranty', 'Warranty / protection'),
    (r'remove|crush|junk|scrap|salvage', 'sale', 'Vehicle removed (scrapped)'),
    (r'bill.?of.?sale|bill.?sale|purchase|receipt|recepit|sticker|dealer.?disclosure|agreement|buyers.?guide', 'purchase', 'Purchase'),
    (r'carfax|car.?fax|vin.?decode|original.?owner|cert.?used|history', 'other', 'Vehicle history'),
    (r'(?:^|_)gas(?:_|$)|fuel|gasoline|fill.?up', 'fuel', 'Fuel'),
    (r'toll|e.?z.?pass|parking', 'tolls', 'Tolls & parking'),
    (r'car.?wash|detail', 'wash', 'Wash & detail'),
    (r'(?:^|_)tax|dmv.?fee|(?:^|_)fees?(?:_|$)', 'tax', 'Taxes & fees'),
    (r'parts?(?:_|$)|accessor|autozone|advance.?auto|napa', 'parts', 'Parts & accessories'),
    (r'manual', 'other', "Owner's manual"),
    (r'abstract|license|course|cert', 'other', 'Driver record'),
    (r'invoice|service|bill|report', 'service', 'Service'),
]
ALSO = [(r'inspection', 'inspection', 'State inspection'), (r'oil', 'service', 'Oil change')]
EVENT_KINDS = {'service', 'inspection', 'registration', 'purchase', 'sale', 'title', 'loan', 'insurance',
               'accident', 'warranty', 'fuel', 'tolls', 'wash', 'parts', 'tax'}


def _valid(y, m=None, d=None):
    if not 1950 <= y <= 2100:
        return False
    if m is not None and not 1 <= m <= 12:
        return False
    if d is not None and not 1 <= d <= calendar.monthrange(y, m)[1]:
        return False
    return True


def guess_date(name, model_year=None):
    """The date a file name gives, as YYYY-MM-DD, YYYY-MM or YYYY, or None. A lone year that is the
    car's model year (2024_nissan_murano_title) is not taken as a date."""
    s = os.path.splitext(name)[0]
    # 2026_04_06, 2025-10-3, 2026.05.04
    m = re.search(r'(?<!\d)(\d{4})[_\-. ](\d{1,2})[_\-. ](\d{1,2})(?!\d)', s)
    if m and _valid(int(m[1]), int(m[2]), int(m[3])):
        return f'{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}'
    # 20260406
    m = re.search(r'(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)', s)
    if m and _valid(int(m[1]), int(m[2]), int(m[3])):
        return f'{m[1]}-{m[2]}-{m[3]}'
    # 09212016 (month day year)
    m = re.search(r'(?<!\d)(\d{2})(\d{2})(\d{4})(?!\d)', s)
    if m and _valid(int(m[3]), int(m[1]), int(m[2])):
        return f'{m[3]}-{m[1]}-{m[2]}'
    # 201609
    m = re.search(r'(?<!\d)(\d{4})(\d{2})(?!\d)', s)
    if m and _valid(int(m[1]), int(m[2])):
        return f'{m[1]}-{m[2]}'
    # 2024_10_..., 2025_09_deer
    m = re.search(r'(?<!\d)(\d{4})[_\-. ](\d{1,2})(?!\d)', s)
    if m and _valid(int(m[1]), int(m[2])):
        return f'{m[1]}-{int(m[2]):02d}'
    # Feb_2015, March_2016, Feb)2015, 2015_Feb
    words = re.split(r'[^A-Za-z0-9]+', s)
    for i, w in enumerate(words):
        mo = MONTHS.get(w.lower())
        if not mo:
            continue
        for j in (i + 1, i - 1):
            if 0 <= j < len(words) and re.fullmatch(r'\d{4}', words[j]) and _valid(int(words[j])):
                return f'{words[j]}-{mo:02d}'
    # a lone year, unless it is the model year
    years = [y for y in re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', s) if int(y) != model_year]
    if years:
        return years[0]
    return None


def classify(name, folder_hint=None):
    """[(kind, title)] for a file name: one record, or two for an inspection with an oil change.
    `folder_hint` is the kind a folder name suggests (a 'Service' folder), used when nothing matches."""
    low = os.path.splitext(name)[0].lower().replace('-', '_')
    if VIN_RE.match(os.path.splitext(name)[0].upper()):
        return [('other', 'VIN history report')]
    for rx, kind, title in RULES:
        if re.search(rx, low):
            out = [(kind, title)]
            for arx, akind, atitle in ALSO:
                if akind != kind and re.search(arx, low) and not re.search(r'multi.?point', low):
                    out.append((akind, atitle))
            if kind in ('other', 'service') and title in ('Service', "Owner's manual") and folder_hint:
                return [(folder_hint, title)] if title == 'Service' else out
            return out
    if folder_hint:
        return [(folder_hint, 'Service' if folder_hint == 'service' else folder_hint.title())]
    return [('other', 'Document')]


def _model(word):
    w = word.lower().replace('-', '')
    if w in MODEL_ALIASES:
        return MODEL_ALIASES[w]
    for m in MODELS:
        if m.lower().replace('-', '') == w:
            return m
    if len(w) >= 5:
        close = difflib.get_close_matches(w, [m.lower() for m in MODELS], n=1, cutoff=0.75)
        if close:
            return next(m for m in MODELS if m.lower() == close[0])
    return None


def parse_folder(folder, file_names=()):
    """A vehicle guessed from a folder name like `2024_nissian_murano` or `2016_Nissia_Purchase`
    (the model then comes from the names of the files in it), or None if it is not a car's folder."""
    words = [w for w in re.split(r'[_\-\s]+', folder) if w]
    if not words or not re.fullmatch(r'(19|20)\d{2}', words[0]):
        return None
    year = int(words[0])
    make = model = None
    status = 'owned'
    rest = []
    for w in words[1:]:
        lw = w.lower()
        if lw in STATUS_WORDS:
            status = STATUS_WORDS[lw]
        if not make and lw in MAKES:
            make = MAKES[lw]
        elif lw not in FOLDER_NOISE and not model:
            model = _model(w) or (w.upper() if len(w) <= 4 else w.title())
            rest.append(w)
    if not make:
        return None
    if not model:
        votes = Counter()
        for n in file_names:
            for w in re.split(r'[^A-Za-z0-9\-]+', os.path.splitext(n)[0]):
                mm = _model(w) if len(w) > 2 and not w.isdigit() else None
                if mm:
                    votes[mm] += 1
        model = votes.most_common(1)[0][0] if votes else None
    name = ' '.join(str(x) for x in (year, make, model) if x)
    return {'name': name, 'year': year, 'make': make, 'model': model, 'folder': folder, 'status': status}


def folder_hint(rel_dir):
    low = rel_dir.lower()
    if 'service' in low:
        return 'service'
    if 'accident' in low or 'collision' in low:
        return 'accident'
    return None


def pdf_text(path, timeout=40):
    """The text layer of a PDF (empty for a scan), and its page count."""
    if not shutil.which('pdftotext'):
        return '', None
    try:
        out = subprocess.run(['pdftotext', '-layout', '-q', path, '-'], capture_output=True, timeout=timeout).stdout
    except (subprocess.TimeoutExpired, OSError):
        return '', None
    text = out.decode('utf-8', 'replace')
    pages = text.count('\f') or None
    text = text.replace('\f', '\n\f\n')
    return (text if text.strip() else ''), pages


def guess_amounts(text):
    """(total cost, odometer) found in a receipt's text, when it has some; else Nones."""
    cost = miles = None
    m = re.findall(r'(?i)(?:grand\s+total|total\s+due|amount\s+due|invoice\s+total|total)\s*[:$]*\s*\$?\s*([\d,]+\.\d{2})', text)
    if m:
        cost = float(m[-1].replace(',', ''))
    m = re.search(r'(?i)(?:odometer|mileage|miles\s+in|milage)\s*(?:in)?\s*[:#]?\s*([\d,]{3,7})', text)
    if m:
        miles = int(m[1].replace(',', ''))
    return cost, miles


def pretty_title(name):
    s = os.path.splitext(name)[0]
    s = re.sub(r'[_]+', ' ', s).strip()
    return s


def scan(store, root, extract=True, log=print):
    """Bring the dashboard up to date with the folder at `root`. Returns counts of what changed."""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise SystemExit(f'no records folder at {root}')
    counts = Counter()
    present = set()
    vehicles = {}
    for top in sorted(os.listdir(root)):
        full = os.path.join(root, top)
        if not os.path.isdir(full) or top.startswith('.'):
            continue
        names = [f for _, _, fs in os.walk(full) for f in fs]
        guess = parse_folder(top, names)
        if not guess:
            continue
        v = store.vehicle_by_folder(top)
        if not v:
            v = store.save_vehicle(guess)
            counts['vehicles'] += 1
            log(f'new vehicle: {v["name"]}')
        vehicles[top] = v

    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        rel_dir = os.path.relpath(dirpath, root)
        top = rel_dir.split(os.sep)[0] if rel_dir != '.' else None
        veh = vehicles.get(top)
        for f in sorted(files):
            ext = os.path.splitext(f)[1].lower()
            if f.lower() in SKIP_NAMES or f.startswith('.') or ext not in FILE_EXT or f.endswith('.part'):
                continue
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, root)
            present.add(rel)
            st = os.stat(full)
            old = store.document_by_path(rel)
            if old and old['size'] == st.st_size and abs((old['mtime'] or 0) - st.st_mtime) < 1:
                continue
            vid = veh['id'] if veh else _match_vehicle(store, f)
            year = (veh or {}).get('year') or (store.vehicle(vid) or {}).get('year') if vid else None
            when = guess_date(f, year)
            if not when and rel_dir != '.':
                # the date may be on the folder: Apr_2023/, 01262015_auto_accident/
                for part in reversed(rel_dir.split(os.sep)[1:] if veh else rel_dir.split(os.sep)):
                    when = guess_date(part, year)
                    if when:
                        break
            kinds = classify(f, folder_hint(rel_dir))
            text, pages = pdf_text(full) if extract and ext == '.pdf' else ('', None)
            did, new = store.upsert_document({
                'path': rel, 'vehicle_id': vid, 'kind': kinds[0][0], 'date': when, 'title': pretty_title(f),
                'size': st.st_size, 'mtime': st.st_mtime, 'pages': pages, 'text': text})
            counts['documents_new' if new else 'documents_changed'] += 1
            if veh and kinds[0][1] == 'VIN history report' and not veh.get('vin'):
                veh = store.save_vehicle({'id': veh['id'], 'vin': os.path.splitext(f)[0][:17].upper()})
                vehicles[top] = veh
            if new:
                cost, miles = guess_amounts(text) if text else (None, None)
                for kind, title in kinds:
                    if kind not in EVENT_KINDS:
                        continue
                    same = _same_event(store, vid, kind, title, when)
                    if same:
                        store.link_doc(same['id'], did)
                        upd = {}
                        if when and (not same['date'] or (len(when) > len(same['date']) and when.startswith(same['date']))
                                     or (kind in ('purchase', 'accident') and len(when) >= len(same['date']) and when < same['date'])):
                            upd['date'] = when
                        if cost and not same['cost']:
                            upd['cost'] = cost
                        if upd:
                            store.save_event({'id': same['id'], **upd})
                        counts['merged'] += 1
                        continue
                    if title == 'Plates turned in' and vid and (store.vehicle(vid) or {}).get('status') == 'owned':
                        # plates go back when a car is gone; the date is when, if the name gives one
                        store.save_vehicle({'id': vid, 'status': 'other', **({'disposed': when} if when else {})})
                    store.save_event({'vehicle_id': vid, 'kind': kind, 'date': when, 'title': title,
                                      'cost': cost if kind == kinds[0][0] else None, 'odometer': miles,
                                      'doc_id': did, 'needs_review': 1})
                    counts['events'] += 1
    store.mark_missing(present)
    _fill_vehicle_dates(store)
    store.set_setting('last_scan', {'root': root, 'counts': dict(counts)})
    return dict(counts)


ONE_PER_CAR = {'purchase', 'title', 'sale'}


def _same_event(store, vid, kind, title, when):
    """An existing record a new document belongs to rather than starting its own: the purchase,
    title or sale of the same car; another accident document within two months; or the same kind
    of record on the same day (an invoice in three parts, tires labor and tires parts)."""
    from .dues import parse
    d = parse(when)
    best = None
    for e in store.events():
        if e['vehicle_id'] != vid or e['kind'] != kind or not e.get('needs_review'):
            continue
        ed = parse(e['date'])
        if kind in ONE_PER_CAR and vid:
            return e
        if kind == 'accident' and (not d or not ed or abs((d - ed).days) <= 62):
            return e
        if kind == 'loan' and e['title'] != title:
            continue
        if when and e['date'] and len(when) == 10 and when == e['date']:
            best = e
    return best


def _match_vehicle(store, name):
    """A loose file (not in a car's folder) belongs to a car when its name has the car's year and
    model, like `1998 Honda CR-V Owners Manual.pdf`."""
    low = re.sub(r'[^a-z0-9]', '', name.lower())
    for v in store.vehicles():
        if v.get('year') and v.get('model'):
            if str(v['year']) in low and re.sub(r'[^a-z0-9]', '', v['model'].lower()) in low:
                return v['id']
    return None


def _fill_vehicle_dates(store):
    """When a car has no bought or disposed date yet, take them from its purchase and sale records."""
    evs = store.events()
    for v in store.vehicles():
        mine = [e for e in evs if e['vehicle_id'] == v['id'] and e['date']]
        upd = {}
        buys = sorted(e['date'] for e in mine if e['kind'] == 'purchase')
        sells = sorted(e['date'] for e in mine if e['kind'] == 'sale')
        if not v.get('acquired') and buys:
            upd['acquired'] = buys[0]
        if not v.get('disposed') and sells:
            upd['disposed'] = sells[-1]
        if upd:
            store.save_vehicle({'id': v['id'], **upd})
