"""Google Sheets side of the scheduler: read history and manual entries, write results.

Everything except connect() works on plain lists of strings, so it can be tested
without a network connection.

Rules for a role's cell on a date inside the scheduling range:
    name   -> locked: kept as is, and counted for gaps and load balancing
    "-"    -> deliberately nobody: left alone
    blank  -> the scheduler fills it
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

SHEET_CONFIG_FILE = Path(__file__).parent / "sheet_config.txt"

DATE_COLUMN = "Tanggal"
EVENT_COLUMN = "Acara"
NOBODY = "-"

# The event decides which roles are needed, in the same odd/even terms config.txt
# uses. Any other event needs none.
EVENT_WEEK = {"Penelaahan Alkitab": "odd", "Kebaktian": "even"}
# Events where nobody serves: every entry becomes "-".
NO_SERVICE_EVENTS = {"Libur", "Retret", "Bible Camp Pemuridan"}
WEEK_EVENT = {week: event for event, week in EVENT_WEEK.items()}

ROLE_COLUMN = {
    "pemimpin-pa-besar": "Leader",
    "pemimpin-ibadah": "Liturgis",
    "pembawa-khotbah": "Preacher",
    "pemusik-pa-besar": "Musik",
    "pemusik-ibadah": "Musik",
    "multimedia": "Multimedia",
    "akomodasi": "Akomodasi",
    "masak": "Masak",
    "piket": "Piket",
}


class SheetError(Exception):
    """A problem the user can fix; shown without a traceback."""


# ---------------------------------------------------------------- local config

class Names:
    """Translates between the short names in rosters/ and the sheet's full names."""

    def __init__(self, full_names):
        self.full_names = full_names  # {short: [full, other spelling, ...]}
        self._short = {}
        for short, fulls in full_names.items():
            for name in [short, *fulls]:
                self._short[name.casefold()] = short
        self._seen = {}  # {(column, short): spelling last used in that column}

    def to_short(self, text):
        return self._short.get(text.casefold())

    def note_spelling(self, column, text):
        short = self.to_short(text)
        if short:
            self._seen[(column, short)] = text

    def to_full(self, short, column):
        """Prefer the spelling already used in this column: its dropdown has that one."""
        if (column, short) in self._seen:
            return self._seen[(column, short)]
        return self.full_names.get(short, [short])[0]


def load_sheet_config(path=None):
    """Returns (read_id, write_id, history_weeks, Names).

    write_id equals read_id unless the file has its own write_to line.
    """
    path = path or SHEET_CONFIG_FILE
    if not path.exists():
        raise SheetError(
            f"{path.name} not found. Copy sheet_config.example.txt to {path.name} and fill it in."
        )
    links, history_weeks, full_names = {}, 26, {}
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = (p.strip() for p in line.partition(":"))
        if not sep or not value:
            raise SheetError(f"{path.name} line {lineno}: expected 'key: value', got: {line}")
        if key in ("read_from", "write_to"):
            match = re.search(r"/d/([\w-]+)", value)
            links[key] = match.group(1) if match else value
        elif key == "history_weeks":
            history_weeks = int(value)
        else:
            full_names[key] = [v.strip() for v in value.split(",") if v.strip()]
    if "read_from" not in links:
        raise SheetError(f"{path.name}: 'read_from' is missing")
    read_id = links["read_from"]
    return read_id, links.get("write_to", read_id), history_weeks, Names(full_names)


# --------------------------------------------------------------------- reading

@dataclass
class Row:
    number: int  # 0-based, as the Sheets API counts
    date: date
    cells: dict  # {column title: text}

    def get(self, column):
        return self.cells.get(column, "")


@dataclass
class Tab:
    title: str
    sheet_id: int
    columns: list  # column titles, in sheet order
    header_row: int
    rows: list


@dataclass
class SheetData:
    history: dict  # {role: {candidate: [dates]}}
    pins: dict = field(default_factory=dict)  # {(date, role): candidate}
    blocked: set = field(default_factory=set)  # {(date, role)} marked "-"
    weeks: dict = field(default_factory=dict)  # {date: "odd" | "even" | None}
    warnings: list = field(default_factory=list)


def parse_date(text):
    match = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text.strip())
    if not match:
        return None
    day, month, year = map(int, match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def format_date(d):
    return f"{d.day}.{d.month}.{d.year}"


def parse_tab(title, sheet_id, values):
    """Rows without a date (separators, repeated headers, the group list) are skipped."""
    header_row = next(
        (i for i, row in enumerate(values) if row and row[0].strip() == DATE_COLUMN), None
    )
    if header_row is None:
        raise SheetError(f"Tab '{title}' has no header row starting with '{DATE_COLUMN}'")
    columns = [c.strip() for c in values[header_row]]
    missing = {EVENT_COLUMN, *ROLE_COLUMN.values()} - set(columns)
    if missing:
        raise SheetError(f"Tab '{title}' is missing column(s): {', '.join(sorted(missing))}")
    rows = []
    for i, row in enumerate(values):
        d = parse_date(row[0]) if row else None
        if d:
            rows.append(Row(i, d, {c: v.strip() for c, v in zip(columns, row) if c}))
    return Tab(title, sheet_id, columns, header_row, rows)


def is_needed(role_cfg, week):
    return week is not None and role_cfg["week"] in ("all", week)


def read_tabs(read, write, roles, names, start, end, history_weeks, default_week):
    """The current range comes from the write tabs. History (before start) comes from
    both, because earlier quarters may have been written there already; for a date
    that is in both, the read tabs win.
    """
    data = SheetData(history={role: {} for role in roles})
    earliest = start - timedelta(weeks=history_weeks)
    read_rows = [r for tab in read for r in tab.rows]
    write_rows = [r for tab in write for r in tab.rows]
    read_dates = {r.date for r in read_rows}
    rows = sorted(
        [r for r in read_rows if r.date < start]
        + [r for r in write_rows if r.date >= start or r.date not in read_dates],
        key=lambda r: r.date,
    )
    if read is not write and any(start <= r.date <= end for r in read_rows):
        data.warnings.append(
            "The read_from sheet also has rows in this date range. They are ignored: "
            "entries to keep must be in the write_to sheet."
        )

    # The write sheet goes last, because its dropdowns are the ones that matter.
    for row in sorted(read_rows, key=lambda r: r.date) + sorted(write_rows, key=lambda r: r.date):
        for column in set(ROLE_COLUMN.values()):
            names.note_spelling(column, row.get(column))

    for row in rows:
        if not earliest <= row.date <= end:
            continue
        event = row.get(EVENT_COLUMN)
        week = EVENT_WEEK.get(event) if event else default_week(row.date)
        in_range = row.date >= start
        if in_range:
            data.weeks[row.date] = week
            if event in NO_SERVICE_EVENTS:
                names_left = [c for c in dict.fromkeys(ROLE_COLUMN.values())
                              if row.get(c) not in ("", NOBODY)]
                if names_left:
                    data.warnings.append(
                        f"{format_date(row.date)} is {event}, but the sheet still has a name in "
                        f"{', '.join(names_left)}. Empty the cell if nobody serves."
                    )

        for role, cfg in roles.items():
            column = ROLE_COLUMN.get(role)
            if column is None or not is_needed(cfg, week):
                continue
            text = row.get(column)
            if text == NOBODY:
                if in_range:
                    data.blocked.add((row.date, role))
                continue
            if not text:
                continue
            if cfg["type"] == "group":
                candidate = text
            else:
                candidate = names.to_short(text)
                if candidate is None:
                    # Guest preachers are expected to be unknown. Nobody else is.
                    if cfg["hidden"]:
                        continue
                    candidate = text
                    data.warnings.append(
                        f"{format_date(row.date)} {column}: '{text}' is not in "
                        f"{SHEET_CONFIG_FILE.name}, so it can't be matched to a roster name"
                    )
            if in_range:
                data.pins[(row.date, role)] = candidate
            else:
                data.history[role].setdefault(candidate, []).append(row.date)
    return data


# --------------------------------------------------------------------- writing

def build_requests(tabs, result, saturdays, roles, names, data, default_week, columns=None):
    """tabs are those of the spreadsheet to write to; columns are only used if it has none.

    Returns (requests, summary): one atomic Sheets batchUpdate, and text describing it.

    Only blank cells are ever written. Missing dates get a new row, and a missing
    year gets a new tab, both with formatting and dropdowns copied from existing rows.
    """
    requests, summary = [], []
    by_title = {tab.title: tab for tab in tabs}
    existing = {row.date: (tab, row) for tab in tabs for row in tab.rows}

    def wanted(d, week):
        if week is None:
            return {}  # an event we don't know: leave the row alone
        # "-" for roles the event doesn't have. A needed role that nobody could take
        # stays blank, and so does the preacher of a Kebaktian.
        needed = {ROLE_COLUMN[r] for r in roles if r in ROLE_COLUMN and is_needed(roles[r], week)}
        if week == "odd":
            needed.discard("Preacher")  # a PA has no sermon
        cells = {c: NOBODY for c in ROLE_COLUMN.values() if c not in needed}
        for role, chosen in result[d].items():
            column = ROLE_COLUMN.get(role)
            if chosen and column and (d, role) not in data.pins:
                cells[column] = (
                    chosen if roles[role]["type"] == "group" else names.to_full(chosen, column)
                )
        return cells

    def describe(title, d, cells, note=""):
        shown = {c: v for c, v in cells.items() if c != DATE_COLUMN}
        if shown:
            filled = ", ".join(f"{c}={v}" for c, v in shown.items() if v != NOBODY)
            summary.append(f"{title}  {format_date(d):>10}{note}  {filled or 'only -'}")

    missing = {}  # {tab title: [(date, cells)]}
    for d in saturdays:
        if d not in existing:
            week = default_week(d)
            cells = wanted(d, week)
            cells.update({DATE_COLUMN: format_date(d), EVENT_COLUMN: WEEK_EVENT[week]})
            missing.setdefault(str(d.year), []).append((d, cells))
            continue
        tab, row = existing[d]
        week = data.weeks[d]
        if row.get(EVENT_COLUMN) in NO_SERVICE_EVENTS:
            cells = {c: NOBODY for c in [*ROLE_COLUMN.values(), "Catatan"] if c in tab.columns}
        else:
            cells = wanted(d, week)
        if week is not None:
            cells[EVENT_COLUMN] = WEEK_EVENT[week]
        cells = {c: v for c, v in cells.items() if not row.get(c)}
        for column, value in cells.items():
            requests.append(_write(tab.sheet_id, row.number, tab.columns.index(column), [value]))
        describe(tab.title, d, cells)

    for title, new_rows in missing.items():
        if title in by_title:
            tab = by_title[title]
        else:
            source = max(tabs, key=lambda t: t.title, default=None)
            used = {t.sheet_id for t in tabs}
            sheet_id = next(i for i in range(int(title), int(title) + 1000) if i not in used)
            tab = Tab(title, sheet_id, source.columns if source else columns, 0, [])
            requests.append({"addSheet": {"properties": {"sheetId": sheet_id, "title": title}}})
            if source:
                requests.append(_copy(source, source.header_row, tab, 0, 1, "PASTE_NORMAL"))
                summary.append(f"{title}  new tab, styled like '{source.title}'")
            else:
                requests.append(_write(sheet_id, 0, 0, columns))
                summary.append(f"{title}  new tab, without formatting or dropdowns")

        # Insert each block under the last earlier date. Working bottom-up keeps
        # the row numbers of the blocks still to come valid.
        blocks = {}
        for d, cells in new_rows:
            anchor = max((r.number for r in tab.rows if r.date < d), default=tab.header_row)
            blocks.setdefault(anchor, []).append((d, cells))
            describe(title, d, cells, "  (new row)")
        for anchor in sorted(blocks, reverse=True):
            block = blocks[anchor]
            first = anchor + 1
            requests.append({"insertDimension": {
                "range": {"sheetId": tab.sheet_id, "dimension": "ROWS",
                          "startIndex": first, "endIndex": first + len(block)},
                "inheritFromBefore": False,
            }})
            style_tab = tab if tab.rows else max(
                (t for t in tabs if t.rows), key=lambda t: t.title, default=None
            )
            if style_tab:
                style_row = max(
                    (r.number for r in style_tab.rows if r.date.weekday() == 5),
                    default=style_tab.rows[-1].number,
                )
                if style_tab is tab and style_row >= first:
                    style_row += len(block)
                # Google copies formatting and dropdowns separately.
                for paste_type in ("PASTE_FORMAT", "PASTE_DATA_VALIDATION"):
                    requests.append(
                        _copy(style_tab, style_row, tab, first, len(block), paste_type)
                    )
            for i, (_, cells) in enumerate(block):
                values = [cells.get(c, "") for c in tab.columns]
                requests.append(_write(tab.sheet_id, first + i, 0, values))
    return requests, summary


def _write(sheet_id, row, column, values):
    # stringValue, because the sheet keeps its dates as text.
    return {"updateCells": {
        "start": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": column},
        "rows": [{"values": [
            {"userEnteredValue": {"stringValue": v}} if v else {} for v in values
        ]}],
        "fields": "userEnteredValue",
    }}


def _copy(source, source_row, target, target_row, count, paste_type):
    def grid(tab, row, rows):
        return {"sheetId": tab.sheet_id, "startRowIndex": row, "endRowIndex": row + rows,
                "startColumnIndex": 0, "endColumnIndex": len(source.columns)}
    return {"copyPaste": {"source": grid(source, source_row, 1),
                          "destination": grid(target, target_row, count),
                          "pasteType": paste_type}}


# ------------------------------------------------------------------ connection

def connect(spreadsheet_id, setting):
    try:
        import gspread
    except ImportError:
        raise SheetError("gspread is not installed. See 'Google Sheets setup' in README.md.")
    try:
        return gspread.service_account().open_by_key(spreadsheet_id)
    except FileNotFoundError:
        raise SheetError(
            "No service account key at ~/.config/gspread/service_account.json. "
            "See 'Google Sheets setup' in README.md."
        )
    except (PermissionError, gspread.exceptions.SpreadsheetNotFound):
        raise SheetError(
            f"The service account can't open the {setting} spreadsheet. Share it with the client_email "
            "in your service_account.json, as Editor, and check that the Google Sheets API "
            "is enabled in its Google Cloud project."
        )


def fetch_tabs(spreadsheet, start, end, history_weeks):
    """Schedule tabs are the ones named after a year."""
    first_year = (start - timedelta(weeks=history_weeks)).year
    return [
        parse_tab(ws.title, ws.id, ws.get_all_values())
        for ws in spreadsheet.worksheets()
        if re.fullmatch(r"\d{4}", ws.title) and first_year <= int(ws.title) <= end.year
    ]
