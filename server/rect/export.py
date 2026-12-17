"""Data export: the stored history of the systems a user sees, as CSV, JSON, XLSX, ODS
or InfluxDB line protocol, or everything at once as a ZIP file.

`build` runs in a worker thread. It reads through its own read-only SQLite connection and
writes into a temporary file, so a large export neither blocks the event loop nor fills
the RAM. XLSX and ODS are written with the standard library (both are ZIP files with XML).
Only numbers, dates and the alphanumeric serial numbers end up in the tables, so no cell
can be read as a spreadsheet formula.
"""

import csv
import io
import json
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import IO, Iterator
from xml.sax.saxutils import escape, quoteattr

from . import config
from .live import BUCKET_S, SAMPLE_FIELDS, day_bounds

FORMATS = {  # format: (file extension, content type)
    "csv": ("csv", "text/csv; charset=utf-8"),
    "json": ("json", "application/json"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "ods": ("ods", "application/vnd.oasis.opendocument.spreadsheet"),
    "influx": ("lp", "text/plain; charset=utf-8"),
}
ZIP_TYPE = "application/zip"
RESOLUTIONS = ("5min", "day", "month")
ALL = "all"  # every resolution plus info.json, as a ZIP file
SEPARATORS = {"comma": ",", "semicolon": ";"}  # with ";" numbers get a decimal comma

# Export column names (with unit) for the stored fields.
SAMPLE_COLUMNS = {
    "pv1": "pv1_w",
    "pv2": "pv2_w",
    "pv_slave": "pv_slave_w",
    "ext": "ext_w",
    "house": "house_w",
    "grid_in": "grid_import_w",
    "grid_out": "grid_export_w",
    "bat_in": "battery_charge_w",
    "bat_out": "battery_discharge_w",
    "soc": "soc_percent",
}
DAILY_COLUMNS = {
    "pv_wh": "pv_wh",
    "ext_wh": "ext_wh",
    "house_wh": "house_wh",
    "import_wh": "grid_import_wh",
    "export_wh": "grid_export_wh",
    "charge_wh": "battery_charge_wh",
    "discharge_wh": "battery_discharge_wh",
}
KEY_COLUMN = {"5min": "time", "day": "date", "month": "month"}
EXCEL_EPOCH = datetime(1899, 12, 30)


@dataclass
class Request:
    inverters: list[dict]  # sn, name, bms_sn, first_seen, last_seen
    first: date
    last: date
    resolution: str  # one of RESOLUTIONS or ALL
    fmt: str
    separator: str = "comma"

    def filename(self) -> str:
        span = f"{self.first.isoformat()}_{self.last.isoformat()}"
        if self.resolution == ALL:
            return f"rect-{span}.zip"
        return f"rect-{span}-{self.resolution}.{FORMATS[self.fmt][0]}"

    def content_type(self) -> str:
        return ZIP_TYPE if self.resolution == ALL else FORMATS[self.fmt][1]


def columns(resolution: str) -> list[str]:
    fields = SAMPLE_COLUMNS if resolution == "5min" else DAILY_COLUMNS
    return list(fields.values())


# -- reading ------------------------------------------------------------------


def rows(conn: sqlite3.Connection, resolution: str, sn: str, first: date, last: date) -> Iterator[tuple]:
    """(key, values) of one inverter, oldest first. The key is a local datetime (5min),
    a date (day) or "YYYY-MM" (month)."""
    if resolution == "5min":
        start, end = day_bounds(first)[0], day_bounds(last)[1]
        cursor = conn.execute(
            f"SELECT ts, {', '.join(SAMPLE_COLUMNS)} FROM samples WHERE sn = ? AND ts >= ? AND ts < ? ORDER BY ts",
            (sn, start, end),
        )
        for ts, *values in cursor:
            yield datetime.fromtimestamp(ts, config.TZ), values
    elif resolution == "day":
        cursor = conn.execute(
            f"SELECT day, {', '.join(DAILY_COLUMNS)} FROM daily WHERE sn = ? AND day >= ? AND day <= ? ORDER BY day",
            (sn, first.isoformat(), last.isoformat()),
        )
        for day, *values in cursor:
            yield date.fromisoformat(day), values
    else:
        sums = ", ".join(f"SUM({field})" for field in DAILY_COLUMNS)
        cursor = conn.execute(
            f"""SELECT substr(day, 1, 7) AS month, {sums} FROM daily
                WHERE sn = ? AND day >= ? AND day <= ? GROUP BY month ORDER BY month""",
            (sn, first.isoformat(), last.isoformat()),
        )
        for month, *values in cursor:
            yield month, values


def rounded(value) -> float | None:
    return None if value is None else round(float(value), 1)


def key_text(key) -> str:
    return key.isoformat() if isinstance(key, (datetime, date)) else key


def key_start(key) -> datetime:
    """Start of the interval as a local datetime (for timestamps)."""
    if isinstance(key, datetime):
        return key
    if isinstance(key, date):
        return datetime.combine(key, datetime.min.time(), tzinfo=config.TZ)
    return datetime.strptime(key, "%Y-%m").replace(tzinfo=config.TZ)


# -- writers ------------------------------------------------------------------


def write_csv(out: IO[bytes], req: Request, resolution: str, conn: sqlite3.Connection) -> None:
    sep = SEPARATORS[req.separator]
    decimal_comma = sep == ";"
    # utf-8-sig: the BOM makes Excel read umlauts and units correctly.
    text = io.TextIOWrapper(out, encoding="utf-8-sig", newline="")
    writer = csv.writer(text, delimiter=sep)
    writer.writerow([KEY_COLUMN[resolution], "inverter", *columns(resolution)])

    def number(value) -> str:
        value = rounded(value)
        if value is None:
            return ""
        return f"{value:.1f}".replace(".", ",") if decimal_comma else f"{value:.1f}"

    for inv in req.inverters:
        for key, values in rows(conn, resolution, inv["sn"], req.first, req.last):
            writer.writerow([key_text(key), inv["sn"], *(number(v) for v in values)])
    text.flush()
    text.detach()


def write_json(out: IO[bytes], req: Request, resolution: str, conn: sqlite3.Connection) -> None:
    head = {
        "format": "rect-export",
        "version": 1,
        "generated_at": datetime.now(config.TZ).isoformat(timespec="seconds"),
        "timezone": str(config.TZ),
        "resolution": resolution,
        "from": req.first.isoformat(),
        "to": req.last.isoformat(),
        "columns": [KEY_COLUMN[resolution], *columns(resolution)],
    }
    out.write(json.dumps(head, indent=1)[:-2].encode() + b',\n "inverters": [')
    for i, inv in enumerate(req.inverters):
        out.write(b"," if i else b"")
        out.write(f'\n  {{"sn": {json.dumps(inv["sn"])}, "name": {json.dumps(inv["name"])}, "rows": ['.encode())
        for j, (key, values) in enumerate(rows(conn, resolution, inv["sn"], req.first, req.last)):
            line = json.dumps([key_text(key), *(rounded(v) for v in values)])
            out.write(f'{"," if j else ""}\n   {line}'.encode())
        out.write(b"\n  ]}")
    out.write(b"\n ]\n}\n")


def write_influx(out: IO[bytes], req: Request, resolution: str, conn: sqlite3.Connection) -> None:
    """Line protocol, timestamps in seconds: influx write --precision s."""
    names = columns(resolution)
    for inv in req.inverters:
        tags = f"rect,inverter={inv['sn']},resolution={resolution}"
        for key, values in rows(conn, resolution, inv["sn"], req.first, req.last):
            fields = ",".join(f"{n}={rounded(v)}" for n, v in zip(names, values) if v is not None)
            if fields:
                out.write(f"{tags} {fields} {int(key_start(key).timestamp())}\n".encode())


def sheet_names(inverters: list[dict]) -> list[str]:
    """Serial numbers as sheet names; spreadsheets allow at most 31 characters."""
    names: list[str] = []
    for inv in inverters:
        name, n = inv["sn"][:31], 2
        while name in names:
            name = f"{inv['sn'][:28]}~{n}"
            n += 1
        names.append(name)
    return names


def column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


XLSX_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
XLSX_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XLSX_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
XLSX_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{XLSX_MAIN}">
<numFmts count="2"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm"/><numFmt numFmtId="165" formatCode="yyyy-mm-dd"/></numFmts>
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>
"""


def write_xlsx(out: IO[bytes], req: Request, resolution: str, conn: sqlite3.Connection) -> None:
    names = sheet_names(req.inverters)
    header = [KEY_COLUMN[resolution], *columns(resolution)]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        sheets = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(len(names))
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f"{sheets}</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{XLSX_PKG_REL}">'
            f'<Relationship Id="rId1" Type="{XLSX_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/workbook.xml",
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="{XLSX_MAIN}" xmlns:r="{XLSX_REL}"><sheets>'
            + "".join(f'<sheet name={quoteattr(n)} sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names))
            + "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{XLSX_PKG_REL}">'
            + "".join(
                f'<Relationship Id="rId{i + 1}" Type="{XLSX_REL}/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
                for i in range(len(names))
            )
            + f'<Relationship Id="rId{len(names) + 1}" Type="{XLSX_REL}/styles" Target="styles.xml"/></Relationships>',
        )
        zf.writestr("xl/styles.xml", XLSX_STYLES)
        for i, inv in enumerate(req.inverters):
            with zf.open(f"xl/worksheets/sheet{i + 1}.xml", "w") as sheet:
                sheet.write(
                    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="{XLSX_MAIN}">'
                    '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                    '</sheetView></sheetViews><cols><col min="1" max="1" width="18" customWidth="1"/>'
                    f'<col min="2" max="{len(header)}" width="14" customWidth="1"/></cols><sheetData>'.encode()
                )
                cells = "".join(
                    f'<c r="{column_letter(c)}1" t="inlineStr" s="3"><is><t>{escape(h)}</t></is></c>' for c, h in enumerate(header)
                )
                sheet.write(f'<row r="1">{cells}</row>'.encode())
                for r, (key, values) in enumerate(rows(conn, resolution, inv["sn"], req.first, req.last), start=2):
                    if isinstance(key, datetime):
                        first = f'<c r="A{r}" s="1"><v>{(key.replace(tzinfo=None) - EXCEL_EPOCH).total_seconds() / 86400!r}</v></c>'
                    elif isinstance(key, date):
                        first = f'<c r="A{r}" s="2"><v>{(datetime.combine(key, datetime.min.time()) - EXCEL_EPOCH).days}</v></c>'
                    else:
                        first = f'<c r="A{r}" t="inlineStr"><is><t>{escape(key)}</t></is></c>'
                    cells = "".join(
                        f'<c r="{column_letter(c)}{r}"><v>{v}</v></c>'
                        for c, v in enumerate((rounded(v) for v in values), start=1)
                        if v is not None
                    )
                    sheet.write(f'<row r="{r}">{first}{cells}</row>'.encode())
                sheet.write(b"</sheetData></worksheet>")


ODS_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:number="urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0" '
    'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"'
)
ODS_DATE_PARTS = (
    '<number:year number:style="long"/><number:text>-</number:text>'
    '<number:month number:style="long"/><number:text>-</number:text><number:day number:style="long"/>'
)
ODS_STYLES = (
    "<office:automatic-styles>"
    f'<number:date-style style:name="Ndatetime">{ODS_DATE_PARTS}<number:text> </number:text>'
    '<number:hours number:style="long"/><number:text>:</number:text><number:minutes number:style="long"/></number:date-style>'
    f'<number:date-style style:name="Ndate">{ODS_DATE_PARTS}</number:date-style>'
    '<style:style style:name="cdatetime" style:family="table-cell" style:data-style-name="Ndatetime"/>'
    '<style:style style:name="cdate" style:family="table-cell" style:data-style-name="Ndate"/>'
    '<style:style style:name="chead" style:family="table-cell"><style:text-properties fo:font-weight="bold"/></style:style>'
    '<style:style style:name="cokey" style:family="table-column"><style:table-column-properties style:column-width="3.6cm"/></style:style>'
    '<style:style style:name="coval" style:family="table-column"><style:table-column-properties style:column-width="3cm"/></style:style>'
    "</office:automatic-styles>"
)
ODS_MANIFEST = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
    '<manifest:file-entry manifest:full-path="/" manifest:version="1.2" '
    'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
    '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
    "</manifest:manifest>"
)


def write_ods(out: IO[bytes], req: Request, resolution: str, conn: sqlite3.Connection) -> None:
    header = [KEY_COLUMN[resolution], *columns(resolution)]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        # The mimetype entry must come first and stay uncompressed.
        zf.writestr(zipfile.ZipInfo("mimetype"), FORMATS["ods"][1], compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/manifest.xml", ODS_MANIFEST)
        with zf.open("content.xml", "w") as content:
            content.write(
                f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-content {ODS_NS} office:version="1.2">'
                f"{ODS_STYLES}<office:body><office:spreadsheet>".encode()
            )
            for name, inv in zip(sheet_names(req.inverters), req.inverters):
                cells = "".join(
                    f'<table:table-cell table:style-name="chead" office:value-type="string"><text:p>{escape(h)}</text:p></table:table-cell>'
                    for h in header
                )
                content.write(
                    f"<table:table table:name={quoteattr(name)}>"
                    '<table:table-column table:style-name="cokey"/>'
                    f'<table:table-column table:style-name="coval" table:number-columns-repeated="{len(header) - 1}"/>'
                    f"<table:table-row>{cells}</table:table-row>".encode()
                )
                for key, values in rows(conn, resolution, inv["sn"], req.first, req.last):
                    if isinstance(key, datetime):
                        stamp = key.replace(tzinfo=None).isoformat(timespec="seconds")
                        first = f'<table:table-cell table:style-name="cdatetime" office:value-type="date" office:date-value="{stamp}"/>'
                    elif isinstance(key, date):
                        first = f'<table:table-cell table:style-name="cdate" office:value-type="date" office:date-value="{key.isoformat()}"/>'
                    else:
                        first = f'<table:table-cell office:value-type="string"><text:p>{escape(key)}</text:p></table:table-cell>'
                    cells = "".join(
                        "<table:table-cell/>" if v is None else f'<table:table-cell office:value-type="float" office:value="{v}"/>'
                        for v in (rounded(v) for v in values)
                    )
                    content.write(f"<table:table-row>{first}{cells}</table:table-row>".encode())
                content.write(b"</table:table>")
            content.write(b"</office:spreadsheet></office:body></office:document-content>")


WRITERS = {"csv": write_csv, "json": write_json, "xlsx": write_xlsx, "ods": write_ods, "influx": write_influx}


def info(req: Request) -> dict:
    """info.json of a ZIP export: what is in it, without any secrets."""

    def stamp(ts: int) -> str:
        return datetime.fromtimestamp(ts, config.TZ).isoformat(timespec="seconds")

    return {
        "format": "rect-export",
        "version": 1,
        "generated_at": datetime.now(config.TZ).isoformat(timespec="seconds"),
        "timezone": str(config.TZ),
        "from": req.first.isoformat(),
        "to": req.last.isoformat(),
        "sample_interval_s": BUCKET_S,
        "sample_retention_days": config.RETENTION_DAYS,
        "columns": {res: [KEY_COLUMN[res], *columns(res)] for res in RESOLUTIONS},
        "inverters": [
            {
                "sn": inv["sn"],
                "name": inv["name"],
                "battery_sn": inv["bms_sn"],
                "first_seen": stamp(inv["first_seen"]),
                "last_seen": stamp(inv["last_seen"]),
            }
            for inv in req.inverters
        ],
        "notes": "5min: mean power per 5 minutes in W (soc in percent), the time is the start of the interval. "
        "day and month: energy in Wh. 5-minute values are deleted after sample_retention_days; "
        "day values are kept.",
    }


def build(db_path: Path, req: Request) -> IO[bytes]:
    """Writes the export into a temporary file and returns it, rewound. The caller closes it."""
    out = tempfile.TemporaryFile()
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if req.resolution == ALL:
            ext = FORMATS[req.fmt][0]
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("info.json", json.dumps(info(req), indent=1, ensure_ascii=False))
                for resolution in RESOLUTIONS:
                    with zf.open(f"rect-{resolution}.{ext}", "w") as part:
                        WRITERS[req.fmt](part, req, resolution, conn)
        else:
            WRITERS[req.fmt](out, req, req.resolution, conn)
    except BaseException:
        out.close()
        raise
    finally:
        conn.close()
    out.seek(0)
    return out
