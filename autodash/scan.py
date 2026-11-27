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
so you can fill in the cost, mileage and anything the name could not say. Text, when a PDF has
some, is searchable. Scans (PDFs with no text, and photos) are read with OCR afterwards when
tesseract is installed (see ocr_pending), which also finds pages scanned sideways or upside down.
"""

import calendar
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from datetime import date, timedelta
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


OCR_EXT = {'.pdf', '.jpg', '.jpeg', '.png', '.tif', '.tiff'}
OCR_PAGES = 20   # the first pages of a long scan are read; the rest stay found by name


def ocr_available():
    return bool(shutil.which('tesseract') and shutil.which('pdftoppm'))


def _tess(img, *args, timeout=120):
    try:
        r = subprocess.run(['tesseract', img, '-', '--dpi', '200', *args], capture_output=True, timeout=timeout)
        return r.stdout.decode('utf-8', 'replace')
    except (subprocess.TimeoutExpired, OSError):
        return ''


def page_rotation(img):
    """How far (degrees clockwise) a page image has to be turned to be upright: 0 when it already
    is, or when there is too little text to tell."""
    out = _tess(img, '--psm', '0', timeout=60)
    m = re.search(r'Rotate:\s*(\d+)', out)
    c = re.search(r'Orientation confidence:\s*([\d.]+)', out)
    return int(m[1]) % 360 if m and c and float(c[1]) >= 2 else 0


def ocr_file(path):
    """(text, rotation of each page, pages) of a scanned PDF or a photo, by OCR."""
    ext = os.path.splitext(path)[1].lower()
    with tempfile.TemporaryDirectory(prefix='autodash-ocr-') as tmp:
        if ext == '.pdf':
            try:
                subprocess.run(['pdftoppm', '-r', '200', '-gray', '-png', '-l', str(OCR_PAGES), path, os.path.join(tmp, 'p')],
                               capture_output=True, timeout=300)
            except (subprocess.TimeoutExpired, OSError):
                return '', [], None
            imgs = sorted(os.path.join(tmp, f) for f in os.listdir(tmp))
        else:
            imgs = [path]
        texts, rots = [], []
        for img in imgs:
            rots.append(page_rotation(img))
            texts.append(_tess(img, '--psm', '1', '-l', 'eng').strip())   # psm 1 turns the page itself before reading
    text = '\n\f\n'.join(texts)
    return (text if text.strip() else ''), rots, len(imgs) or None


def turned_pdf(path, rotations, dpi=120, max_pages=60):
    """A copy of a scanned PDF for viewing, each page turned by its rotation (the file is not changed)."""
    from .pdf import jpeg_pdf
    with tempfile.TemporaryDirectory(prefix='autodash-turn-') as tmp:
        try:
            subprocess.run(['pdftoppm', '-r', str(dpi), '-jpeg', '-jpegopt', 'quality=85', '-l', str(max_pages),
                            path, os.path.join(tmp, 'p')], capture_output=True, timeout=300)
        except (subprocess.TimeoutExpired, OSError):
            return None
        pages = []
        for i, f in enumerate(sorted(os.listdir(tmp))):
            with open(os.path.join(tmp, f), 'rb') as fh:
                pages.append((fh.read(), rotations[i] if i < len(rotations) else 0))
    return jpeg_pdf(pages, dpi) if pages else None


_OCR_LOCK = threading.Lock()   # one OCR at a time (an upload's, or the background pass's)


def ocr_one(store, root, did, log=print):
    """OCR one document if it is a scan not read yet, and learn what its text says. True if read."""
    with _OCR_LOCK:
        d = store.document(did)
        full = os.path.join(root, d['path']) if d else ''
        if (not d or d['ocr'] is not None or len((d['text'] or '').strip()) >= 20 or d['missing']
                or os.path.splitext(d['path'])[1].lower() not in OCR_EXT or not os.path.isfile(full)):
            return False
        text, rots, pages = ocr_file(full)
        store.set_ocr(did, text, rots, pages)
        log(f'OCR: {d["path"]}' + (f' (turned {rots})' if any(rots) else ''))
        if text:
            learn_from_text(store, d, text)
        return True


def ocr_pending(store, root, log=print):
    """OCR every scan in the records folder that hasn't been yet, one at a time (each is kept as it
    is done, so stopping part way loses nothing). Returns how many were read."""
    if not ocr_available():
        return 0
    return sum(ocr_one(store, root, d['id'], log) for d in store.ocr_todo())


# What a document's text says it is. Each match counts; the kind with the most wins. Unlike a file
# name, a receipt's text says many things ("receipt", "DMV"), so these look for what only that
# kind of paper says.
TEXT_RULES = [
    (r'inspection (?:report|result|station|sticker|type|date)|emissions|safety (?:inspection|result)', 'inspection', 'State inspection'),
    (r'oil (?:change|filter)|synthetic|\blube\b|\b[05]w-?[1-4]0\b', 'service', 'Oil change'),
    (r'\btires?\b|alignment|mount (?:and|&) balance|tread', 'service', 'Tires'),
    (r'\bbrakes?\b|rotors?\b|brake pads?', 'service', 'Brakes'),
    (r'registration (?:renewal|fee|certificate|expires)|vehicle registration|renew(?:al)? notice', 'registration', 'Registration'),
    (r'insurance (?:company|policy|card|id)|policy (?:number|period)|premium|declarations|policyholder', 'insurance', 'Insurance'),
    (r'lien (?:release|holder)|\bloan\b|finance charge|amount financed|payoff|credit application', 'loan', 'Financing'),
    (r'extended (?:warranty|service)|service contract|contract obligor|coverage term', 'warranty', 'Warranty / protection'),
    (r'certificate of title', 'title', 'Title'),
    (r'gallons|unleaded|price ?/ ?gal|\bpump\b', 'fuel', 'Fuel'),
    (r'\btolls?\b|e-?z ?pass|parking', 'tolls', 'Tolls & parking'),
    (r'car ?wash|detailing', 'wash', 'Wash & detail'),
    (r'bill of sale|buyer.?s guide|purchase agreement|odometer disclosure|retail installment', 'purchase', 'Purchase'),
    (r'collision|\bclaim\b|body shop|deductible|estimate of repair', 'accident', 'Accident / repair'),
    (r'autozone|advance auto|napa|o.?reilly|part (?:no|number|#)', 'parts', 'Parts & accessories'),
    (r'\blabor\b|repair order|invoice|technician|service advisor', 'service', 'Service'),
]


def classify_text(text):
    """(kind, title) a document's text points to, or None."""
    low = text.lower()
    scores = [(len(re.findall(rx, low)), kind, title) for rx, kind, title in TEXT_RULES]
    best, score = None, 0
    for n, kind, title in scores:
        if n > score:
            best, score = (kind, title), n
    if best == ('service', 'Service'):   # "invoice" all over an oil-change receipt: the oil change says more
        specific = [(n, k, t) for n, k, t in scores if k == 'service' and t != 'Service' and n]
        if specific:
            n, k, t = max(specific, key=lambda x: x[0])
            best = (k, t)
    return best


def labeled_date(text):
    """A date the text names as the document's own ("Date:", "Invoice Date", "Inspection Date"), not
    any date in it (a vehicle history report is full of other people's dates)."""
    for m in re.finditer(r'(?i)\b(?:invoice|service|inspection|repair|order|transaction|purchase|sale|issue|effective|print)?\s*date\s*[:\-]?\s*', text):
        if re.search(r'(?i)(?:contract|birth|due|expiration|prod\.?|production|deliv\.?|delivery|in-?serv)\s*$', text[max(0, m.start() - 15):m.start() + len(m[0].split('ate')[0]) - 1]):
            continue
        d = _date_near(text, m.end())
        if d:
            return d
    return None


def _date_near(text, pos, future=False):
    """A whole date starting within a few words of pos (one cut short at a window's edge doesn't count)."""
    window = text[pos:pos + 60]
    first = re.search(r'\d{1,4}[/-]\d|[A-Za-z]{3}[a-z]*\.? \d{1,2},? \d{4}', window)
    if not first or first.start() > 25:
        return None
    return text_date(window[first.start():], future=future)


def text_expires(text):
    """The expiration date a sticker, registration or policy gives ("Expiration Date: 04/30/2027")."""
    for m in re.finditer(r'(?i)(?:expiration|expires|expiry|exp\.|valid\s+(?:until|thru|through))\s*(?:date|on)?\s*[:\-]?\s*', text):
        d = _date_near(text, m.end(), future=True)
        if d:
            return d
    return None


def text_date(text, today=None, future=False):
    """The first date in a document's text that isn't in the future (a receipt's next-service date
    is), or with future=True the first date of any kind."""
    latest = date(2100, 1, 1) if future else (today or date.today()) + timedelta(days=1)
    mon = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
    rx = (r'(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})(?![\d/])'      # 04/29/2026, 4-29-26
          r'|(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)'                        # 2026-04-29
          r'|\b([A-Za-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})\b')               # Apr 29, 2026 / April 29 2026
    for m in re.finditer(rx, text):
        try:
            if m[1]:
                y = int(m[3]) + (2000 if len(m[3]) == 2 and int(m[3]) < 70 else 1900 if len(m[3]) == 2 else 0)
                d = date(y, int(m[1]), int(m[2]))
            elif m[4]:
                d = date(int(m[4]), int(m[5]), int(m[6]))
            elif m[7].lower() in mon:
                d = date(int(m[9]), mon[m[7].lower()], int(m[8]))
            else:
                continue
        except ValueError:
            continue
        if date(1980, 1, 1) <= d <= latest:
            return d.isoformat()
    return None


def learn_from_text(store, doc, text):
    """What a scan's text says that its name did not: the date and kind of a document no one has
    filed by hand, the cost and mileage of its records, and a record (waiting in Needs review) for a
    document that has none, such as a photo of a receipt called IMG_4419.jpg."""
    cost, miles = guess_amounts(text)
    when, kind, title = _doc_guess(store, doc, text)
    evs = [e for e in store.events() if doc['id'] in e['docs']]
    for e in evs:
        if e['doc_id'] == doc['id']:
            _fill_event(store, e, text)
    if evs or not title or kind not in EVENT_KINDS:
        return
    same = _same_event(store, doc['vehicle_id'], kind, title, when)   # the second page of the same receipt
    if same:
        store.link_doc(same['id'], doc['id'])
        upd = {k: v for k, v in (('cost', cost), ('odometer', miles)) if v and same.get(k) is None}
        if upd:
            store.save_event({'id': same['id'], **upd})
    else:
        vals = {'kind': kind, 'title': title, 'date': when, 'cost': cost, 'odometer': miles}
        store.save_event({'vehicle_id': doc['vehicle_id'], **vals, 'doc_id': doc['id'], 'needs_review': 1},
                         guessed=[k for k, v in vals.items() if v is not None])   # all of it from the text


def _doc_guess(store, doc, text):
    """(date, kind, title-or-None) a document's text gives it, also kept on the document when no one
    has filed it by hand. The kind only when its name said nothing (img1.jpg, not course_cert.pdf)."""
    when = (doc['date'] if not doc.get('guessed') else None) or labeled_date(text) or text_date(text)
    found = classify_text(text) if classify(os.path.basename(doc['path']))[0] == ('other', 'Document') else None
    kind, title = found or (doc['kind'], None)
    if not doc.get('filed') and (when != doc['date'] or kind != doc['kind']):
        store.guess_document(doc['id'], date=when, kind=kind)
    return when, kind, title


EXPIRING = {'inspection', 'registration', 'insurance', 'warranty'}


def _fill_event(store, e, text):
    """Read a record waiting in Needs review from its main document's text (not its other papers: an
    accident's include a rental car's mileage): the cost, mileage, a date the text names as its own,
    an expiry for a sticker, registration or policy, and for a record made from the text alone, its
    kind. Blanks are filled; a field read from text before is read again, so a better reading corrects
    it, even to nothing; anything a person entered is never changed. True if anything changed."""
    if not e.get('needs_review') or not text or not e.get('doc_id'):
        return False
    guessed = set(json.loads(e.get('guessed') or '[]'))
    cost, miles = guess_amounts(text)
    if cost and any(x['doc_id'] == e['doc_id'] and x['id'] < e['id'] for x in store.events()):
        cost = None   # one receipt for an inspection and an oil change: its total is on the first record only
    history = re.search(r'(?i)vehicle history report|carfax|autocheck', text[:2000])   # the dates are of its past
    found = {'cost': cost, 'odometer': miles, 'date': None if history else labeled_date(text),
             'expires': text_expires(text) if e['kind'] in EXPIRING and e['title'] != 'Plates turned in' else None}
    if 'kind' in guessed:
        found['kind'], found['title'] = classify_text(text) or (None, None)
        found['date'] = found['date'] or text_date(text)
    upd = {}
    for k, v in found.items():
        if v is not None and e.get(k) is None:
            upd[k] = v
            guessed.add(k)
        elif k in guessed and v != e.get(k) and not (v is None and k in ('kind', 'title')):
            upd[k] = v
            if v is None:
                guessed.discard(k)
    if upd:
        store.save_event({'id': e['id'], **upd}, guessed=guessed)
    return bool(upd)


def fill_from_text(store):
    """Read every record waiting in Needs review from its document's text again (PDFs with text, and
    scans already read by OCR), and the date and kind of documents whose text gave them. Cheap: run
    after every scan, so better reading rules correct earlier guesses on their own. Returns how many
    records changed."""
    docs = {d['id']: d for d in store.documents_text()}
    for d in docs.values():
        if d['guessed'] and not d['filed']:
            _doc_guess(store, d, d['text'])
    return sum(_fill_event(store, e, docs[e['doc_id']]['text']) for e in store.events()
               if e.get('needs_review') and e.get('doc_id') in docs)


def jpeg_orientation(data):
    """Degrees clockwise a camera photo is meant to be turned (its EXIF orientation), else 0."""
    i = 2
    while i < len(data) - 4 and data[i] == 0xFF:
        marker, n = data[i + 1], int.from_bytes(data[i + 2:i + 4], 'big')
        if marker == 0xE1 and data[i + 4:i + 10] == b'Exif\0\0':
            t = data[i + 10:i + 2 + n]
            bo = 'little' if t[:2] == b'II' else 'big'
            ifd = int.from_bytes(t[4:8], bo)
            for k in range(int.from_bytes(t[ifd:ifd + 2], bo)):
                e = t[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
                if int.from_bytes(e[:2], bo) == 0x0112:
                    return {3: 180, 6: 90, 8: 270}.get(int.from_bytes(e[8:10], bo), 0)
            return 0
        if marker == 0xDA:
            break
        i += 2 + n
    return 0


def photo_pdf(data):
    """A photo (JPEG bytes) as a one-page PDF holding the very same image, turned upright: by its
    text when OCR can tell, else by the camera's orientation."""
    from .pdf import jpeg_pdf, jpeg_size
    w, h, _ = jpeg_size(data)
    rot = 0
    if shutil.which('tesseract'):
        with tempfile.NamedTemporaryFile(suffix='.jpg') as f:
            f.write(data)
            f.flush()
            rot = page_rotation(f.name)
    return jpeg_pdf([(data, rot or jpeg_orientation(data))], max(72, max(w, h) / 11))   # long side 11 inches


def guess_amounts(text):
    """(total cost, odometer) found in a receipt's text, when it has some; else Nones."""
    cost = miles = None
    m = re.findall(r'(?i)(?:grand\s+total|total\s+due|amount\s+due|invoice\s+total|total)\s*[:$]*\s*\$?\s*([\d,]+\.\d{2})', text)
    if m:
        cost = float(m[-1].replace(',', ''))
    else:
        # no total line, but only one amount on the page (an inspection fee in a table)
        found = {a.replace(',', '') for a in re.findall(r'\$\s?([\d,]+\.\d{2})', text)}
        if len(found) == 1:
            cost = float(found.pop())
    for m in re.finditer(r'(?i)(?:odometer|mileage|miles\s+in|milage)\s*(?:in)?\s*[:#]?\s*([\d,]{3,7})', text):
        # "Maximum Existing Mileage 50,000", "50,000 miles or less": a contract's limit, not a reading
        if re.search(r'(?i)max|limit|up to|existing|under', text[max(0, m.start() - 25):m.start()]) or \
                re.match(r'(?i)\s*(?:miles)?\s*or (?:less|fewer)', text[m.end():m.end() + 20]):
            continue
        miles = int(m[1].replace(',', ''))
        break
    if miles is None:
        # a shop receipt's table: MILES IN | MILES OUT headings, then 66736 | 66739 further on
        h = re.search(r'(?i)miles\s*in', text)
        if h:
            for p in re.finditer(r'(?<![\d,])(?=(\d[\d,]{2,8})\s*[|\]\[]?\s*(\d[\d,]{2,8})(?![\d,/]))', text[h.end():h.end() + 400]):
                a, b = int(p[1].replace(',', '')), int(p[2].replace(',', ''))
                if a >= 100 and 0 <= b - a <= 100:
                    miles = a
                    break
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
                    c = cost if kind == kinds[0][0] else None
                    store.save_event({'vehicle_id': vid, 'kind': kind, 'date': when, 'title': title,
                                      'cost': c, 'odometer': miles, 'doc_id': did, 'needs_review': 1},
                                     guessed=[k for k, v in (('cost', c), ('odometer', miles)) if v])
                    counts['events'] += 1
    store.mark_missing(present)
    _fill_vehicle_dates(store)
    if extract:
        counts['filled'] = fill_from_text(store)
        if not counts['filled']:
            del counts['filled']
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
