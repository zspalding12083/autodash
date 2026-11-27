import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer

from autodash.demo import load_sample, tiny_pdf
from autodash.dues import dues, mileage
from autodash.scan import classify, guess_date, parse_folder, scan
from autodash.server import host_ok, make_handler
from autodash.store import Store, ValidationError


class Guessing(unittest.TestCase):
    def test_dates(self):
        cases = {
            '2026_04_06_oil_change_murano.pdf': '2026-04-06',
            '2025_10_3_muran_final_bill.pdf': '2025-10-03',
            '201609_2016_Nissan_Financing.pdf': '2016-09',
            '09212016_2011_Nissan_Plates_Destroyed.pdf': '2016-09-21',
            '2015_Feb_Nissan_Sentra_Bill_Of_Sale.pdf': '2015-02',
            'Feb)2015_Car_paperwork.pdf': '2015-02',
            'March_2016_remove_honda.pdf': '2016-03',
            '2024_10_Nissan_Murano_inspection.pdf': '2024-10',
            '12291506-ce05327d.jpg': None,
        }
        for name, want in cases.items():
            self.assertEqual(guess_date(name), want, name)
        self.assertIsNone(guess_date('2024_nissan_murano_title.pdf', 2024))   # the model year is not a date
        self.assertEqual(guess_date('2025_car_insurance.pdf', 2024), '2025')

    def test_kinds(self):
        self.assertEqual(classify('2024_09_23_inspection_oil_change.pdf'), [('service', 'Oil change'), ('inspection', 'State inspection')])
        self.assertEqual(classify('Multi-point Inspection Report.pdf')[0][0], 'service')
        self.assertEqual(classify('2003_Saturn_Plate_Turn_in.pdf'), [('registration', 'Plates turned in')])
        self.assertEqual(classify('2025_09_bank_lien_release.pdf')[0][0], 'loan')
        self.assertEqual(classify('98_Honda_CRV_Title.pdf')[0][0], 'title')
        self.assertEqual(classify('1HGCM82633A004352-0a1b2c3d4e5f.pdf'), [('other', 'VIN history report')])
        self.assertEqual(classify('invoice_011.pdf', 'service')[0][0], 'service')

    def test_folders(self):
        self.assertEqual(parse_folder('1998_Honda_CRV_crushed')['model'], 'CR-V')
        self.assertEqual(parse_folder('1998_Honda_CRV_crushed')['status'], 'scrapped')
        v = parse_folder('2016_Nissia_Purchase', ['201609_2016_Sentra_Sticker.pdf', '2016_Sentra_Clean_Title.pdf'])
        self.assertEqual((v['make'], v['model']), ('Nissan', 'Sentra'))
        self.assertEqual(parse_folder('2024_nissian_murano')['name'], '2024 Nissan Murano')
        self.assertIsNone(parse_folder('Family_Cars'))


class StoreAndScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, 't.db'))

    def tearDown(self):
        self.store.close()

    def test_sample_scan(self):
        load_sample(self.store, os.path.join(self.tmp, 'r'))
        s = self.store.summary()
        self.assertEqual(len(s['vehicles']), 2)
        acc = [e for e in s['events'] if e['kind'] == 'accident']
        self.assertEqual(len(acc), 1)                  # report and receipt are one accident
        self.assertEqual(len(acc[0]['docs']), 2)
        self.assertEqual(acc[0]['cost'], 3982.15)      # read from the receipt's text
        focus = next(v for v in s['vehicles'] if v['model'] == 'Focus')
        self.assertEqual((focus['acquired'], focus['disposed']), ('2015-06', '2021-03'))
        # a rescan of unchanged files adds nothing
        counts = scan(self.store, os.path.join(self.tmp, 'r'), log=lambda *a: None)
        self.assertNotIn('events', counts)

    def test_new_file_and_plates(self):
        root = os.path.join(self.tmp, 'r', '2003_Saturn_l200')
        os.makedirs(root)
        tiny_pdf(os.path.join(root, '2014_05_Plate_Turn_in.pdf'), ['plates'])
        scan(self.store, os.path.dirname(root), log=lambda *a: None)
        v = self.store.vehicles()[0]
        self.assertEqual((v['status'], v['disposed']), ('other', '2014-05'))

    def test_sale_ends_ownership(self):
        v = self.store.save_vehicle({'name': 'Car A', 'status': 'owned'})
        v = self.store.save_vehicle({'id': v['id'], 'status': 'owned', 'disposed': '2024-06-20'})   # as the form sends it
        self.assertEqual(v['status'], 'sold')
        w = self.store.save_vehicle({'name': 'Car B', 'status': 'owned'})
        self.store.save_event({'vehicle_id': w['id'], 'kind': 'sale', 'date': '2025-05-01', 'title': 'Sold', 'cost': 4200, 'vendor': 'CarMax'})
        w = self.store.vehicle(w['id'])
        self.assertEqual((w['status'], w['disposed'], w['disposed_price'], w['disposed_to']), ('sold', '2025-05-01', 4200, 'CarMax'))
        x = self.store.save_vehicle({'name': 'Car C', 'status': 'owned'})
        self.store.save_event({'vehicle_id': x['id'], 'kind': 'sale', 'date': '2025-05', 'title': 'Vehicle removed (scrapped)', 'needs_review': 1})
        self.assertEqual(self.store.vehicle(x['id'])['status'], 'owned')     # not until the record is checked

    def test_validation_and_trips(self):
        v = self.store.save_vehicle({'name': 'Test car', 'status': 'owned'})
        with self.assertRaises(ValidationError):
            self.store.save_event({'kind': 'service', 'date': '10/20/2025'})
        with self.assertRaises(ValidationError):
            self.store.save_event({'kind': 'nonsense'})
        t = self.store.save_trip({'vehicle_id': v['id'], 'date': '2026-01-05', 'start_odometer': 1000, 'end_odometer': 1250})
        self.assertEqual(t['miles'], 250)
        with self.assertRaises(ValidationError):
            self.store.save_trip({'date': '2026-01-05'})
        self.store.delete_vehicle(v['id'])
        self.assertIsNone(self.store.trip(t['id'])['vehicle_id'])


class Dues(unittest.TestCase):
    def test_due_dates_and_miles(self):
        v = [{'id': 1, 'status': 'owned', 'oil_miles': None, 'oil_months': None}]
        ev = [
            {'id': 1, 'vehicle_id': 1, 'kind': 'inspection', 'date': '2025-03-08', 'expires': None, 'odometer': 50000, 'title': 'x'},
            {'id': 2, 'vehicle_id': 1, 'kind': 'service', 'date': '2025-09-01', 'expires': None, 'odometer': 54000, 'title': 'Oil change'},
            {'id': 3, 'vehicle_id': 1, 'kind': 'registration', 'date': '2025-04-02', 'expires': '2027-04-30', 'odometer': None, 'title': 'Registration'},
        ]
        s = {'inspection_months': 12, 'registration_months': 24, 'oil_months': 6, 'oil_miles': 5000, 'soon_days': 30}
        out = {d['what']: d for d in dues(v, ev, s, today=date(2026, 3, 15))}
        self.assertEqual(out['Inspection']['due'], '2026-03-31')
        self.assertEqual(out['Inspection']['status'], 'soon')
        self.assertEqual(out['Oil change']['due'], '2026-03-01')
        self.assertEqual(out['Oil change']['status'], 'overdue')
        self.assertEqual(out['Oil change']['due_miles'], 59000)
        self.assertEqual(out['Registration']['status'], 'ok')
        m = mileage(v, ev, [], today=date(2026, 3, 15))[1]
        self.assertEqual(len(m['readings']), 2)
        self.assertGreater(m['estimate'], 54000)


class Fuel(unittest.TestCase):
    def test_tank_to_tank_mpg(self):
        from autodash.dues import fuel_stats
        v = [{'id': 1}]
        f = lambda i, d, odo, gal, partial=0, cost=30.0: {'id': i, 'vehicle_id': 1, 'kind': 'fuel', 'date': d, 'odometer': odo,
                                                         'gallons': gal, 'partial': partial, 'cost': cost}
        ev = [f(1, '2026-01-01', 1000, 10), f(2, '2026-01-10', 1300, 10), f(3, '2026-01-15', 1450, 3, partial=1),
              f(4, '2026-01-20', 1600, 7), f(5, '2026-01-25', None, 5)]
        st = fuel_stats(v, ev)[1]
        self.assertEqual(st['fills'], {2: 30.0, 4: 30.0})     # the partial's gallons count toward the next full tank
        self.assertEqual(st['avg_mpg'], 30.0)
        self.assertEqual(st['gallons'], 35)


INSPECTION = ['STATE OF NEW YORK', 'VEHICLE INSPECTION REPORT', 'Make Nissan Model Murano Year 2024',
              'Odometer: 52,140', 'Inspection Result: PASS', 'Emissions: PASS   Safety: PASS',
              'Inspection Date: 04/29/2026', 'Facility: Example Auto Care', 'Total: $21.00',
              'The result of the inspection will be sent to DMV within 24 hours.']


def sideways_photo(lines):
    """A photo (JPEG bytes, no text layer) of a page of `lines`, taken a quarter turn round."""
    import subprocess
    from autodash.pdf import jpeg_pdf
    tmp = tempfile.mkdtemp()
    tiny_pdf(os.path.join(tmp, 'a.pdf'), lines)

    def render(src, out):
        subprocess.run(['pdftoppm', '-r', '150', '-jpeg', '-singlefile', src, os.path.join(tmp, out)], check=True)
        with open(os.path.join(tmp, out + '.jpg'), 'rb') as f:
            return f.read()
    with open(os.path.join(tmp, 'b.pdf'), 'wb') as f:
        f.write(jpeg_pdf([(render(os.path.join(tmp, 'a.pdf'), 'a'), 90)], 150))   # shown turned
    return render(os.path.join(tmp, 'b.pdf'), 'b')                                # and photographed like that


def sideways_scan(path, lines):
    """A scanned PDF (page images, no text) of `lines`, scanned a quarter turn round."""
    from autodash.pdf import jpeg_pdf
    with open(path, 'wb') as f:
        f.write(jpeg_pdf([(sideways_photo(lines), 0)], 150))


class Ocr(unittest.TestCase):
    @unittest.skipUnless(__import__('autodash.scan').scan.ocr_available(), 'tesseract and pdftoppm are not installed')
    def test_sideways_scan(self):
        from autodash.scan import ocr_pending
        tmp = tempfile.mkdtemp()
        store = Store(os.path.join(tmp, 't.db'))
        os.makedirs(os.path.join(tmp, 'r', '2024_nissan_murano'))
        path = os.path.join(tmp, 'r', '2024_nissan_murano', '2026_04_29_inspection.pdf')
        sideways_scan(path, INSPECTION)
        scan(store, os.path.join(tmp, 'r'), log=lambda *a: None)
        d = store.documents()[0]
        self.assertEqual((d['chars'], d['ocr']), (0, None))
        self.assertEqual(ocr_pending(store, os.path.join(tmp, 'r'), log=lambda *a: None), 1)
        d = store.document(d['id'])
        self.assertIn('INSPECTION REPORT', d['text'])
        self.assertEqual(json.loads(d['rotate']), [270])                # turned upright for viewing
        self.assertEqual([x['id'] for x in store.search('Emissions')['documents']], [d['id']])   # searchable now
        ev = store.events()[0]
        self.assertEqual((ev['cost'], ev['odometer']), (21.0, 52140))   # from the text OCR found
        self.assertEqual(ocr_pending(store, os.path.join(tmp, 'r'), log=lambda *a: None), 0)   # read once
        self.assertIsNone(store.rotate_document(d['id'])['rotate'])     # a quarter turn more is upright as scanned
        store.close()

    def test_reading_text(self):
        from autodash.scan import classify_text, jpeg_orientation, text_date
        today = date(2026, 11, 27)
        self.assertEqual(text_date('Date: 04/29/2026  Next service due 10/29/2027', today), '2026-04-29')
        self.assertEqual(text_date('Next due 1/5/2027. Invoice date Sep 18, 2026', today), '2026-09-18')
        self.assertEqual(text_date('printed 2026-03-02', today), '2026-03-02')
        self.assertIsNone(text_date('Model 2024, VIN 5N1AZ', today))
        self.assertEqual(classify_text('\n'.join(INSPECTION)), ('inspection', 'State inspection'))
        self.assertEqual(classify_text('Full synthetic oil change, 0W-20, oil filter. Labor 0.5'), ('service', 'Oil change'))
        self.assertEqual(classify_text('Regular unleaded 11.2 gallons PUMP 4'), ('fuel', 'Fuel'))
        self.assertIsNone(classify_text('a photo of a car'))
        from autodash.scan import guess_amounts, text_expires
        self.assertEqual(text_expires('Inspection Date: 4/29/2026 9:52 AM Expiration Date: 04/30/2027 Stic'), '2027-04-30')
        self.assertIsNone(text_expires('Inspection Date: 4/29/2026'))
        from autodash.scan import labeled_date
        self.assertIsNone(labeled_date('Crushed Title Brand Issued - 118,102 miles - 08/02/2018'))   # a history report's entry
        self.assertEqual(labeled_date('Invoice Date: 09/18/2026  Next due 03/18/2027'), '2026-09-18')
        # the wrong guesses seen on real records
        self.assertEqual(labeled_date('Contract Date: 04/29/2025 VIN 5N1AZ Date Amount Financed Paid: 08/25/2025'), '2025-08-25')
        self.assertEqual(guess_amounts('VEHICLE ID MILES IN [MILES OUT] DATE/TIME IN | INVOICE NO. 403 UNION RD '
                                       '5N1AZ2BS5RC102986 66736 | 66739 | 11/27/26 09:30')[1], 66736)   # a shop's table
        self.assertEqual(guess_amounts('(New Vehicle Terms Only, Maximum Existing Mileage 50,000)'), (None, None))
        self.assertEqual(guess_amounts('Vehicles with 50,000 miles or less. Mileage: 45,888'), (None, 45888))
        self.assertEqual(classify_text('INVOICE NO. 66739 INVOICE Replace synthetic engine oil and filter. PERFORM OIL CHANGE '
                                       'WITH 0W20 SYNTHETIC OIL. INVOICE CUSTOMER COPY. Labor $67.90 invoice'), ('service', 'Oil change'))
        self.assertEqual(classify_text('CREDIT APPLICATION. WYNN\'S EXTENDED warranty coverage coverage coverage. '
                                       'Contract Obligor. Coverage Term'), ('warranty', 'Warranty / protection'))
        self.assertEqual(guess_amounts('Fee\nIN: 0719800733   $10.00)\nMILEAGE   23,972'), (10.0, 23972))   # one amount: the fee
        self.assertEqual(guess_amounts('Parts $45.00  Labor $67.90'), (None, None))                        # several, no total: unknown
        exif = (b'Exif\0\0' + b'MM\0\x2a\0\0\0\x08' + b'\0\x01' + b'\x01\x12\0\x03\0\0\0\x01\0\x06\0\0' + b'\0\0\0\0')
        jpg = b'\xff\xd8' + b'\xff\xe1' + (len(exif) + 2).to_bytes(2, 'big') + exif + b'\xff\xda\0\x02'
        self.assertEqual(jpeg_orientation(jpg), 90)   # a phone held upright: turn a quarter clockwise
        self.assertEqual(jpeg_orientation(b'\xff\xd8\xff\xda\0\x02'), 0)

    def test_fill_from_text(self):
        """A text PDF's record gets its fee, mileage and expiry from the text after a scan; what a
        person entered is left alone."""
        tmp = tempfile.mkdtemp()
        store = Store(os.path.join(tmp, 't.db'))
        os.makedirs(os.path.join(tmp, 'r', '2024_nissan_murano'))
        tiny_pdf(os.path.join(tmp, 'r', '2024_nissan_murano', '2024_10_Murano_inspection.pdf'),
                 ['VEHICLE INSPECTION REPORT', 'Inspection Date: 10/16/2024  Expiration Date: 10/31/2025',
                  'MAKE Nissan   MILEAGE 23,972', 'Certificate Number   Fee', 'IN: 0719800733   $10.00'])
        scan(store, os.path.join(tmp, 'r'), log=lambda *a: None)
        e = store.events()[0]
        self.assertEqual((e['kind'], e['date'], e['cost'], e['odometer'], e['expires']), ('inspection', '2024-10', 10.0, 23972, '2025-10-31'))
        # one receipt for an inspection and an oil change: the total goes on one record, not both
        tiny_pdf(os.path.join(tmp, 'r', '2024_nissan_murano', '2024_09_23_inspection_oil_change.pdf'),
                 ['Invoice Date: 09/23/2024', 'Oil change and state inspection', 'Mileage: 25,100', 'Total: $179.17'])
        scan(store, os.path.join(tmp, 'r'), log=lambda *a: None)
        both = sorted((x['kind'], x['cost'], x['odometer']) for x in store.events() if x['date'] == '2024-09-23')
        self.assertEqual(both, [('inspection', None, 25100), ('service', 179.17, 25100)])
        from autodash.scan import fill_from_text
        # a wrong guess from older rules is read again and corrected on its own
        store.save_event({'id': e['id'], 'odometer': 50000}, guessed=['cost', 'odometer', 'expires'])
        self.assertEqual(fill_from_text(store), 1)
        self.assertEqual(store.event(e['id'])['odometer'], 23972)
        # what a person enters (from the page) is theirs: re-reading leaves it alone
        store.save_event({'id': e['id'], 'expires': '2025-11-30'}, person=True)
        self.assertEqual(fill_from_text(store), 0)
        self.assertEqual(store.event(e['id'])['expires'], '2025-11-30')
        self.assertEqual(json.loads(store.event(e['id'])['guessed']), ['cost', 'odometer'])
        store.close()

    @unittest.skipUnless(__import__('autodash.scan').scan.ocr_available(), 'tesseract and pdftoppm are not installed')
    def test_photo_upload(self):
        from autodash.server import Rescan
        tmp = tempfile.mkdtemp()
        store = Store(os.path.join(tmp, 't.db'))
        os.makedirs(os.path.join(tmp, 'r', '2024_nissan_murano'))
        scan(store, os.path.join(tmp, 'r'), log=lambda *a: None)
        car = store.vehicles()[0]
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(store, os.path.join(tmp, 'r'), rescan=Rescan(store, os.path.join(tmp, 'r'))))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{httpd.server_address[1]}'
        try:
            req = urllib.request.Request(f'{base}/api/upload?vehicle={car["id"]}&name=IMG_4419.JPG', data=sideways_photo(INSPECTION),
                                         method='POST', headers={'Origin': base})
            r = json.load(urllib.request.urlopen(req))
        finally:
            httpd.shutdown()
        self.assertTrue(r['converted'])
        self.assertEqual(r['document']['path'], '2024_nissan_murano/IMG_4419.pdf')
        with open(os.path.join(tmp, 'r', r['document']['path']), 'rb') as f:
            self.assertIn(b'/Rotate 270', f.read())                       # the PDF itself is upright
        self.assertEqual(r['document']['rotate'], None)                   # so the viewer needn't turn it
        self.assertEqual((r['document']['date'], r['document']['kind']), ('2026-04-29', 'inspection'))
        self.assertEqual([(e['kind'], e['date'], e['cost'], e['odometer'], e['needs_review']) for e in r['events']],
                         [('inspection', '2026-04-29', 21.0, 52140, 1)])   # read from the photo's text
        store.close()


class Server(unittest.TestCase):
    def test_host_ok(self):
        self.assertTrue(host_ok('192.168.1.20:9390'))
        self.assertTrue(host_ok('garage.local'))
        self.assertTrue(host_ok('pi:9390'))
        self.assertFalse(host_ok('evil.example.com'))
        self.assertTrue(host_ok('cars.example.com', ['cars.example.com']))

    def test_api(self):
        tmp = tempfile.mkdtemp()
        store = Store(os.path.join(tmp, 't.db'))
        load_sample(store, os.path.join(tmp, 'r'))
        from autodash.server import Rescan
        rs = Rescan(store, os.path.join(tmp, 'r'))
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(store, os.path.join(tmp, 'r'), rescan=rs))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{httpd.server_address[1]}'
        try:
            s = json.load(urllib.request.urlopen(base + '/api/summary'))
            self.assertTrue(s['dues'])
            doc = s['documents'][0]['id']
            self.assertTrue(urllib.request.urlopen(f'{base}/file/{doc}').read().startswith(b'%PDF'))
            # a change without the page's Origin is refused
            req = urllib.request.Request(base + '/api/trips', data=b'{}', method='POST')
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 403)
            req = urllib.request.Request(base + '/api/trips', method='POST', headers={'Origin': base, 'Content-Type': 'application/json'},
                                         data=json.dumps({'date': '2026-02-01', 'miles': 40, 'purpose': 'work'}).encode())
            self.assertEqual(json.load(urllib.request.urlopen(req))['miles'], 40)
            csv = urllib.request.urlopen(base + '/api/trips.csv?purpose=work').read().decode('utf-8-sig')
            self.assertIn('2026-02-01', csv)
            # a car's service history as a PDF
            civic = next(v for v in s['vehicles'] if v['model'] == 'Civic')
            r = urllib.request.urlopen(f'{base}/api/service.pdf?vehicle={civic["id"]}&dl=1')
            body = r.read()
            self.assertTrue(body.startswith(b'%PDF') and body.rstrip().endswith(b'%%EOF'))
            self.assertIn('attachment', r.headers['Content-Disposition'])
            self.assertIn(b'Service and maintenance', body)
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f'{base}/api/service.pdf?vehicle=9999')
            self.assertEqual(e.exception.code, 404)
            # adding a file puts it in the vehicle's folder and reads it in
            civic = next(v for v in s['vehicles'] if v['model'] == 'Civic')
            with open(os.path.join(tmp, 'r', civic['folder'], '2022_02_10_oil_change.pdf'), 'rb') as f:
                pdf = f.read()
            for _ in range(2):
                req = urllib.request.Request(f'{base}/api/upload?vehicle={civic["id"]}&name=2026_11_20_oil_change.pdf', data=pdf,
                                             method='POST', headers={'Origin': base})
                r = json.load(urllib.request.urlopen(req))
            self.assertEqual(r['document']['path'], f'{civic["folder"]}/2026_11_20_oil_change (2).pdf')   # never overwritten
            self.assertEqual([(e['kind'], e['date']) for e in r['events']], [('service', '2026-11-20')])
            req = urllib.request.Request(f'{base}/api/upload?name=../../evil.sh', data=b'x', method='POST', headers={'Origin': base})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 400)
        finally:
            httpd.shutdown()
            store.close()


if __name__ == '__main__':
    unittest.main()
