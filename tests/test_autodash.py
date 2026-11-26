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
