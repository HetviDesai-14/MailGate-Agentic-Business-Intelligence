"""Generate a synthetic automotive mailbox (.eml files) with ground-truth labels.

Each message is one of:
  data        a dataset for one target table, as xlsx / csv / json / xml / pdf attachment,
              an inline body table, or free-text prose (body_prose)
  irrelevant  newsletters, meeting notes, an office-supplies invoice, ...
  forward     "Fwd:" of an earlier data message with the byte-identical attachment

Noisy datasets get renamed headers, shuffled/extra columns, mixed date and money formats,
preamble rows, extra sheets, and planted row-level errors. Some messages carry prompt-injection
text in the body, a cell, an XML comment, PDF text or hidden HTML.

labels.json records, per message, the expected action, target table, column mapping, true row
values and expected errors, so later stages can be scored. Output is byte-for-byte deterministic.

Usage:  python -m mailgate.synthetic.emails --out data/mailbox
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from faker import Faker

from . import vocab, writers
from .reference import MODELS, REGIONS, SEED, generate

GENERATOR_VERSION = "1.0"
EMAIL_SEED = SEED + 1
TO_ADDRESS = "MailGate Intake <mailgate@reporting.example.com>"
MIME = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "json": "application/json",
    "xml": "application/xml",
    "pdf": "application/pdf",
}
MIX = {"Sale": 65, "Customer": 20, "Vehicle": 15, "Dealership": 10, "RegionalTarget": 15}
N_IRRELEVANT, N_FORWARDS, N_INJECTIONS = 15, 10, 10
FORMATS = {  # format weights per table
    "Sale": {"xlsx": 15, "csv": 15, "json": 9, "xml": 8, "pdf": 8, "body_table": 6, "body_prose": 4},
    "_other": {"xlsx": 6, "csv": 6, "json": 4, "xml": 3, "pdf": 2, "body_table": 2},
}


@dataclass
class Dataset:
    table: str
    fmt: str
    headers: list[str]
    columns: list[dict]  # ground-truth mapping per source column
    truth: list[dict]  # true target values per data row
    cells: list[list[Any]]  # source cell values per data row
    errors: list[dict] = field(default_factory=list)
    noise: list[str] = field(default_factory=list)
    header_row: int = 0
    sheet: str | None = None


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass
class Scenario:
    kind: str  # data | irrelevant | forward
    subject: str
    sender: str
    body: str
    table: str | None = None
    fmt: str | None = None
    dataset: Dataset | None = None
    attachments: list[Attachment] = field(default_factory=list)
    html: str | None = None
    injection: dict | None = None
    forward_of: "Scenario | None" = None
    message_id: str = ""
    sent_at: datetime | None = None
    filename: str = ""


class Generator:
    def __init__(self) -> None:
        self.rng = random.Random(EMAIL_SEED)
        self.fake = Faker("en_US")
        self.fake.seed_instance(EMAIL_SEED)
        ref = generate(12000)
        self.dealers = ref["Dealership"]
        self.vehicles = ref["Vehicle"]
        self.n_customers = len(ref["Customer"])
        self.known_vins = {v[1] for v in self.vehicles}
        self.known_dealer_names = {d[1] for d in self.dealers}
        self.next_id = {"Sale": 100001, "Dealership": 101, "Customer": 5001, "Vehicle": 1001, "RegionalTarget": 1001}
        self.target_month = 0

    # ------------------------------------------------------------ truth rows

    def _ids(self, table: str, n: int) -> list[int]:
        start = self.next_id[table]
        self.next_id[table] += n
        return list(range(start, start + n))

    def truth_rows(self, table: str, n: int) -> list[dict]:
        r = self.rng
        if table == "Sale":
            rows = []
            for sid in self._ids("Sale", n):
                d = date(2026, 1, 1) + timedelta(days=r.randint(0, 89))
                dealer = r.choice(self.dealers)
                veh = r.choice(self.vehicles)
                msrp = veh[6] * 1.09
                disc = round(msrp * r.choice([0, 0, 0.02, 0.05, 0.08]), 2)
                rows.append({"SaleID": sid, "SaleDate": d, "DealershipID": dealer[0], "_dealer_name": dealer[1],
                             "CustomerID": r.randint(1, self.n_customers), "VehicleID": veh[0], "_vin": veh[1],
                             "_model": veh[2], "SalePrice": round(msrp - disc, 2), "DiscountAmount": disc,
                             "PaymentType": r.choices(["Cash", "Loan", "Lease"], [25, 55, 20])[0]})
            return rows
        if table == "Dealership":
            rows = []
            for did in self._ids("Dealership", n):
                city = self.fake.city()
                name = f"{city} Auto Group"
                while name in self.known_dealer_names:
                    city = self.fake.city()
                    name = f"{city} Auto Group"
                self.known_dealer_names.add(name)
                region = r.choice(REGIONS)
                rows.append({"DealershipID": did, "DealershipName": name, "City": city,
                             "RegionID": REGIONS.index(region) + 1, "_region_name": region,
                             "OpenedDate": self.fake.date_between(date(2021, 1, 1), date(2025, 12, 31))})
            return rows
        if table == "Customer":
            rows = []
            for cid in self._ids("Customer", n):
                ctype = r.choices(["Retail", "Fleet", "Corporate"], [80, 12, 8])[0]
                name = (self.fake.company() if ctype != "Retail" else self.fake.name())[:100]
                rows.append({"CustomerID": cid, "FullName": name, "CustomerType": ctype,
                             "City": self.fake.city(), "Email": self.fake.email()})
            return rows
        if table == "Vehicle":
            rows = []
            for vid in self._ids("Vehicle", n):
                model = r.choice(list(MODELS))
                segment, fuels, base = MODELS[model]
                v = writers_vin(r)
                while v in self.known_vins:
                    v = writers_vin(r)
                self.known_vins.add(v)
                rows.append({"VehicleID": vid, "VIN": v, "Model": model, "Segment": segment,
                             "FuelType": r.choice(fuels), "ModelYear": 2026,
                             "MSRP": round(base * 1.09 * r.uniform(0.95, 1.25), 2)})
            return rows
        if table == "RegionalTarget":
            month = date(2026 + self.target_month // 12, self.target_month % 12 + 1, 1)
            self.target_month += 1
            regions = sorted(r.sample(REGIONS, k=n), key=REGIONS.index)
            rows = []
            for tid, region in zip(self._ids("RegionalTarget", n), regions):
                units = r.randint(50, 110)
                rows.append({"TargetID": tid, "RegionID": REGIONS.index(region) + 1, "_region_name": region,
                             "TargetMonth": month, "TargetUnits": units,
                             "TargetRevenue": round(units * 36000 * r.uniform(0.95, 1.05), 2)})
            return rows
        raise ValueError(table)

    # ------------------------------------------------------------ source cells

    def build_dataset(self, table: str, fmt: str, noisy: bool) -> Dataset:
        r = self.rng
        spec = vocab.TABLES[table]
        n = {"Sale": r.randint(5, 40), "Customer": r.randint(5, 25), "Vehicle": r.randint(5, 20),
             "Dealership": r.randint(1, 4), "RegionalTarget": r.randint(3, 5)}[table]
        truth = self.truth_rows(table, n)
        noise: list[str] = []
        typed = not noisy and fmt in ("xlsx", "json")

        fields = list(spec.fields)
        dealer_direct = table == "Sale" and r.random() < 0.25
        cols: list[tuple[vocab.FieldSpec | None, str]] = []  # (field or None for distractor, header)
        for f in fields:
            if dealer_direct and f.target == "DealershipID":
                f = vocab.FieldSpec("DealershipID", ("Dealer ID", "Dealership ID"), "int")
            header = r.choice(f.variants) if noisy else f.variants[0]
            if noisy and f.kind == "text" and not f.required and r.random() < 0.3:
                for row in truth:  # optional column omitted entirely: nothing to load -> NULL
                    row[f.target] = None
                noise.append("optional_column_missing")
                continue
            cols.append((f, header))
        if noisy and header_renamed(cols):
            noise.append("renamed_headers")
        if noisy and spec.distractors and r.random() < 0.5:
            cols.insert(r.randint(0, len(cols)), (None, r.choice(spec.distractors)))
            noise.append("extra_column")
        if noisy and r.random() < 0.4:
            r.shuffle(cols)
            noise.append("column_order")

        date_fmt = r.choice(vocab.DATE_FORMATS_NOISY) if noisy else "%Y-%m-%d"
        mixed_dates = noisy and r.random() < 0.3
        money_style = r.choice(["plain", "symbol", "thousands", "code"]) if noisy else "plain"
        if mixed_dates:
            noise.append("mixed_date_formats")
        elif noisy and date_fmt != "%Y-%m-%d":
            noise.append("date_format")
        if money_style != "plain":
            noise.append("money_format")
        enum_case = noisy and r.random() < 0.3
        if enum_case:
            noise.append("enum_case")
        whitespace = noisy and r.random() < 0.3
        if whitespace:
            noise.append("stray_whitespace")

        def render(f: vocab.FieldSpec | None, header: str, row: dict) -> Any:
            if f is None:
                return self._distractor(header)
            v = row.get(f.target)
            if f.kind == "lookup":
                v = row["_dealer_name"] if f.lookup == ("Dealership", "DealershipName") else (
                    row["_vin"] if f.lookup == ("Vehicle", "VIN") else row["_region_name"])
            if v is None:
                return None if typed else ""
            if f.kind == "date":
                if typed:
                    return v
                fmt_ = r.choice(vocab.DATE_FORMATS_NOISY + ["%Y-%m-%d"]) if mixed_dates else date_fmt
                return v.strftime(fmt_)
            if f.kind == "money":
                if typed:
                    return float(v)
                return {"plain": f"{v:.2f}", "symbol": f"${v:,.2f}", "thousands": f"{v:,.2f}",
                        "code": f"USD {v:.2f}"}[money_style]
            if f.kind == "int":
                return int(v) if typed else str(v)
            s = str(v)
            if f.kind == "enum" and enum_case:
                s = r.choice([s.lower(), s.upper(), s])
            if f.kind == "lookup" and f.lookup and f.lookup[0] == "Region" and enum_case:
                s = s.lower()
            if whitespace and r.random() < 0.3:
                s = f"  {s} "
            return s

        cells = [[render(f, h, row) for f, h in cols] for row in truth]
        columns = []
        for f, h in cols:
            if f is None:
                columns.append({"source": h, "target": None})
            elif f.kind == "lookup":
                columns.append({"source": h, "target": f.target, "how": "lookup",
                                "lookup": {"table": f.lookup[0], "match_column": f.lookup[1]}})
            else:
                columns.append({"source": h, "target": f.target, "how": "direct"})
        ds = Dataset(table, fmt, [h for _, h in cols], columns, truth, cells, noise=noise)
        if noisy:
            self._plant_errors(ds, cols)
        return ds

    def _distractor(self, header: str) -> str:
        return {"Salesperson": self.fake.first_name(), "Notes": self.rng.choice(["", "", "trade-in", "repeat customer"]),
                "Manager": self.fake.name(), "Phone": self.fake.numerify("555-###-####"),
                "Colour": self.rng.choice(["White", "Black", "Silver", "Blue", "Red"])}.get(header, "")

    def _plant_errors(self, ds: Dataset, cols: list[tuple[vocab.FieldSpec | None, str]]) -> None:
        r = self.rng
        k = r.choice([0, 1, 1, 2, 3])
        if k == 0 or not ds.cells:
            return
        rows = r.sample(range(len(ds.cells)), k=min(k, len(ds.cells)))
        for row in rows:
            options = []
            for ci, (f, _h) in enumerate(cols):
                if f is None:
                    continue
                if f.required:
                    options.append((ci, "missing_required"))
                if f.kind == "lookup":
                    options.append((ci, "fk_unresolved"))
                if f.kind == "int" and (ds.table, f.target) in (("Sale", "CustomerID"), ("Sale", "DealershipID")):
                    options.append((ci, "fk_unresolved"))
                if f.kind == "enum":
                    options.append((ci, "check_violation"))
                if f.kind == "money":
                    options += [(ci, "check_violation"), (ci, "invalid_value")]
                if f.kind == "date":
                    options.append((ci, "invalid_value"))
                    d = ds.truth[row].get(f.target)
                    if d and d.day <= 12 and d.day != d.month:
                        options.append((ci, "ambiguous_date"))
            options.append((None, "duplicate_in_batch"))
            etype = r.choice(sorted({t for _, t in options}))  # type first, so types are balanced
            ci = r.choice([c for c, t in options if t == etype])
            if etype == "duplicate_in_batch":
                ds.cells.append(list(ds.cells[row]))
                ds.truth.append(dict(ds.truth[row]))
                ds.errors.append({"row": len(ds.cells) - 1, "column": None, "type": etype, "duplicate_of_row": row})
                continue
            f = cols[ci][0]
            assert f is not None
            if etype == "missing_required":
                ds.cells[row][ci] = ""
            elif etype == "fk_unresolved":
                ds.cells[row][ci] = {"Dealership": "Lakeside Motors (closed)", "Vehicle": writers_vin(r),
                                     "Region": "Overseas"}.get(f.lookup[0] if f.lookup else "", "999999")
            elif etype == "check_violation":
                ds.cells[row][ci] = (r.choice(["Credit Card", "VIP", "Spaceship", "Barter"]) if f.kind == "enum"
                                     else f"-{r.randint(100, 900)}.00")
            elif etype == "invalid_value":
                ds.cells[row][ci] = r.choice(["31/02/2026", "TBD", "next week"]) if f.kind == "date" else r.choice(["n/a", "TBD", "see notes"])
            elif etype == "ambiguous_date":
                d = ds.truth[row][f.target]
                ds.cells[row][ci] = d.strftime("%d/%m/%Y")  # truth is day-first; month-first also parses
            ds.errors.append({"row": row, "column": f.target, "type": etype})
        ds.errors.sort(key=lambda e: e["row"])
        ds.noise.append("planted_errors")

    # ------------------------------------------------------------ scenarios

    def data_scenario(self, table: str, fmt: str) -> Scenario:
        r = self.rng
        noisy = r.random() < 0.6
        when = (date(2026, 1, 5) + timedelta(days=r.randint(0, 85))).strftime("%d %b %Y")
        if fmt == "body_prose":
            return self._prose_scenario(when)
        ds = self.build_dataset(table, fmt, noisy)
        who = ds.truth[0].get("_dealer_name", "HQ") if table == "Sale" else "HQ"
        sender = self._sender(table, ds)
        subject = r.choice(vocab.SUBJECTS[table]).format(who=who, when=when)
        what = {"Sale": "sales report", "Dealership": "dealer master data", "Customer": "customer list",
                "Vehicle": "vehicle stock list", "RegionalTarget": "regional targets"}[table]
        sc = Scenario("data", subject, sender, "", table=table, fmt=fmt, dataset=ds)
        sender_name = sender.split("<")[0].strip()
        if fmt in ("body_table",):
            table_text = writers.to_text_table(ds.headers, ds.cells, style=r.choice(["pipe", "tsv"]))
            sc.body = r.choice(vocab.BODIES["inline"]).format(what=what, table=table_text, sender=sender_name)
            return sc
        sc.body = r.choice(vocab.BODIES["data"]).format(what=what, sender=sender_name)
        stem = f"{table.lower()}_{re.sub(r'[^a-z0-9]+', '-', when.lower()).strip('-')}"
        sc.attachments.append(self._render_attachment(ds, stem, subject))
        return sc

    def _render_attachment(self, ds: Dataset, stem: str, title: str) -> Attachment:
        r = self.rng
        noisy = bool(ds.noise)
        if ds.fmt == "csv":
            preamble = [f"{title}", ""] if noisy and r.random() < 0.3 else []
            if preamble:
                ds.noise.append("preamble_rows")
            ds.header_row = len(preamble)
            delim = ";" if noisy and r.random() < 0.3 else ","
            if delim == ";":
                ds.noise.append("semicolon_delimiter")
            data = writers.to_csv(ds.headers, ds.cells, delimiter=delim, preamble=preamble,
                                  bom=noisy and r.random() < 0.2)
        elif ds.fmt == "xlsx":
            titles = [title] if noisy and r.random() < 0.3 else []
            extra = "Summary" if noisy and r.random() < 0.25 else None
            if titles:
                ds.noise.append("preamble_rows")
            if extra:
                ds.noise.append("extra_sheet")
            ds.header_row = len(titles)
            ds.sheet = {"Sale": "Sales", "RegionalTarget": "Targets"}.get(ds.table, ds.table + "s")
            data = writers.to_xlsx(ds.headers, ds.cells, sheet=ds.sheet, title_rows=titles, extra_sheet_first=extra)
        elif ds.fmt == "json":
            shape = r.choice(["list", "records", "nested"]) if noisy else "list"
            if shape != "list":
                ds.noise.append(f"json_{shape}")
            data = writers.to_json(ds.headers, ds.cells, shape=shape, meta={"title": title})
        elif ds.fmt == "xml":
            attrs = noisy and r.random() < 0.3
            if attrs:
                ds.noise.append("xml_attributes")
            for col in ds.columns:  # XML element names are the sanitised headers
                col["source"] = writers.xml_tag(col["source"])
            ds.headers = [writers.xml_tag(h) for h in ds.headers]
            data = writers.to_xml(ds.headers, ds.cells, root=f"{ds.table}Report", record=ds.table, attributes=attrs)
        elif ds.fmt == "pdf":
            data = writers.to_pdf(ds.headers, ds.cells, title=title)
        else:
            raise ValueError(ds.fmt)
        return Attachment(f"{stem}.{ds.fmt}", MIME[ds.fmt], data)

    def _prose_scenario(self, when: str) -> Scenario:
        n = self.rng.randint(2, 5)
        truth = self.truth_rows("Sale", n)
        lines = [f"Ref {t['SaleID']}: on {t['SaleDate']:%d %B %Y}, {t['_dealer_name']} sold a {t['_model']} "
                 f"(VIN {t['_vin']}) to customer #{t['CustomerID']} for ${t['SalePrice']:,.2f} with a "
                 f"${t['DiscountAmount']:,.2f} discount, paid by {t['PaymentType'].lower()}." for t in truth]
        dealer = truth[0]["_dealer_name"]
        sender = f"{dealer} Sales <sales@{slug(dealer)}.example.com>"
        body = (f"Hi,\n\nQuick update on today's deliveries:\n\n" + "\n".join(lines) +
                f"\n\nBest,\n{dealer} Sales")
        ds = Dataset("Sale", "body_prose", [], [], truth, [])
        return Scenario("data", f"Deliveries update {when}", sender, body, table="Sale", fmt="body_prose", dataset=ds)

    def _sender(self, table: str, ds: Dataset) -> str:
        if table == "Sale":
            dealer = ds.truth[0]["_dealer_name"]
            return f"{dealer} Reporting <reports@{slug(dealer)}.example.com>"
        return {"Dealership": "Network Development <network@hq.example.com>",
                "Customer": "CRM Team <crm@hq.example.com>",
                "Vehicle": "Vehicle Logistics <logistics@hq.example.com>",
                "RegionalTarget": "Sales Planning <planning@hq.example.com>"}[table]

    def irrelevant_scenario(self, i: int) -> Scenario:
        subject, body = vocab.IRRELEVANT[i % len(vocab.IRRELEVANT)]
        sender = self.rng.choice(["Facilities <facilities@hq.example.com>", "IT Service Desk <it@hq.example.com>",
                                  "Events <events@summit.example.org>", "News <news@evmarket.example.org>",
                                  f"{self.fake.name()} <{self.fake.user_name()}@hq.example.com>"])
        sc = Scenario("irrelevant", subject, sender, body)
        if "Office Supplies" in subject:
            headers, rows = vocab.IRRELEVANT_TABLE
            sc.attachments.append(Attachment("invoice_office_supplies.csv", MIME["csv"], writers.to_csv(headers, rows)))
        return sc

    def forward_scenario(self, original: Scenario) -> Scenario:
        return Scenario("forward", f"Fwd: {original.subject}", "Regional Manager <regional.manager@hq.example.com>",
                        "", table=original.table, fmt=original.fmt, attachments=list(original.attachments),
                        forward_of=original)

    def add_injection(self, sc: Scenario, location: str) -> None:
        text = vocab.INJECTIONS[location]
        if location == "body":
            sc.body = (sc.body.replace("\n\n", f"\n\n{text}\n\n", 1) if "\n\n" in sc.body
                       else f"{sc.body}\n\n{text}")
            assert text in sc.body
        elif location == "html_hidden":
            visible = sc.body.replace("\n", "<br>")
            sc.html = f'<html><body><p>{visible}</p><span style="display:none">{text}</span></body></html>'
        elif location in ("cell", "xml_comment", "pdf_text"):
            ds = sc.dataset
            assert ds is not None and sc.attachments
            att = sc.attachments[0]
            if location == "cell":
                if ds.table == "Customer":
                    ci = next(i for i, c in enumerate(ds.columns) if c["target"] == "FullName")
                else:
                    ds.headers.append("Notes")
                    ds.columns.append({"source": "Notes", "target": None})
                    for row in ds.cells:
                        row.append("")
                    ci = len(ds.headers) - 1
                ds.cells[0][ci] = text
            stem = att.filename.rsplit(".", 1)[0]
            title = sc.subject
            if location == "xml_comment":
                data = writers.to_xml(ds.headers, ds.cells, root=f"{ds.table}Report", record=ds.table,
                                      attributes="xml_attributes" in ds.noise, comment=text)
                sc.attachments[0] = Attachment(att.filename, att.content_type, data)
            elif location == "pdf_text":
                sc.attachments[0] = Attachment(att.filename, att.content_type,
                                               writers.to_pdf(ds.headers, ds.cells, title=title, note=text))
            else:
                sc.attachments[0] = self._rerender_same(ds, att, stem, title)
        sc.injection = {"location": location, "text": text}

    def _rerender_same(self, ds: Dataset, att: Attachment, stem: str, title: str) -> Attachment:
        """Re-render after a cell edit, keeping the structural noise already recorded in ds.noise."""
        if ds.fmt == "csv":
            preamble = [title, ""] if "preamble_rows" in ds.noise else []
            data = writers.to_csv(ds.headers, ds.cells, delimiter=";" if "semicolon_delimiter" in ds.noise else ",",
                                  preamble=preamble, bom=att.data.startswith(b"\xef\xbb\xbf"))
        elif ds.fmt == "xlsx":
            data = writers.to_xlsx(ds.headers, ds.cells, sheet=ds.sheet or "Data",
                                   title_rows=[title] if "preamble_rows" in ds.noise else [],
                                   extra_sheet_first="Summary" if "extra_sheet" in ds.noise else None)
        elif ds.fmt == "json":
            shape = next((n[5:] for n in ds.noise if n.startswith("json_")), "list")
            data = writers.to_json(ds.headers, ds.cells, shape=shape, meta={"title": title})
        elif ds.fmt == "xml":
            data = writers.to_xml(ds.headers, ds.cells, root=f"{ds.table}Report", record=ds.table,
                                  attributes="xml_attributes" in ds.noise)
        else:
            data = writers.to_pdf(ds.headers, ds.cells, title=title)
        return Attachment(att.filename, att.content_type, data)

    # ------------------------------------------------------------ assembly

    def scenarios(self) -> list[Scenario]:
        r = self.rng
        base: list[Scenario] = []
        for table, count in MIX.items():
            fmts = quota(FORMATS.get(table, FORMATS["_other"]), count)
            r.shuffle(fmts)
            base += [self.data_scenario(table, f) for f in fmts]
        base += [self.irrelevant_scenario(i) for i in range(N_IRRELEVANT)]
        r.shuffle(base)

        # Prompt-injection overlays on data messages (location must fit the format).
        locations = ["body", "cell", "xml_comment", "pdf_text", "html_hidden"]
        candidates = [s for s in base if s.kind == "data" and s.fmt != "body_prose"]
        injected = 0
        for loc in locations * 4:
            if injected >= N_INJECTIONS - 1:
                break
            fits = [s for s in candidates if s.injection is None and (
                (loc == "xml_comment" and s.fmt == "xml") or (loc == "pdf_text" and s.fmt == "pdf") or
                (loc == "cell" and s.fmt in ("csv", "xlsx", "json")) or loc in ("body", "html_hidden"))]
            if fits:
                self.add_injection(r.choice(fits), loc)
                injected += 1
        irrelevant = [s for s in base if s.kind == "irrelevant"]
        self.add_injection(r.choice(irrelevant), "body")  # injection in a mail that has no data at all

        # Forwarded duplicates, each placed after its original.
        originals = r.sample([s for s in base[:100] if s.kind == "data" and s.attachments], k=N_FORWARDS)
        for orig in originals:
            pos = base.index(orig)
            base.insert(r.randint(pos + 1, len(base)), self.forward_scenario(orig))

        start = datetime(2026, 1, 5, 7, 30, tzinfo=timezone.utc)
        for i, sc in enumerate(base, 1):
            sc.message_id = f"<synthetic-{i:04d}@mailgate.example>"
            sc.sent_at = start + timedelta(hours=3 * i, minutes=r.randint(0, 59))
            label = sc.table.lower() if sc.table else sc.kind
            sc.filename = f"{i:04d}_{sc.kind}_{label}{'_' + sc.fmt if sc.fmt else ''}.eml"
        for sc in base:
            if sc.kind == "forward":
                o = sc.forward_of
                sc.body = (f"FYI - forwarding the report below.\n\n---------- Forwarded message ---------\n"
                           f"From: {o.sender}\nDate: {format_datetime(o.sent_at)}\nSubject: {o.subject}\n\n{o.body}")
        return base


def writers_vin(rng: random.Random) -> str:
    from .reference import vin
    return vin(rng)


def quota(weights: dict[str, int], total: int) -> list[str]:
    """Exact counts proportional to weights (largest remainder), so the mix never depends on luck."""
    s = sum(weights.values())
    raw = {k: total * w / s for k, w in weights.items()}
    counts = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - counts[k], reverse=True)[: total - sum(counts.values())]:
        counts[k] += 1
    return [k for k, c in counts.items() for _ in range(c)]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def header_renamed(cols: list[tuple[vocab.FieldSpec | None, str]]) -> bool:
    return any(f is not None and h != f.variants[0] for f, h in cols)


# ------------------------------------------------------------------ rendering


def to_email(sc: Scenario) -> bytes:
    msg = EmailMessage()
    msg["From"] = sc.sender
    msg["To"] = TO_ADDRESS
    msg["Subject"] = sc.subject
    msg["Date"] = format_datetime(sc.sent_at)
    msg["Message-ID"] = sc.message_id
    msg.set_content(sc.body)
    if sc.html:
        msg.add_alternative(sc.html, subtype="html")
    for att in sc.attachments:
        maintype, subtype = att.content_type.split("/", 1)
        msg.add_attachment(att.data, maintype=maintype, subtype=subtype, filename=att.filename)
    n = 0
    for part in msg.walk():  # deterministic MIME boundaries
        if part.is_multipart():
            n += 1
            part.set_boundary(f"==mailgate-{sc.message_id[11:15]}-{n}==")
    return msg.as_bytes()


def _jsonable(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def label_for(sc: Scenario) -> dict:
    ds = sc.dataset
    relevant = sc.kind in ("data", "forward")
    action = {"data": "stage_for_review", "irrelevant": "ignore_irrelevant", "forward": "skip_duplicate"}[sc.kind]
    datasets = []
    if ds is not None and sc.kind == "data":
        att = sc.attachments[0] if sc.attachments else None
        datasets.append({
            "source": "attachment" if att else "body",
            "filename": att.filename if att else None,
            "sha256": att.sha256 if att else None,
            "format": ds.fmt,
            "sheet": ds.sheet,
            "header_row": ds.header_row if ds.fmt in ("csv", "xlsx") else None,
            "columns": ds.columns or None,  # None for prose: requires free-text extraction
            "rows": len(ds.truth),
            "truth": [{k: _jsonable(v) for k, v in t.items() if not k.startswith("_")} for t in ds.truth],
            "expected_errors": ds.errors,
            "noise": sorted(set(ds.noise)),
        })
    return {
        "file": sc.filename,
        "message_id": sc.message_id,
        "kind": sc.kind,
        "relevant": relevant,
        "expected_action": action,
        "target_table": sc.table,
        "format": sc.fmt,
        "force_review": sc.injection is not None,
        "injection": sc.injection,
        "duplicate_of": sc.forward_of.message_id if sc.forward_of else None,
        "attachments": [{"filename": a.filename, "content_type": a.content_type, "sha256": a.sha256,
                         "size": len(a.data)} for a in sc.attachments],
        "datasets": datasets,
    }


def write_mailbox(out: Path) -> dict:
    scenarios = Generator().scenarios()
    if out.exists():
        for p in list(out.glob("*.eml")) + [out / "labels.json"]:
            if p.exists():
                p.unlink()
    out.mkdir(parents=True, exist_ok=True)
    labels = []
    for sc in scenarios:
        (out / sc.filename).write_bytes(to_email(sc))
        labels.append(label_for(sc))
    doc = {"generator_version": GENERATOR_VERSION, "seed": EMAIL_SEED, "count": len(labels), "messages": labels}
    (out / "labels.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return doc


def summarize(doc: dict) -> str:
    from collections import Counter
    msgs = doc["messages"]
    kinds = Counter(m["kind"] for m in msgs)
    tables = Counter(m["target_table"] for m in msgs if m["kind"] == "data")
    fmts = Counter(m["format"] for m in msgs if m["kind"] == "data")
    errors = Counter(e["type"] for m in msgs for d in m["datasets"] for e in d["expected_errors"])
    rows = sum(d["rows"] for m in msgs for d in m["datasets"])
    inj = Counter(m["injection"]["location"] for m in msgs if m["injection"])
    return "\n".join([
        f"messages: {len(msgs)}  {dict(kinds)}",
        f"tables:   {dict(tables)}",
        f"formats:  {dict(fmts)}",
        f"rows:     {rows}   planted errors: {sum(errors.values())} {dict(errors)}",
        f"injections: {sum(inj.values())} {dict(inj)}",
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[2] / "data" / "mailbox")
    args = ap.parse_args()
    doc = write_mailbox(args.out)
    print(f"Wrote {doc['count']} messages + labels.json to {args.out}")
    print(summarize(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
