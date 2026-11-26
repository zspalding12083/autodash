"""Run the dashboard on made-up sample data: a throwaway records folder of small PDFs named the
way the scanner reads them, plus a few trips."""

import os
import tempfile
from datetime import date, timedelta

from .scan import scan
from .server import serve
from .store import Store

# (folder, file name, lines of text in the PDF)
SAMPLE_FILES = [
    ('2021_Honda_Civic', '2021_03_14_Civic_purchase_agreement.pdf', ['Example Motors', 'Purchase agreement', 'Odometer: 12,040', 'Total due: $21,450.00']),
    ('2021_Honda_Civic', '2021_03_14_Civic_Title.pdf', ['Certificate of title', '2021 Honda Civic']),
    ('2021_Honda_Civic', '2021_03_registration.pdf', ['Vehicle registration', 'Fee total: $140.00']),
    ('2021_Honda_Civic', '2022_02_10_oil_change.pdf', ['Quick Lube Example', 'Oil change', 'Mileage: 19,880', 'Total: $64.99']),
    ('2021_Honda_Civic', '2022_03_02_inspection.pdf', ['State inspection', 'Mileage: 20,410', 'Total: $21.00']),
    ('2021_Honda_Civic', '2022_09_01_oil_change.pdf', ['Quick Lube Example', 'Oil change', 'Mileage: 25,300', 'Total: $66.50']),
    ('2021_Honda_Civic', '2023_03_11_inspection_oil_change.pdf', ['Example Auto Care', 'Inspection and oil change', 'Mileage: 31,950', 'Total: $91.00']),
    ('2021_Honda_Civic', '2023_03_registration.pdf', ['Vehicle registration renewal', 'Total: $140.00']),
    ('2021_Honda_Civic', '2023_10_05_Tires.pdf', ['Example Tire', '4 all-season tires, mount and balance', 'Odometer: 37,200', 'Total: $712.40']),
    ('2021_Honda_Civic', '2024_03_20_inspection.pdf', ['State inspection', 'Mileage: 43,880', 'Total: $21.00']),
    ('2021_Honda_Civic', '2024_03_20_oil_change.pdf', ['Oil change', 'Mileage: 43,880', 'Total: $68.00']),
    ('2021_Honda_Civic', '2024_08_17_brakes.pdf', ['Front pads and rotors', 'Mileage: 48,900', 'Total: $418.22']),
    ('2021_Honda_Civic', '2025_03_08_inspection.pdf', ['State inspection', 'Mileage: 55,120', 'Total: $21.00']),
    ('2021_Honda_Civic', '2025_04_02_registration.pdf', ['Vehicle registration renewal', 'Total: $140.00']),
    ('2021_Honda_Civic', '2025_04_02_oil_change.pdf', ['Oil change', 'Mileage: 55,900', 'Total: $71.00']),
    ('2021_Honda_Civic', '2025_09_21_deer_accident_report.pdf', ['Accident report', 'Struck a deer']),
    ('2021_Honda_Civic', '2025_10_03_collision_receipt.pdf', ['Example Collision', 'Front bumper, hood, headlamp', 'Total: $3,982.15']),
    ('2021_Honda_Civic', '2025_12_bank_lien_release.pdf', ['Lien release', 'Paid in full']),
    ('2015_Ford_Focus_crushed', '2015_06_bill_of_sale.pdf', ['Bill of sale', 'Odometer 61,000', 'Total: $6,800.00']),
    ('2015_Ford_Focus_crushed', '2015_Focus_Title.pdf', ['Certificate of title']),
    ('2015_Ford_Focus_crushed', '2017_05_02_oil_change.pdf', ['Oil change', 'Mileage: 79,450', 'Total: $39.99']),
    ('2015_Ford_Focus_crushed', '2018_06_30_inspection.pdf', ['State inspection', 'Mileage: 88,100', 'Total: $21.00']),
    ('2015_Ford_Focus_crushed', 'March_2021_remove_focus.pdf', ['Scrap yard receipt', 'Paid to owner: $350.00']),
]


def tiny_pdf(path, lines):
    """Write a one-page PDF holding `lines` of text (enough for a demo and for pdftotext)."""
    text = 'BT /F1 13 Tf 60 740 Td 18 TL ' + ' '.join(
        '(' + l.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)') + ") Tj T*" for l in lines) + ' ET'
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
            f'<< /Length {len(text)} >>\nstream\n{text}\nendstream', '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    out, offs = b'%PDF-1.4\n', []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f'{i} 0 obj\n{o}\nendobj\n'.encode()
    x = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offs)
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n'.encode()
    with open(path, 'wb') as f:
        f.write(out)


def make_sample(root):
    for folder, name, lines in SAMPLE_FILES:
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        tiny_pdf(os.path.join(root, folder, name), lines)


def load_sample(store, root):
    make_sample(root)
    scan(store, root, log=lambda *a: None)
    civic = next(v for v in store.vehicles() if 'Civic' in (v['model'] or ''))
    store.save_vehicle({'id': civic['id'], 'vin': '1HGEXAMPLE0000001', 'plate': 'ABC-1234', 'state': 'NY',
                        'color': 'Blue', 'acquired_miles': 12040, 'acquired_price': 21450, 'acquired_from': 'Example Motors'})
    focus = next(v for v in store.vehicles() if 'Focus' in (v['model'] or ''))
    store.save_vehicle({'id': focus['id'], 'acquired_miles': 61000, 'acquired_price': 6800, 'disposed_price': 350,
                        'disposed_miles': 104300, 'disposed_to': 'Example Salvage'})
    t = date.today()
    for i, (dest, miles, purpose, reason) in enumerate([
            ('Albany, NY', 142, 'work', 'Client site visit'), ('Syracuse, NY', 286, 'work', 'Network install'),
            ('Lake George, NY', 210, 'personal', 'Weekend trip'), ('Rochester, NY', 318, 'work', 'Training'),
            ('Boston, MA', 612, 'personal', 'Family visit'), ('Utica, NY', 96, 'work', 'Service call')]):
        store.save_trip({'vehicle_id': civic['id'], 'date': (t - timedelta(days=20 + i * 37)).isoformat(),
                         'origin': 'Home', 'destination': dest, 'miles': miles, 'round_trip': 1,
                         'purpose': purpose, 'reason': reason})
    # fill-ups every 8-12 days for two years, at changing prices, one of them partial
    import random
    rnd = random.Random(7)
    odo, day, owed = 51500, t - timedelta(days=730), 0.0
    while day < t:
        miles = rnd.randint(270, 330)
        odo += miles
        partial = rnd.random() < 0.06
        used = miles / rnd.uniform(29.5, 34.5) + owed   # a partial fill leaves the rest for the next one
        gal = round(used * (0.55 if partial else 1), 3)
        owed = used - gal
        ppg = round(3.05 + 0.35 * ((day.month in (5, 6, 7, 8)) * 1) + rnd.uniform(-0.12, 0.12), 3)
        store.save_event({'vehicle_id': civic['id'], 'kind': 'fuel', 'date': day.isoformat(), 'title': 'Fuel',
                          'odometer': odo, 'gallons': gal, 'cost': round(gal * ppg, 2), 'partial': int(partial),
                          'vendor': rnd.choice(['Stewart\'s Shops', 'Sunoco', 'Mobil', 'Costco Gas']),
                          'items': 'Regular'})
        day += timedelta(days=rnd.randint(8, 12))
    month = date(t.year - 1, 1, 15)
    while month < t:
        store.save_event({'vehicle_id': civic['id'], 'kind': 'insurance', 'date': month.isoformat(), 'title': 'Insurance payment',
                          'cost': 118.40, 'vendor': 'Example Mutual'})
        store.save_event({'vehicle_id': civic['id'], 'kind': 'tolls', 'date': month.replace(day=28).isoformat(),
                          'title': 'E-ZPass', 'cost': round(rnd.uniform(9, 42), 2), 'vendor': 'E-ZPass'})
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 15)
    store.save_event({'vehicle_id': civic['id'], 'kind': 'wash', 'date': (t - timedelta(days=40)).isoformat(),
                      'title': 'Car wash', 'cost': 18.00, 'vendor': 'Example Wash'})
    store.save_event({'vehicle_id': civic['id'], 'kind': 'parts', 'date': (t - timedelta(days=95)).isoformat(),
                      'title': 'Wiper blades', 'cost': 36.98, 'vendor': 'AutoZone'})
    # one reviewed, one left for the Needs review tab
    for e in store.events():
        if e['kind'] in ('service', 'inspection', 'registration') and e['vehicle_id'] == civic['id'] and e['date'] < '2025-04':
            store.save_event({'id': e['id'], 'needs_review': 0, 'vendor': 'Example Auto Care'})


def demo(port, host='127.0.0.1'):
    tmp = tempfile.mkdtemp(prefix='autodash-demo-')
    root = os.path.join(tmp, 'records')
    store = Store(os.path.join(tmp, 'demo.db'))
    load_sample(store, root)
    serve(None, port, root, host=host, title='Auto Records (demo)', scan_first=False, store=store)
