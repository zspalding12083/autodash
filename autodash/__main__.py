"""autodash command line.

  python3 -m autodash serve --db DB --records DIR [--port 9390] [--host 0.0.0.0] [--title "Our Cars"]
  python3 -m autodash scan  --db DB --records DIR [--no-text]     (read the records folder once)
  python3 -m autodash demo  [--port 9390]                          (made-up sample data)
"""

import argparse
import os
import sys

from . import config


def main(argv=None):
    ap = argparse.ArgumentParser(prog='autodash')
    sub = ap.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('serve', help='run the dashboard')
    s.add_argument('--db', default=config.DB)
    s.add_argument('--records', default=config.RECORDS, help='the folder of car records (only read, never changed)')
    s.add_argument('--port', type=int, default=config.PORT)
    s.add_argument('--host', default=config.HOST, help='0.0.0.0 = let other devices on your network open it')
    s.add_argument('--title', default=config.TITLE)
    s.add_argument('--allow-host', action='append', default=[], help='a domain name the dashboard is opened by')
    s.add_argument('--no-scan', action='store_true', help='do not read the records folder at start')
    s.add_argument('--rescan-minutes', type=int, default=60, help='read the folder again this often for new files (0 = never)')

    c = sub.add_parser('scan', help='read the records folder into the database and exit')
    c.add_argument('--db', default=config.DB)
    c.add_argument('--records', default=config.RECORDS)
    c.add_argument('--no-text', action='store_true', help='skip reading the text inside PDFs and OCR of scans (faster)')

    d = sub.add_parser('demo', help='run on made-up sample data in a throwaway database')
    d.add_argument('--port', type=int, default=config.PORT)
    d.add_argument('--host', default='127.0.0.1')

    a = ap.parse_args(argv)
    if a.cmd == 'serve':
        from .server import serve
        if a.records and not os.path.isdir(a.records):
            raise SystemExit(f'no records folder at {a.records}')
        os.makedirs(os.path.dirname(os.path.abspath(a.db)), exist_ok=True)
        serve(a.db, a.port, a.records, host=a.host, title=a.title, allow_hosts=a.allow_host, scan_first=not a.no_scan,
              rescan_minutes=a.rescan_minutes)
    elif a.cmd == 'scan':
        from .scan import scan
        from .store import Store
        if not a.records:
            raise SystemExit('give the records folder: --records DIR')
        os.makedirs(os.path.dirname(os.path.abspath(a.db)), exist_ok=True)
        store = Store(a.db)
        counts = scan(store, a.records, extract=not a.no_text)
        print(', '.join(f'{v} {k.replace("_", " ")}' for k, v in counts.items()) or 'nothing new')
        if not a.no_text:
            from .scan import ocr_available, ocr_pending
            if ocr_available():
                print(f'{ocr_pending(store, a.records)} scans read with OCR')
            else:
                print('scans are not read: install tesseract-ocr and poppler-utils for OCR')
        store.close()
    elif a.cmd == 'demo':
        from .demo import demo
        demo(a.port, a.host)
    return 0


if __name__ == '__main__':
    sys.exit(main())
