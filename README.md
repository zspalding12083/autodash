<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/zs-logo-horizontal-dark-bg.svg">
    <img alt="ZS Tech | Zachary Spalding Technology Services" src="assets/brand/zs-logo-horizontal-light-bg.svg" height="64">
  </picture>
</p>

# autodash

A self-hosted dashboard for your vehicle records: every car you've owned, with its purchase and
sale, service, inspections, registrations, titles, loans, insurance and accidents, what it all
costs, a fuel and MPG log, and a trip and mileage log. Point it at the folder where you keep your car paperwork and it builds the history
from the file names; add new paperwork from the page. Python standard library and SQLite only, no other dependencies. Made in the
same style as [healthdash](https://github.com/zspalding12083/healthdash).

![Overview tab, demo data](docs/overview.png)

## What it does

- **Reads your records folder.** Files are only ever added to it (from the page), never changed. Each sub-folder named like
  `2024_nissan_murano` or `1998_Honda_CRV_crushed` becomes a vehicle (with typos such as
  "Nissian" understood). Each file becomes a dated document of that car, sorted by what its name
  says: `2026_04_06_oil_change_murano.pdf` is an oil change on 6 Apr 2026,
  `09212016_..._Plates_Destroyed.pdf` is plates turned in on 21 Sep 2016, and a file named after a
  VIN puts that VIN on the car. Files that describe one event become one record: three invoices
  from the same visit, a car's purchase paperwork, or every document from one accident.
- **Needs review**: each record made from a file name waits for you to add the cost, the mileage
  and anything else the name couldn't say, with the document open beside the form.
- **Overview**: what's coming due for each car you own (inspection, registration, oil change by
  date *or* miles, insurance and warranty expiry), a card for every vehicle, and upkeep spending
  by year.
- **Costs**: every cost on record (service, repairs, fuel, insurance, loan payments, tolls and
  parking, washes, parts, taxes and fees) by month, year, category and car, with the average a
  month and the cost per mile. Bills that repeat, like insurance or a loan payment, are added
  once with *Repeats monthly*. Exports to CSV.
- **Fuel**: log a fill-up at the pump (⛽): odometer, then any two of gallons, price and total.
  MPG is worked out tank to tank (a partial fill counts toward the next full one), with charts of
  MPG and price a gallon, fuel spending by month, and fuel cost a mile. Fill-up odometer readings
  also keep the mileage and oil-change-due estimates current.
- **Service, Inspection & registration, Purchases & sales**: tables you can sort and edit. The
  purchases table shows what each car cost to own: price paid, minus price got, plus every upkeep
  cost, over the years it was kept.
- **Service history PDF**: *⬇ Service history PDF* on a car (or *⬇ PDF* on the Service tab with
  a car chosen) downloads every service record of that car, oldest first, with the work done,
  shop, mileage and cost, plus any accidents and repairs: for a buyer, a shop or your own files.
- **Trips**: log work or personal trips with miles or start and end odometer readings. Work miles
  are totalled per year at a rate you set, and the log exports to CSV for reimbursement or taxes.
- **Mileage**: every odometer reading from service, inspection, trips, and purchase and sale,
  shown as a chart. From these it works out the miles a year, an estimate of today's odometer
  (used for oil-change-by-miles) and the miles driven each year.
- **Documents and search**: every file, openable in the page. Text inside PDFs is searchable.
  Scans (PDFs with no text, and photos) are read with OCR in the background when
  [tesseract](https://github.com/tesseract-ocr/tesseract) is installed
  (`sudo apt install tesseract-ocr poppler-utils`), so they're searchable too. What the text
  says fills in what the file name didn't: the date and kind of document, a receipt's cost and
  mileage, and a record waiting in *Needs review* for a scan that had none (a photo called
  `IMG_4419.jpg` of an inspection report becomes a state inspection on the date it shows). Pages scanned sideways or upside down
  are found and shown upright; ↺ ↻ above a document turns it by hand. The files themselves are
  never changed. Without tesseract, scans are found by name.
- **Backup**: ⚙ → *Back up everything* downloads all records, trips and settings as JSON.

Everything stays on your own machine. Nothing is sent anywhere.

| Costs | Fuel | Service |
|---|---|---|
| ![Costs tab, demo data](docs/costs.png) | ![Fuel tab, demo data](docs/fuel.png) | ![Service tab, demo data](docs/service.png) |

| Mileage | Trips | Needs review |
|---|---|---|
| ![Mileage tab, demo data](docs/mileage.png) | ![Trips tab, demo data](docs/trips.png) | ![Needs review tab, demo data](docs/review.png) |

All screenshots use the made-up demo data (`python3 -m autodash demo`). `docs/social-preview.png`
is the image GitHub shows when the repository link is shared.

## Try it

```bash
python3 -m autodash demo                  # made-up sample data, http://127.0.0.1:9390
python3 -m unittest                       # tests
```

## Use it on your records

```bash
python3 -m autodash serve --records ~/Documents/Auto
```

Then open http://127.0.0.1:9390. The database goes in `~/.local/share/autodash/auto.db` (keep it on local disk, not a network share). To let
other devices on your network open it, add `--host 0.0.0.0`. Defaults can live in
`data/local.json` (see `sample/local.example.json`).

As a service on the Linux machine that keeps the records (a Raspberry Pi works well), under your
own account, no sudo needed:

```bash
deploy/install-user.sh ~/auto_records 9390 "Our Cars"
```

Or as a system service: `sudo deploy/install.sh /home/you/auto_records 9390 "Our Cars"`.

**⬆ Add files** (or drag files onto the page) saves receipts, titles and photos straight into the
records folder, in that car's own folder, so the dashboard machine can be the one place your car
paperwork lives. Keep a backup of that folder somewhere else. A JPG photo is saved as a PDF
(the same image inside, turned upright) and read straight away, so the answer says what it is.
Files copied into the folder yourself are kept as they are.

**⟳ Rescan** (or the next start) picks up files added to the folder. Changes you make in the page
are kept: a rescan never overwrites a record or a document you have filed.

## Naming files so they're read well

`YYYY_MM_DD_what_car.pdf` works best, for example `2026_09_18_Murano_Oil_Change.pdf`. Words it
knows include oil change, tires, brakes, inspection, registration, plates, title, bill of sale,
purchase, receipt, sticker, financing, lien release, paid off, insurance, accident, estimate,
warranty, carfax and manual. A folder's date counts for the files in it (`Apr_2023/`,
`01262015_auto_accident/`).

## What it does not do

- **It guesses, and can be wrong.** Dates and kinds come from file names, and amounts and mileage
  from any text in a PDF or found by OCR. The original document is the record. OCR reads the
  first 20 pages of a scan, and handwriting poorly or not at all.
- **Due dates are estimates.** Inspection and registration expiry come from your intervals
  (12 and 24 months by default, under ⚙) unless you enter the date from the sticker.
- **No accounts.** It listens only on this computer unless you start it with `--host 0.0.0.0`.
  On a home network anyone who can reach it can see and change it. Do not expose it to the
  internet. Changes are only accepted from the dashboard's own page, and look-alike domains are
  refused (DNS rebinding).
- **Not tax advice.** The mileage rate is whatever you enter. Check your employer's rate or the
  IRS rate for the year.

## Layout

```
autodash/
  scan.py       reads the records folder: vehicles from folder names, dates and kinds from file names
  store.py      SQLite: vehicles, records, document links, trips, settings; full-text search
  dues.py       what's coming due, odometer readings and mileage estimates
  server.py     the web server and JSON API
  pdf.py        the service history PDF, and scans shown turned upright
  demo.py       made-up sample data
  static/index.html   the whole page (no build step, no outside scripts)
deploy/         systemd service and install script
tests/          unit tests (sample data only)
docs/           screenshots
```

## License

MIT, see [LICENSE](LICENSE). The ZS Tech mark files in `assets/brand/` are not covered by the MIT
License: they are all rights reserved and may be used only to identify ZS Tech (Zachary Spalding
Technology Services) and its projects.

---

<img src="assets/brand/zs-mark.svg" alt="" height="20" align="top"> A **ZS Tech** project · Zachary Spalding Technology Services · [zspalding12083](https://github.com/zspalding12083). Systems · Networks · Cloud · Open source.
