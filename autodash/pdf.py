"""A car's service history as a PDF, for a buyer, a shop or your own files.

Written by hand with the PDF's built-in Helvetica fonts (no dependencies): text is laid out in
a table that wraps long lines and carries on over as many pages as it needs.
"""

import re
from datetime import date

# Glyph widths (1/1000 em) for characters 32-126, from the standard Helvetica font metrics.
_W = {
    False: [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556,
            556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278,
            500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469,
            556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500,
            278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584],
    True: [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556,
           556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278,
           556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584,
           556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556,
           333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584],
}
MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
PAGE_W, PAGE_H, MARGIN = 612, 792, 48   # US Letter, in points
INK, MUTED, LINE, SHADE = (0.11, 0.13, 0.16), (0.42, 0.45, 0.5), (0.85, 0.86, 0.88), (0.95, 0.96, 0.97)


def width(s, size, bold=False):
    w = _W[bold]
    return sum(w[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in s) * size / 1000


def wrap(text, size, maxw, bold=False):
    """Break text into lines no wider than maxw (a word too long for a line is cut)."""
    out = []
    for para in str(text or '').splitlines() or ['']:
        line = ''
        for word in para.split():
            while width(word, size, bold) > maxw:   # a very long word (a VIN, a URL)
                n = len(word)
                while n > 1 and width(word[:n], size, bold) > maxw:
                    n -= 1
                if line:
                    out.append(line)
                    line = ''
                out.append(word[:n])
                word = word[n:]
            trial = f'{line} {word}' if line else word
            if width(trial, size, bold) <= maxw:
                line = trial
            else:
                out.append(line)
                line = word
        out.append(line)
    while len(out) > 1 and not out[-1]:
        out.pop()
    return out


def fdate(d):
    """'2026-04-06' -> '6 Apr 2026', as on the page; a month or a year alone stays as it is."""
    if not d:
        return ''
    p = str(d).split('-')
    try:
        return ' '.join(x for x in (p[2].lstrip('0') if len(p) > 2 else '', MON[int(p[1]) - 1] if len(p) > 1 else '', p[0]) if x)
    except (ValueError, IndexError):
        return str(d)


def money(n):
    return '' if n is None else f'${n:,.2f}'


def miles(n):
    return '' if n is None else f'{round(n):,}'


def _esc(s):
    b = str(s).encode('cp1252', 'replace')
    return b.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')


class Pdf:
    """Pages of text, lines and filled boxes, written out as a PDF file."""

    def __init__(self, title=''):
        self.title, self.pages = title, []

    def page(self):
        self.pages.append([])

    def _rgb(self, c, op):
        return f'{c[0]:.3f} {c[1]:.3f} {c[2]:.3f} {op}'.encode()

    def text(self, x, y, s, size=10, bold=False, color=INK, right=False):
        if right:
            x -= width(s, size, bold)
        self.pages[-1].append(self._rgb(color, 'rg') + f' BT /F{2 if bold else 1} {size} Tf {x:.2f} {y:.2f} Td ('.encode()
                              + _esc(s) + b') Tj ET')

    def line(self, x1, y1, x2, y2, color=LINE, w=0.6):
        self.pages[-1].append(self._rgb(color, 'RG') + f' {w} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S'.encode())

    def box(self, x, y, w, h, color=SHADE):
        self.pages[-1].append(self._rgb(color, 'rg') + f' {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f'.encode())

    def bytes(self):
        n = len(self.pages)
        # objects: 1 catalog, 2 pages, 3 info, 4-5 fonts, then a page and its contents for each page
        objs = [b'<< /Type /Catalog /Pages 2 0 R >>',
                b'<< /Type /Pages /Kids [' + b' '.join(f'{6 + 2 * i} 0 R'.encode() for i in range(n)) + f'] /Count {n} >>'.encode(),
                b'<< /Title (' + _esc(self.title) + b') /Producer (autodash) >>',
                b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
                b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>']
        for i, ops in enumerate(self.pages):
            stream = b'\n'.join(ops)
            objs.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Contents {7 + 2 * i} 0 R '
                        '/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> >>'.encode())
            objs.append(f'<< /Length {len(stream)} >>\nstream\n'.encode() + stream + b'\nendstream')
        out, offs = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'), []
        for i, o in enumerate(objs, 1):
            offs.append(len(out))
            out += f'{i} 0 obj\n'.encode() + o + b'\nendobj\n'
        x = len(out)
        out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
        out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offs)
        out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info 3 0 R >>\nstartxref\n{x}\n%%EOF\n'.encode()
        return bytes(out)


# Table columns: heading, width, right-aligned
COLS = [('Date', 66, False), ('Odometer', 58, True), ('Work done', 238, False), ('Shop', 96, False), ('Cost', 58, True)]
PAD, SIZE, LEAD = 5, 8.5, 11


class _Layout:
    def __init__(self, pdf, heading):
        self.pdf, self.heading, self.y = pdf, heading, 0

    def new_page(self):
        self.pdf.page()
        if len(self.pdf.pages) > 1:
            self.pdf.text(MARGIN, PAGE_H - 30, self.heading, 8, color=MUTED)
        self.y = PAGE_H - MARGIN

    def need(self, h):
        if self.y - h < MARGIN + 14:
            self.new_page()
            return True
        return False

    def table_head(self):
        p, x = self.pdf, MARGIN
        p.box(MARGIN, self.y - 16, PAGE_W - 2 * MARGIN, 16)
        for name, w, right in COLS:
            p.text(x + w - PAD if right else x + PAD, self.y - 11.5, name, 8, bold=True, color=MUTED, right=right)
            x += w
        self.y -= 16

    def section(self, title, rows):
        self.need(26 + 16 + 30)
        self.pdf.text(MARGIN, self.y - 14, f'{title} ({len(rows)})', 12, bold=True)
        self.y -= 24
        self.table_head()
        total = 0
        for e in rows:
            total += e['cost'] or 0
            what = [(e['title'] or '(untitled)', True)]
            what += [(l, False) for l in wrap(e['items'], SIZE, COLS[2][1] - 2 * PAD)] if e['items'] else []
            what += [(l, False) for l in wrap(e['notes'], SIZE - 0.5, COLS[2][1] - 2 * PAD)] if e['notes'] else []
            cells = [[(fdate(e['date']), False)], [(miles(e['odometer']), False)],
                     [(l, b) for t, b in what[:1] for l in wrap(t, SIZE, COLS[2][1] - 2 * PAD, True)] + what[1:],
                     [(l, False) for l in wrap(e['vendor'], SIZE, COLS[3][1] - 2 * PAD)], [(money(e['cost']), False)]]
            h = max(len(c) for c in cells) * LEAD + 2 * PAD - 2
            if self.need(h):
                self.table_head()
            x = MARGIN
            for (name, w, right), cell in zip(COLS, cells):
                for i, (s, bold) in enumerate(cell):
                    self.pdf.text(x + w - PAD if right else x + PAD, self.y - PAD - 7 - i * LEAD, s, SIZE, bold=bold,
                                  color=INK if bold or name != 'Work done' or i == 0 else MUTED, right=right)
                x += w
            self.y -= h
            self.pdf.line(MARGIN, self.y, PAGE_W - MARGIN, self.y)
        if not rows:
            return
        self.need(18)
        self.pdf.text(PAGE_W - MARGIN - COLS[-1][1] - PAD, self.y - 13, 'Total', SIZE, bold=True, right=True)
        self.pdf.text(PAGE_W - MARGIN - PAD, self.y - 13, money(total), SIZE, bold=True, right=True)
        self.y -= 30


def service_history_pdf(store, vehicle_id, today=None):
    """The service records (and any accidents and repairs) of one vehicle, oldest first."""
    v = store.vehicle(int(vehicle_id))
    if not v:
        return None
    today = today or date.today()
    evs = sorted((e for e in store.events() if e['vehicle_id'] == v['id']), key=lambda e: (e['date'] or '', e['id']))
    service = [e for e in evs if e['kind'] == 'service']
    repairs = [e for e in evs if e['kind'] == 'accident']
    name = v['name'] or ' '.join(str(x) for x in (v['year'], v['make'], v['model']) if x) or 'Vehicle'

    pdf = Pdf(f'Service history: {name}')
    lay = _Layout(pdf, f'Service history: {name}')
    lay.new_page()
    p = pdf
    p.text(MARGIN, lay.y - 20, name, 20, bold=True)
    p.text(PAGE_W - MARGIN, lay.y - 20, 'Service history', 11, color=MUTED, right=True)
    lay.y -= 34

    odos = [e['odometer'] for e in evs if e['odometer']] + [x for x in (v['acquired_miles'], v['disposed_miles']) if x]
    dated = [e['date'] for e in service + repairs if e['date']]
    facts = [
        ('Vehicle', ' '.join(str(x) for x in (v['year'], v['make'], v['model'], v['trim']) if x)),
        ('VIN', v['vin']), ('Plate', ' '.join(x for x in (v['state'], v['plate']) if x)), ('Color', v['color']),
        ('Owned', ' to '.join(x for x in (fdate(v['acquired']), fdate(v['disposed']) or ('now' if v['acquired'] else '')) if x)),
        ('Highest odometer on record', f'{miles(max(odos))} mi' if odos else ''),
        ('Records', f"{len(service)} service" + (f', {len(repairs)} accident / repair' if repairs else '')),
        ('Covering', f'{fdate(min(dated))} to {fdate(max(dated))}' if dated else ''),
        ('Spent on these', money(sum(e['cost'] or 0 for e in service + repairs))),
    ]
    facts = [(k, val) for k, val in facts if val]
    rows = (len(facts) + 1) // 2
    top, half = lay.y, (PAGE_W - 2 * MARGIN) / 2
    p.box(MARGIN, top - rows * 26 - 10, PAGE_W - 2 * MARGIN, rows * 26 + 10)
    for i, (k, val) in enumerate(facts):
        x, y = MARGIN + 10 + (i % 2) * half, top - 15 - (i // 2) * 26
        p.text(x, y, k.upper(), 6.5, bold=True, color=MUTED)
        s = str(val)
        while width(s, 9.5) > half - 20 and len(s) > 1:
            s = s[:-2] + '…'
        p.text(x, y - 11, s, 9.5)
    lay.y = top - rows * 26 - 30

    lay.section('Service and maintenance', service)
    if not service:
        p.text(MARGIN + PAD, lay.y - 14, 'No service records yet.', SIZE, color=MUTED)
        lay.y -= 34
    if repairs:
        lay.section('Accidents and repairs', repairs)

    pages, n = pdf.pages, len(pdf.pages)
    for i in range(n):   # footers, once the page count is known (text() draws on the last page)
        pdf.pages = [pages[i]]
        pdf.text(MARGIN, 28, f'Made {fdate(today.isoformat())} from autodash records', 7.5, color=MUTED)
        pdf.text(PAGE_W - MARGIN, 28, f'Page {i + 1} of {n}', 7.5, color=MUTED, right=True)
    pdf.pages = pages
    return pdf.bytes()


def jpeg_size(data):
    """(width, height, components) of a JPEG, from its frame header."""
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker, n = data[i + 1], int.from_bytes(data[i + 2:i + 4], 'big')
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[i + 7:i + 9], 'big'), int.from_bytes(data[i + 5:i + 7], 'big'), data[i + 9]
        i += 2 + n
    raise ValueError('not a JPEG')


def jpeg_pdf(pages, dpi):
    """A PDF of page images: [(jpeg bytes, degrees to turn clockwise)], each page the image's size at dpi."""
    objs = [b'<< /Type /Catalog /Pages 2 0 R >>',
            b'<< /Type /Pages /Kids [' + b' '.join(f'{3 + 3 * i} 0 R'.encode() for i in range(len(pages)))
            + f'] /Count {len(pages)} >>'.encode()]
    for i, (jpg, rot) in enumerate(pages):
        w, h, comps = jpeg_size(jpg)
        pw, ph = w * 72 / dpi, h * 72 / dpi
        draw = f'q {pw:.2f} 0 0 {ph:.2f} 0 0 cm /Im0 Do Q'.encode()
        objs.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pw:.2f} {ph:.2f}] /Rotate {rot % 360} '
                    f'/Contents {5 + 3 * i} 0 R /Resources << /XObject << /Im0 {4 + 3 * i} 0 R >> >> >>'.encode())
        cs = {1: '/DeviceGray', 4: '/DeviceCMYK'}.get(comps, '/DeviceRGB')
        objs.append(f'<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace {cs} /BitsPerComponent 8 '
                    f'/Filter /DCTDecode /Length {len(jpg)} >>\nstream\n'.encode() + jpg + b'\nendstream')
        objs.append(f'<< /Length {len(draw)} >>\nstream\n'.encode() + draw + b'\nendstream')
    out, offs = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f'{i} 0 obj\n'.encode() + o + b'\nendobj\n'
    x = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{o:010d} 00000 n \n'.encode() for o in offs)
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n'.encode()
    return bytes(out)


def filename(store, vehicle_id, today=None):
    v = store.vehicle(int(vehicle_id)) or {}
    slug = re.sub(r'[^a-z0-9]+', '-', (v.get('name') or 'vehicle').lower()).strip('-') or 'vehicle'
    return f'service-history-{slug}-{(today or date.today()).isoformat()}.pdf'
