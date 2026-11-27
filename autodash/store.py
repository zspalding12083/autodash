"""SQLite storage: vehicles, events (service, inspection, registration, purchase, sale...) and
documents (the original files, with any text found in them, searchable with FTS5)."""

import json
import re
import sqlite3
import threading
from datetime import date

# Every kind of record kept for a vehicle. The order is the order they are shown in.
KINDS = {
    'service': 'Service',
    'inspection': 'Inspection',
    'registration': 'Registration',
    'purchase': 'Purchase',
    'sale': 'Sale / disposal',
    'title': 'Title',
    'loan': 'Loan / lien',
    'insurance': 'Insurance',
    'accident': 'Accident / repair',
    'warranty': 'Warranty / contract',
    'fuel': 'Fuel',
    'tolls': 'Tolls & parking',
    'wash': 'Wash & detail',
    'parts': 'Parts & accessories',
    'tax': 'Taxes & fees',
    'mileage': 'Odometer reading',
    'other': 'Other',
}
STATUSES = ('owned', 'sold', 'traded', 'scrapped', 'totaled', 'other')

VEHICLE_FIELDS = ('name', 'year', 'make', 'model', 'trim', 'vin', 'plate', 'state', 'color', 'owner', 'folder',
                  'status', 'acquired', 'acquired_price', 'acquired_from', 'acquired_miles',
                  'disposed', 'disposed_price', 'disposed_to', 'disposed_miles',
                  'oil_miles', 'oil_months', 'notes')
EVENT_FIELDS = ('vehicle_id', 'kind', 'date', 'expires', 'odometer', 'vendor', 'title', 'items', 'cost', 'gallons', 'partial',
                'result', 'notes', 'doc_id', 'needs_review')
TRIP_FIELDS = ('vehicle_id', 'date', 'end_date', 'purpose', 'origin', 'destination', 'start_odometer',
               'end_odometer', 'miles', 'round_trip', 'reason', 'notes')
PURPOSES = ('work', 'personal', 'medical', 'charity', 'moving')
NUM_FIELDS = {'start_odometer', 'end_odometer', 'miles', 'round_trip', 'gallons', 'partial', 'year', 'acquired_price', 'acquired_miles', 'disposed_price', 'disposed_miles', 'oil_miles',
              'oil_months', 'odometer', 'cost', 'vehicle_id', 'doc_id', 'needs_review'}
DATE_RE = re.compile(r'^\d{4}(-\d{2}(-\d{2})?)?$')

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles(
  id INTEGER PRIMARY KEY, name TEXT, year INTEGER, make TEXT, model TEXT, trim TEXT, vin TEXT, plate TEXT,
  state TEXT, color TEXT, owner TEXT, folder TEXT UNIQUE, status TEXT DEFAULT 'owned',
  acquired TEXT, acquired_price REAL, acquired_from TEXT, acquired_miles INTEGER,
  disposed TEXT, disposed_price REAL, disposed_to TEXT, disposed_miles INTEGER,
  oil_miles INTEGER, oil_months INTEGER, notes TEXT);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, vehicle_id INTEGER, kind TEXT, date TEXT, title TEXT,
  size INTEGER, mtime REAL, pages INTEGER, text TEXT, missing INTEGER DEFAULT 0, filed INTEGER DEFAULT 0,
  ocr INTEGER, rotate TEXT, guessed INTEGER);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, vehicle_id INTEGER, kind TEXT NOT NULL, date TEXT, expires TEXT, odometer INTEGER,
  vendor TEXT, title TEXT, items TEXT, cost REAL, gallons REAL, partial INTEGER DEFAULT 0, result TEXT, notes TEXT, doc_id INTEGER,
  needs_review INTEGER DEFAULT 0, created TEXT, guessed TEXT);
CREATE INDEX IF NOT EXISTS ev_vehicle ON events(vehicle_id);
CREATE INDEX IF NOT EXISTS ev_doc ON events(doc_id);
CREATE TABLE IF NOT EXISTS event_docs(event_id INTEGER NOT NULL, doc_id INTEGER NOT NULL, PRIMARY KEY(event_id, doc_id));
CREATE TABLE IF NOT EXISTS trips(
  id INTEGER PRIMARY KEY, vehicle_id INTEGER, date TEXT NOT NULL, end_date TEXT, purpose TEXT DEFAULT 'personal',
  origin TEXT, destination TEXT, start_odometer INTEGER, end_odometer INTEGER, miles REAL, round_trip INTEGER DEFAULT 0,
  reason TEXT, notes TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS trip_vehicle ON trips(vehicle_id);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(title, path, text, content='documents', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON documents BEGIN
  INSERT INTO docs_fts(rowid, title, path, text) VALUES (new.id, new.title, new.path, new.text); END;
CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON documents BEGIN
  INSERT INTO docs_fts(docs_fts, rowid, title, path, text) VALUES ('delete', old.id, old.title, old.path, old.text); END;
CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON documents BEGIN
  INSERT INTO docs_fts(docs_fts, rowid, title, path, text) VALUES ('delete', old.id, old.title, old.path, old.text);
  INSERT INTO docs_fts(rowid, title, path, text) VALUES (new.id, new.title, new.path, new.text); END;
"""


class ValidationError(ValueError):
    """Bad input from a person or a request: shown to them as is."""


def _clean(fields, data):
    out = {}
    for k in fields:
        if k not in data:
            continue
        v = data[k]
        if isinstance(v, str):
            v = v.strip()
            if v == '':
                v = None
        if v is not None and k in NUM_FIELDS:
            try:
                v = float(str(v).replace(',', '').replace('$', ''))
            except ValueError:
                raise ValidationError(f'{k.replace("_", " ")} must be a number')
            if k not in ('cost', 'acquired_price', 'disposed_price', 'miles', 'gallons'):
                v = int(v)
        if v is not None and k in ('date', 'expires', 'acquired', 'disposed', 'end_date') and not DATE_RE.match(v):
            raise ValidationError(f'{k}: use a date like 2025-10-20 (or 2025-10, or 2025)')
        out[k] = v
    return out


class Store:
    """One dashboard's database. Safe to share between the server's threads."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)
            # databases made before a column existed get it added
            have = {r['name'] for r in self.db.execute('PRAGMA table_info(events)')}
            if 'gallons' not in have:
                self.db.execute('ALTER TABLE events ADD COLUMN gallons REAL')
            if 'partial' not in have:
                self.db.execute('ALTER TABLE events ADD COLUMN partial INTEGER DEFAULT 0')
            if 'guessed' not in have:   # the fields read from a document's text, which a re-read may correct
                self.db.execute('ALTER TABLE events ADD COLUMN guessed TEXT')
            have = {r['name'] for r in self.db.execute('PRAGMA table_info(documents)')}
            for col, typ in (('ocr', 'INTEGER'), ('rotate', 'TEXT'), ('guessed', 'INTEGER')):
                if col not in have:
                    self.db.execute(f'ALTER TABLE documents ADD COLUMN {col} {typ}')
            self.db.commit()

    def close(self):
        self.db.close()

    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    # ---- settings ----------------------------------------------------------------------

    def setting(self, k, default=None):
        r = self._rows('SELECT v FROM settings WHERE k=?', (k,))
        return json.loads(r[0]['v']) if r else default

    def set_setting(self, k, v):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (k, json.dumps(v)))
            self.db.commit()

    # ---- vehicles ----------------------------------------------------------------------

    def vehicles(self):
        return self._rows('SELECT * FROM vehicles ORDER BY (status=\'owned\') DESC, COALESCE(acquired, year) DESC')

    def vehicle(self, vid):
        r = self._rows('SELECT * FROM vehicles WHERE id=?', (vid,))
        return r[0] if r else None

    def vehicle_by_folder(self, folder):
        r = self._rows('SELECT * FROM vehicles WHERE folder=?', (folder,))
        return r[0] if r else None

    def save_vehicle(self, data):
        v = _clean(VEHICLE_FIELDS, data)
        if 'status' in v and v['status'] not in STATUSES:
            raise ValidationError('status must be one of ' + ', '.join(STATUSES))
        # a car with a date it was sold or got rid of is no longer owned
        old = self.vehicle(data['id']) if data.get('id') else {}
        disposed = v['disposed'] if 'disposed' in v else (old or {}).get('disposed')
        status = v.get('status') or (old or {}).get('status') or 'owned'
        if disposed and status == 'owned':
            v['status'] = 'sold'
        with self.lock:
            vid = data.get('id')
            if vid:
                if not self.vehicle(vid):
                    raise ValidationError('no such vehicle')
                if v:
                    self.db.execute(f'UPDATE vehicles SET {",".join(k + "=?" for k in v)} WHERE id=?',
                                    (*v.values(), vid))
            else:
                if not (v.get('name') or v.get('make') or v.get('model')):
                    raise ValidationError('give the vehicle a name, make or model')
                cur = self.db.execute(f'INSERT INTO vehicles({",".join(v)}) VALUES({",".join("?" * len(v))})',
                                      tuple(v.values()))
                vid = cur.lastrowid
            self.db.commit()
        return self.vehicle(vid)

    def delete_vehicle(self, vid):
        """Remove a vehicle. Its events and documents stay, unassigned."""
        with self.lock:
            self.db.execute('UPDATE events SET vehicle_id=NULL WHERE vehicle_id=?', (vid,))
            self.db.execute('UPDATE documents SET vehicle_id=NULL WHERE vehicle_id=?', (vid,))
            self.db.execute('UPDATE trips SET vehicle_id=NULL WHERE vehicle_id=?', (vid,))
            self.db.execute('DELETE FROM vehicles WHERE id=?', (vid,))
            self.db.commit()

    # ---- events ------------------------------------------------------------------------

    def _with_docs(self, evs):
        links = {}
        for r in self._rows('SELECT event_id, doc_id FROM event_docs ORDER BY doc_id'):
            links.setdefault(r['event_id'], []).append(r['doc_id'])
        for e in evs:
            e['docs'] = links.get(e['id'], [])
        return evs

    def events(self):
        return self._with_docs(self._rows('SELECT * FROM events ORDER BY COALESCE(date, \'\') DESC, id DESC'))

    def event(self, eid):
        r = self._with_docs(self._rows('SELECT * FROM events WHERE id=?', (eid,)))
        return r[0] if r else None

    def link_doc(self, eid, did, on=True):
        with self.lock:
            if on:
                self.db.execute('INSERT OR IGNORE INTO event_docs VALUES(?,?)', (eid, did))
            else:
                self.db.execute('DELETE FROM event_docs WHERE event_id=? AND doc_id=?', (eid, did))
            self.db.commit()

    def save_event(self, data, guessed=None, person=False):
        """Add or change a record. `guessed` (a list of fields) replaces which of its fields were read from
        a document's text; `person` means a person entered `data`, so those fields are theirs from now on
        and no re-read changes them."""
        e = _clean(EVENT_FIELDS, data)
        if guessed is not None:
            e['guessed'] = json.dumps(sorted(set(guessed))) if guessed else None
        elif person and data.get('id'):
            old = self.event(data['id'])
            g = set(json.loads((old or {}).get('guessed') or '[]')) - set(data)
            e['guessed'] = json.dumps(sorted(g)) if g else None
        if 'kind' in e and e['kind'] not in KINDS:
            raise ValidationError('kind must be one of ' + ', '.join(KINDS))
        if e.get('vehicle_id') and not self.vehicle(e['vehicle_id']):
            raise ValidationError('no such vehicle')
        with self.lock:
            eid = data.get('id')
            if eid:
                if not self.event(eid):
                    raise ValidationError('no such record')
                if e:
                    self.db.execute(f'UPDATE events SET {",".join(k + "=?" for k in e)} WHERE id=?', (*e.values(), eid))
            else:
                if not e.get('kind'):
                    raise ValidationError('pick what kind of record this is')
                e.setdefault('needs_review', 0)
                e['created'] = date.today().isoformat()
                cur = self.db.execute(f'INSERT INTO events({",".join(e)}) VALUES({",".join("?" * len(e))})',
                                      tuple(e.values()))
                eid = cur.lastrowid
            if e.get('doc_id'):
                self.db.execute('INSERT OR IGNORE INTO event_docs VALUES(?,?)', (eid, e['doc_id']))
            ev = dict(self.db.execute('SELECT * FROM events WHERE id=?', (eid,)).fetchone())
            if ev['kind'] == 'sale' and ev['vehicle_id'] and ev['date'] and not ev['needs_review']:
                self._sold(ev)
            for did in data.get('docs') or []:
                self.db.execute('INSERT OR IGNORE INTO event_docs VALUES(?,?)', (eid, int(did)))
            self.db.commit()
        return self.event(eid)

    def _sold(self, ev):
        """A checked sale record of a car still marked owned: it is now sold (or scrapped), on that date."""
        v = self.vehicle(ev['vehicle_id'])
        if not v or v['status'] != 'owned':
            return
        scrapped = any(w in (ev['title'] or '').lower() for w in ('scrap', 'crush', 'junk', 'removed'))
        upd = {'status': 'scrapped' if scrapped else 'sold'}
        if not v['disposed']:
            upd['disposed'] = ev['date']
        if ev['cost'] is not None and v['disposed_price'] is None:
            upd['disposed_price'] = ev['cost']
        if ev['vendor'] and not v['disposed_to']:
            upd['disposed_to'] = ev['vendor']
        self.db.execute(f'UPDATE vehicles SET {",".join(k + "=?" for k in upd)} WHERE id=?', (*upd.values(), v['id']))

    def delete_event(self, eid):
        with self.lock:
            self.db.execute('DELETE FROM event_docs WHERE event_id=?', (eid,))
            self.db.execute('DELETE FROM events WHERE id=?', (eid,))
            self.db.commit()

    # ---- trips -------------------------------------------------------------------------

    def trips(self):
        return self._rows('SELECT * FROM trips ORDER BY date DESC, id DESC')

    def trip(self, tid):
        r = self._rows('SELECT * FROM trips WHERE id=?', (tid,))
        return r[0] if r else None

    def save_trip(self, data):
        t = _clean(TRIP_FIELDS, data)
        if t.get('purpose') and t['purpose'] not in PURPOSES:
            raise ValidationError('purpose must be one of ' + ', '.join(PURPOSES))
        if t.get('vehicle_id') and not self.vehicle(t['vehicle_id']):
            raise ValidationError('no such vehicle')
        a, b = t.get('start_odometer'), t.get('end_odometer')
        if a is not None and b is not None:
            if b < a:
                raise ValidationError('the ending odometer is less than the starting one')
            if t.get('miles') is None:
                t['miles'] = b - a
        with self.lock:
            tid = data.get('id')
            if tid:
                if not self.trip(tid):
                    raise ValidationError('no such trip')
                if t:
                    self.db.execute(f'UPDATE trips SET {",".join(k + "=?" for k in t)} WHERE id=?', (*t.values(), tid))
            else:
                if not t.get('date'):
                    raise ValidationError('give the date of the trip')
                if t.get('miles') is None:
                    raise ValidationError('give the miles, or the odometer at the start and end')
                t['created'] = date.today().isoformat()
                cur = self.db.execute(f'INSERT INTO trips({",".join(t)}) VALUES({",".join("?" * len(t))})', tuple(t.values()))
                tid = cur.lastrowid
            self.db.commit()
        return self.trip(tid)

    def delete_trip(self, tid):
        with self.lock:
            self.db.execute('DELETE FROM trips WHERE id=?', (tid,))
            self.db.commit()

    # ---- documents ---------------------------------------------------------------------

    def documents(self):
        return self._rows('SELECT id, path, vehicle_id, kind, date, title, size, pages, missing, filed, rotate, ocr, '
                          'length(COALESCE(text,\'\')) AS chars FROM documents ORDER BY COALESCE(date,\'\') DESC, path')

    def document(self, did, text=True):
        cols = '*' if text else 'id, path, vehicle_id, kind, date, title, size, mtime, pages, missing, filed, rotate, ocr'
        r = self._rows(f'SELECT {cols} FROM documents WHERE id=?', (did,))
        return r[0] if r else None

    def document_by_path(self, path):
        r = self._rows('SELECT id, path, vehicle_id, kind, date, title, size, mtime, pages, missing, filed '
                       'FROM documents WHERE path=?', (path,))
        return r[0] if r else None

    def upsert_document(self, d):
        """Add or refresh one document by its path. Returns (id, is_new)."""
        old = self.document_by_path(d['path'])
        cols = ('path', 'vehicle_id', 'kind', 'date', 'title', 'size', 'mtime', 'pages', 'text', 'missing', 'ocr', 'rotate', 'guessed')
        vals = {k: d.get(k) for k in cols}   # a changed file is read (and OCR'd) again: ocr and rotate start over
        vals['missing'] = 0
        with self.lock:
            if old:
                keep = {k: v for k, v in vals.items() if k not in ('vehicle_id', 'kind', 'date', 'title') or old.get('filed') == 0}
                self.db.execute(f'UPDATE documents SET {",".join(k + "=?" for k in keep)} WHERE id=?', (*keep.values(), old['id']))
                did, new = old['id'], False
            else:
                cur = self.db.execute(f'INSERT INTO documents({",".join(vals)}) VALUES({",".join("?" * len(vals))})',
                                      tuple(vals.values()))
                did, new = cur.lastrowid, True
            self.db.commit()
        return did, new

    def update_document(self, did, data):
        d = {k: data[k] for k in ('vehicle_id', 'kind', 'date', 'title') if k in data}
        d = {k: (v or None) for k, v in d.items()}
        if d.get('kind') and d['kind'] not in KINDS:
            raise ValidationError('unknown kind')
        if d.get('date') and not DATE_RE.match(d['date']):
            raise ValidationError('use a date like 2025-10-20')
        with self.lock:
            if d:
                d['filed'] = 1   # a person filed it: a rescan must not change it back
                self.db.execute(f'UPDATE documents SET {",".join(k + "=?" for k in d)} WHERE id=?', (*d.values(), did))
                self.db.commit()
        return self.document(did, text=False)

    def documents_text(self):
        """Every document that has text (its own, or found by OCR)."""
        return self._rows("SELECT id, path, kind, date, filed, guessed, text FROM documents WHERE length(trim(COALESCE(text,''))) >= 20")

    def ocr_todo(self):
        """Documents that may be scans and haven't been through OCR yet (the caller checks the file type)."""
        return self._rows("SELECT id, path FROM documents WHERE ocr IS NULL AND missing=0 AND length(trim(COALESCE(text,''))) < 20 "
                          "ORDER BY COALESCE(date,'') DESC")

    def set_ocr(self, did, text, rotate, pages=None):
        """Keep what OCR found: the text (searchable from now on) and how each page has to be turned to be upright."""
        with self.lock:
            self.db.execute('UPDATE documents SET ocr=1, text=?, rotate=?, pages=COALESCE(pages, ?) WHERE id=?',
                            (text or None, json.dumps(rotate) if any(rotate or []) else None, pages, did))
            self.db.commit()

    def guess_document(self, did, date=None, kind=None):
        """A date and kind found in a document's text, for a document no one has filed by hand. A date
        from its name stays; one read from its text before is read again."""
        with self.lock:
            self.db.execute('UPDATE documents SET date=CASE WHEN date IS NULL OR guessed=1 THEN ? ELSE date END, '
                            'kind=COALESCE(?, kind), guessed=1 WHERE id=? AND filed=0', (date, kind, did))
            self.db.commit()

    def rotate_document(self, did, by=90):
        """Turn every page of a document a quarter turn (clockwise) for viewing; the file is not changed."""
        d = self.document(did, text=False)
        if not d:
            raise ValidationError('no such document')
        rot = json.loads(d['rotate'] or '[]')
        rot += [rot[-1] if rot else 0] * max(0, (d['pages'] or 1) - len(rot))
        rot = [(r + by) % 360 for r in rot]
        with self.lock:
            self.db.execute('UPDATE documents SET rotate=? WHERE id=?', (json.dumps(rot) if any(rot) else None, did))
            self.db.commit()
        return self.document(did, text=False)

    def mark_missing(self, present_paths):
        with self.lock:
            rows = self.db.execute('SELECT id, path FROM documents').fetchall()
            for r in rows:
                self.db.execute('UPDATE documents SET missing=? WHERE id=?', (0 if r['path'] in present_paths else 1, r['id']))
            self.db.commit()

    # ---- search ------------------------------------------------------------------------

    def search(self, q):
        """Documents whose name or text matches, and records whose words do."""
        q = (q or '').strip()
        if not q:
            return {'documents': [], 'events': [], 'trips': []}
        words = re.findall(r'\w+', q)
        fts = ' '.join(f'"{w}"*' for w in words)
        docs = []
        if fts:
            with self.lock:
                docs = [dict(r) for r in self.db.execute(
                    "SELECT d.id, d.path, d.title, d.date, d.kind, d.vehicle_id, "
                    "snippet(docs_fts, 2, '[[', ']]', ' … ', 12) AS snip "
                    "FROM docs_fts JOIN documents d ON d.id=docs_fts.rowid WHERE docs_fts MATCH ? "
                    "ORDER BY rank LIMIT 50", (fts,))]
        like = f'%{q}%'
        evs = self._with_docs(self._rows("SELECT * FROM events WHERE title LIKE ? OR vendor LIKE ? OR items LIKE ? OR notes LIKE ? "
                         "OR date LIKE ? ORDER BY date DESC LIMIT 100", (like,) * 5))
        trips = self._rows("SELECT * FROM trips WHERE origin LIKE ? OR destination LIKE ? OR reason LIKE ? OR notes LIKE ? "
                           "ORDER BY date DESC LIMIT 100", (like,) * 4)
        return {'documents': docs, 'events': evs, 'trips': trips}

    def summary(self):
        from .dues import dues, fuel_stats, mileage
        vehicles, events, trips = self.vehicles(), self.events(), self.trips()
        settings = self.settings()
        return {'vehicles': vehicles, 'events': events, 'trips': trips, 'documents': self.documents(),
                'dues': dues(vehicles, events, settings, trips), 'mileage': mileage(vehicles, events, trips), 'fuel': fuel_stats(vehicles, events),
                'settings': settings, 'kinds': KINDS, 'statuses': STATUSES, 'purposes': PURPOSES,
                'last_scan': self.setting('last_scan')}

    DEFAULTS = {'inspection_months': 12, 'registration_months': 24, 'oil_months': 6, 'oil_miles': 5000,
                'soon_days': 30, 'mileage_rates': {'2024': 0.67, '2025': 0.70, '2026': 0.70}}

    def settings(self):
        out = dict(self.DEFAULTS)
        out.update(self.setting('prefs', {}) or {})
        return out

    def save_settings(self, data):
        cur = self.setting('prefs', {}) or {}
        for k in self.DEFAULTS:
            if k in data:
                v = data[k]
                if k == 'mileage_rates':
                    if not isinstance(v, dict):
                        raise ValidationError('mileage rates must be {year: rate}')
                    v = {str(y): float(r) for y, r in v.items() if r not in (None, '')}
                else:
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        raise ValidationError(f'{k.replace("_", " ")} must be a whole number')
                cur[k] = v
        self.set_setting('prefs', cur)
        return self.settings()
