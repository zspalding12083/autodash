"""HTTP server and JSON API. Python stdlib only.

There are no accounts: anyone who can reach the dashboard can use it, so it listens on this
computer only unless started with --host 0.0.0.0. Requests that change something must come from
the dashboard's own page, and the page must be asked for by an address or a local name (see
host_ok), so a website can't reach it through a look-alike domain (DNS rebinding). The records
folder is only written to when a file is added from the page (into its vehicle's sub-folder,
never over an existing file).
"""

import csv
import io
import ipaddress
import re
import json
import os
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from .store import Store, ValidationError

STATIC = os.path.join(os.path.dirname(__file__), 'static')
MAX_BODY = 2 * 1024 * 1024
MAX_UPLOAD = 100 * 1024 * 1024
UPLOAD_EXT = {'.pdf', '.jpg', '.jpeg', '.png', '.heic', '.tif', '.tiff', '.xlsx', '.xls', '.csv', '.doc', '.docx', '.txt'}
FILE_TYPES = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
              '.heic': 'image/heic', '.tif': 'image/tiff', '.tiff': 'image/tiff', '.txt': 'text/plain; charset=utf-8',
              '.csv': 'text/csv; charset=utf-8',
              '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
              '.xls': 'application/vnd.ms-excel', '.doc': 'application/msword',
              '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}
INLINE = {'.pdf', '.jpg', '.jpeg', '.png', '.txt'}


def host_ok(host, allow=()):
    """May a request with this Host header be answered? An IP address, a name with no dots, a
    local-only name (.local, .lan, .home.arpa, .internal, .localhost, .test, .home) or a name given
    with --allow-host."""
    h = (host or '').strip().lower()
    if not h:
        return True
    name = h[1:h.index(']')] if h.startswith('[') and ']' in h else h.rsplit(':', 1)[0] if h.count(':') == 1 else h
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    name = name.rstrip('.')
    return ('.' not in name or name.endswith(('.local', '.lan', '.home.arpa', '.internal', '.localhost', '.test', '.home'))
            or name in {a.strip().lower() for a in allow})


def trips_csv(store, year=None, purpose=None):
    vehicles = {v['id']: v['name'] for v in store.vehicles()}
    rates = store.settings().get('mileage_rates', {})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['Date', 'End date', 'Vehicle', 'Purpose', 'From', 'To', 'Reason', 'Start odometer', 'End odometer',
                'Miles', 'Rate', 'Amount', 'Notes'])
    total = 0
    for t in sorted(store.trips(), key=lambda t: t['date']):
        if year and not t['date'].startswith(str(year)):
            continue
        if purpose and t['purpose'] != purpose:
            continue
        rate = rates.get(t['date'][:4]) if t['purpose'] == 'work' else None
        amt = round((t['miles'] or 0) * rate, 2) if rate else None
        total += amt or 0
        w.writerow([t['date'], t['end_date'] or '', vehicles.get(t['vehicle_id'], ''), t['purpose'], t['origin'] or '',
                    t['destination'] or '', t['reason'] or '', t['start_odometer'] or '', t['end_odometer'] or '',
                    t['miles'], rate or '', f'{amt:.2f}' if amt is not None else '', t['notes'] or ''])
    if total:
        w.writerow(['', '', '', '', '', '', '', '', '', '', 'Total', f'{total:.2f}', ''])
    return buf.getvalue().encode('utf-8-sig')


def costs_csv(store, year=None, vehicle=None):
    """Every record with a cost (not the price paid or got for a car), for a spreadsheet or taxes."""
    from .store import KINDS
    vehicles = {v['id']: v['name'] for v in store.vehicles()}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['Date', 'Vehicle', 'Category', 'What', 'Shop / company', 'Odometer', 'Gallons', 'Cost', 'Notes'])
    total = 0
    for e in sorted(store.events(), key=lambda e: e['date'] or ''):
        if e['cost'] is None or e['kind'] in ('purchase', 'sale'):
            continue
        if year and not (e['date'] or '').startswith(str(year)):
            continue
        if vehicle and str(e['vehicle_id']) != str(vehicle):
            continue
        total += e['cost']
        w.writerow([e['date'] or '', vehicles.get(e['vehicle_id'], ''), KINDS.get(e['kind'], e['kind']), e['title'] or '',
                    e['vendor'] or '', e['odometer'] or '', e['gallons'] or '', f"{e['cost']:.2f}", e['notes'] or ''])
    w.writerow(['', '', '', '', '', '', 'Total', f'{total:.2f}', ''])
    return buf.getvalue().encode('utf-8-sig')


def make_handler(store, records_dir, title='Auto Records', allow_hosts=(), rescan=None):
    records_dir = os.path.abspath(records_dir) if records_dir else None
    _turned = {}   # the last few sideways scans shown turned upright

    class Handler(BaseHTTPRequestHandler):
        server_version = 'autodash'

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype='application/json; charset=utf-8', extra=None):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'SAMEORIGIN')
            self.send_header('Referrer-Policy', 'no-referrer')
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _err(self, code, msg):
            self._send(code, {'error': msg})

        def _json(self):
            n = int(self.headers.get('Content-Length') or 0)
            if n > MAX_BODY:
                raise ValidationError('request too large')
            try:
                return json.loads(self.rfile.read(n) or b'{}') if n else {}
            except json.JSONDecodeError:
                raise ValidationError('body must be JSON')

        def _same_origin(self):
            origin = self.headers.get('Origin')
            if origin is None:
                # a page always sends Origin on POST/DELETE; scripts (curl) may not, and must say so
                return self.headers.get('X-Autodash') == '1'
            return urlparse(origin).netloc == self.headers.get('Host')

        def _route(self, method):
            u = urlparse(self.path)
            parts = [p for p in u.path.split('/') if p]
            qs = {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                if not host_ok(self.headers.get('Host'), allow_hosts):
                    return self._err(421, 'open the dashboard by its address (for example http://192.168.1.20:9390)')
                if method in ('POST', 'DELETE') and not self._same_origin():
                    return self._err(403, 'changes must come from the dashboard page')
                return self._dispatch(method, parts, qs)
            except ValidationError as e:
                return self._err(400, str(e))
            except (ValueError, KeyError) as e:
                return self._err(400, f'bad request: {e}')

        def do_GET(self):
            self._route('GET')

        def do_HEAD(self):
            self._route('GET')

        def do_POST(self):
            self._route('POST')

        def do_DELETE(self):
            self._route('DELETE')

        def _page(self):
            with open(os.path.join(STATIC, 'index.html'), 'rb') as f:
                body = f.read()
            import html
            body = body.replace(b'__TITLE__', html.escape(title).encode())
            self._send(200, body, 'text/html; charset=utf-8',
                       {'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; object-src 'self'"})

        def _file(self, did, qs):
            d = store.document(int(did), text=False)
            if not d or not records_dir:
                return self._err(404, 'no such document')
            full = os.path.realpath(os.path.join(records_dir, d['path']))
            if not full.startswith(os.path.realpath(records_dir) + os.sep) or not os.path.isfile(full):
                return self._err(404, 'the file is no longer in the records folder')
            ext = os.path.splitext(full)[1].lower()
            rot = json.loads(d.get('rotate') or '[]')
            if ext == '.pdf' and any(rot) and qs.get('dl') != '1':
                # a scan with pages sideways or upside down: shown turned upright (downloads stay as they are)
                key = (d['id'], os.path.getmtime(full), tuple(rot))
                body = _turned.get(key)
                if body is None:
                    from .scan import turned_pdf
                    body = _turned[key] = turned_pdf(full, rot)
                    while len(_turned) > 6:
                        _turned.pop(next(iter(_turned)))
                if body:
                    return self._send(200, body, 'application/pdf',
                                      {'Content-Disposition': f"inline; filename*=UTF-8''{quote(os.path.basename(full))}"})
            with open(full, 'rb') as f:
                body = f.read()
            disp = 'inline' if ext in INLINE and qs.get('dl') != '1' else 'attachment'
            name = os.path.basename(full)
            self._send(200, body, FILE_TYPES.get(ext, 'application/octet-stream'),
                       {'Content-Disposition': f"{disp}; filename*=UTF-8''{quote(name)}"})

        def _upload(self, qs):
            """Save one file (the raw request body) into the records folder, in its vehicle's
            sub-folder, then read it in like any other file. Nothing already there is overwritten."""
            if not rescan:
                raise ValidationError('no records folder was given (--records)')
            n = int(self.headers.get('Content-Length') or 0)
            if not n:
                raise ValidationError('the file is empty')
            if n > MAX_UPLOAD:
                raise ValidationError('files over 100 MB are not taken')
            name = os.path.basename((qs.get('name') or '').replace('\\', '/')).strip()
            stem, ext = os.path.splitext(name)
            stem = re.sub(r'[^\w\-. ()]+', '_', stem).strip(' .')[:120]
            if not stem or ext.lower() not in UPLOAD_EXT:
                raise ValidationError(f'{name or "this file"}: only PDFs, photos and office files are taken')
            v = store.vehicle(int(qs['vehicle'])) if (qs.get('vehicle') or '').isdigit() else None
            if v and not v.get('folder'):
                folder = re.sub(r'[^\w\-]+', '_', ' '.join(str(x) for x in (v.get('year'), v.get('make'), v.get('model')) if x) or v['name']).strip('_')
                v = store.save_vehicle({'id': v['id'], 'folder': folder})
            folder = v['folder'] if v else 'Unsorted'
            d = os.path.join(rescan.root, folder)
            os.makedirs(d, exist_ok=True)
            target, i = os.path.join(d, stem + ext.lower()), 1
            while os.path.exists(target):
                i += 1
                target = os.path.join(d, f'{stem} ({i}){ext.lower()}')
            data = self.rfile.read(n)
            converted = False
            if ext.lower() in ('.jpg', '.jpeg') and data[:3] == b'\xff\xd8\xff':
                # a photo of a receipt is kept as a PDF (the same image inside, turned upright)
                from .scan import photo_pdf
                try:
                    data, converted = photo_pdf(data), True
                except ValueError:
                    pass
                else:
                    target, i = os.path.join(d, stem + '.pdf'), 1
                    while os.path.exists(target):
                        i += 1
                        target = os.path.join(d, f'{stem} ({i}).pdf')
            tmp = target + '.part'
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, target)
            rescan.run_now(ocr=False)
            doc = store.document_by_path(os.path.relpath(target, rescan.root))
            if doc and converted:
                from .scan import ocr_available, ocr_one
                if ocr_available():   # one page: read it now, so the answer says what it is
                    ocr_one(store, rescan.root, doc['id'], log=lambda *a: None)
                    doc = store.document(doc['id'], text=False)
            threading.Thread(target=rescan.ocr, daemon=True).start()
            evs = [e for e in store.events() if doc and doc['id'] in e['docs']]
            return self._send(200, {'document': doc, 'events': evs, 'converted': converted})

        def _dispatch(self, method, parts, qs):
            if method == 'GET' and (not parts or parts == ['index.html']):
                return self._page()
            if method == 'GET' and len(parts) == 2 and parts[0] == 'file' and parts[1].isdigit():
                return self._file(parts[1], qs)
            if not parts or parts[0] != 'api' or len(parts) < 2:
                return self._err(404, 'not found')
            what, rest = parts[1], parts[2:]
            ident = int(rest[0]) if rest and rest[0].isdigit() else None

            if method == 'GET':
                if what == 'summary':
                    s = store.summary()
                    s['title'] = title
                    s['records_dir'] = bool(records_dir)
                    s['scanning'] = bool(rescan and rescan.running)
                    return self._send(200, s)
                if what == 'documents' and ident:
                    d = store.document(ident)
                    return self._send(200, d) if d else self._err(404, 'no such document')
                if what == 'search':
                    return self._send(200, store.search(qs.get('q', '')))
                if what == 'trips.csv':
                    body = trips_csv(store, qs.get('year'), qs.get('purpose'))
                    name = f"trips-{qs.get('purpose', 'all')}-{qs.get('year', 'all')}.csv"
                    return self._send(200, body, 'text/csv; charset=utf-8', {'Content-Disposition': f'attachment; filename="{name}"'})
                if what == 'costs.csv':
                    body = costs_csv(store, qs.get('year'), qs.get('vehicle'))
                    name = f"auto-costs-{qs.get('year', 'all')}.csv"
                    return self._send(200, body, 'text/csv; charset=utf-8', {'Content-Disposition': f'attachment; filename="{name}"'})
                if what == 'service.pdf':
                    from .pdf import filename, service_history_pdf
                    body = service_history_pdf(store, qs['vehicle']) if (qs.get('vehicle') or '').isdigit() else None
                    if not body:
                        return self._err(404, 'no such vehicle')
                    disp = 'attachment' if qs.get('dl') == '1' else 'inline'
                    return self._send(200, body, 'application/pdf',
                                      {'Content-Disposition': f'{disp}; filename="{filename(store, qs["vehicle"])}"'})
                if what == 'export':
                    s = {k: v for k, v in store.summary().items() if k in ('vehicles', 'events', 'trips', 'documents', 'settings')}
                    s['exported'] = date.today().isoformat()
                    return self._send(200, json.dumps(s, indent=1).encode(), 'application/json',
                                      {'Content-Disposition': f'attachment; filename="auto-records-{date.today()}.json"'})
                if what == 'health':
                    return self._send(200, {'ok': True})
                return self._err(404, 'not found')

            if method == 'DELETE':
                if not ident:
                    return self._err(400, 'which one?')
                {'vehicles': store.delete_vehicle, 'events': store.delete_event, 'trips': store.delete_trip}[what](ident)
                return self._send(200, {'ok': True})

            if what == 'upload':
                return self._upload(qs)
            body = self._json()
            if what == 'vehicles':
                return self._send(200, store.save_vehicle({**body, 'id': ident or body.get('id')}))
            if what == 'events' and ident and rest[1:] == ['docs']:
                store.link_doc(ident, int(body['doc_id']), bool(body.get('on', True)))
                return self._send(200, store.event(ident))
            if what == 'events':
                return self._send(200, store.save_event({**body, 'id': ident or body.get('id')}, person=True))
            if what == 'trips':
                return self._send(200, store.save_trip({**body, 'id': ident or body.get('id')}))
            if what == 'documents' and ident and rest[1:] == ['rotate']:
                return self._send(200, store.rotate_document(ident, 270 if body.get('left') else 90))
            if what == 'documents' and ident:
                return self._send(200, store.update_document(ident, body))
            if what == 'settings':
                return self._send(200, store.save_settings(body))
            if what == 'scan':
                if not rescan:
                    return self._err(400, 'no records folder was given (--records)')
                rescan.start()
                return self._send(202, {'started': True})
            return self._err(404, 'not found')

    return Handler


class Rescan:
    """Reads the records folder again in the background, one scan at a time."""

    def __init__(self, store, root, extract=True):
        self.store, self.root, self.extract = store, os.path.abspath(root), extract
        self.running = False
        self._lock = threading.Lock()
        self._scan_lock = threading.Lock()   # one scan at a time, background or for an upload
        self._ocr_lock = threading.Lock()    # OCR runs after a scan, without holding up uploads
        self._ocr_again = False

    def run_now(self, ocr=True):
        """Scan now and wait for it (after an upload)."""
        from .scan import scan
        with self._scan_lock:
            scan(self.store, self.root, extract=self.extract, log=lambda *a: None)
        if self.extract and ocr:
            threading.Thread(target=self.ocr, daemon=True).start()

    def ocr(self):
        """Read any new scans with OCR (in the background: it takes a few seconds a page)."""
        from .scan import ocr_pending
        if not self._ocr_lock.acquire(blocking=False):
            self._ocr_again = True   # the one running now will look again when it is done
            return
        try:
            while True:
                self._ocr_again = False
                ocr_pending(self.store, self.root, log=lambda *a: None)
                if not self._ocr_again:
                    break
        except Exception as e:  # noqa: BLE001 - never kills the server
            self.store.set_setting('last_ocr_error', str(e))
        finally:
            self._ocr_lock.release()

    def start(self):
        with self._lock:
            if self.running:
                return
            self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        from .scan import scan
        try:
            with self._scan_lock:
                scan(self.store, self.root, extract=self.extract, log=lambda *a: None)
            if self.extract:
                self.ocr()
        except BaseException as e:  # noqa: BLE001 - shown on the page, never kills the server
            self.store.set_setting('last_scan', {'root': self.root, 'error': str(e)})
        finally:
            self.running = False


def serve(db, port, records=None, host='127.0.0.1', title='Auto Records', allow_hosts=(), scan_first=True, store=None,
          rescan_minutes=60):
    store = store or Store(db)
    rescan = Rescan(store, records) if records else None
    if rescan and scan_first:
        rescan.start()
    if rescan and rescan_minutes:
        def every():   # pick up files added to the records folder (only changed files are read)
            while True:
                threading.Event().wait(rescan_minutes * 60)
                rescan.start()
        threading.Thread(target=every, daemon=True).start()
    httpd = ThreadingHTTPServer((host, port), make_handler(store, records, title, allow_hosts, rescan))
    print(f'{title}: http://{"127.0.0.1" if host in ("127.0.0.1", "0.0.0.0") else host}:{port}')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
