"""Offline tests: the spreadsheet is a list of rows, with made-up names."""
import contextlib
import io
import random
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scheduler as s
import sheets

HEADER = ["Tanggal", "Acara", "Preacher", "Leader", "Liturgis", " Musik", "Multimedia",
          "Akomodasi", "Catatan", "Masak", "Piket", "Events"]
PA, KEB = "Penelaahan Alkitab", "Kebaktian"
PEOPLE = ["Anna", "Budi", "Citra", "Dewi", "Eko", "Fajar", "Gita", "Hadi"]


def role(week, kind="individual", gap=4, service=None, hidden=False):
    return {"week": week, "type": kind, "min_gap": gap, "service_type": service, "hidden": hidden}


ROLES = {
    "pemimpin-pa-besar": role("odd", service="pemimpin"),
    "pemimpin-ibadah": role("even", service="pemimpin"),
    "pembawa-khotbah": role("all", service="pemimpin", hidden=True),
    "pemusik-pa-besar": role("odd", service="pemusik"),
    "pemusik-ibadah": role("even", service="pemusik"),
    "piket": role("all", "group", gap=2),
    "masak": role("even", "group", gap=2),
    "akomodasi": role("even", gap=2),
    "multimedia": role("even", gap=2),
}


def row(day, event="", **cells):
    out = [day, event] + [""] * (len(HEADER) - 2)
    for column, value in cells.items():
        out[[h.strip() for h in HEADER].index(column)] = value
    return out


def make_names():
    full = {p: [f"{p} Full"] for p in PEOPLE}
    full["Budi"] = ["Budi Full", "Full Budi"]
    return sheets.Names(full)


def apply(grids, titles, requests):
    """Minimal stand-in for the Sheets API. grids: {sheet_id: rows}."""
    for request in requests:
        (kind, body), = request.items()
        if kind == "addSheet":
            p = body["properties"]
            assert p["sheetId"] not in grids
            grids[p["sheetId"]], titles[p["sheetId"]] = [], p["title"]
        elif kind == "insertDimension":
            r = body["range"]
            count = r["endIndex"] - r["startIndex"]
            grids[r["sheetId"]][r["startIndex"]:r["startIndex"]] = [[] for _ in range(count)]
        elif kind == "copyPaste" and body["pasteType"] == "PASTE_NORMAL":
            src, dst = body["source"], body["destination"]
            grid = grids[dst["sheetId"]]
            while len(grid) < dst["endRowIndex"]:
                grid.append([])
            grid[dst["startRowIndex"]] = list(grids[src["sheetId"]][src["startRowIndex"]])
        elif kind == "copyPaste":
            # The style source must be a dated row, not a separator or the group list.
            src = body["source"]
            assert sheets.parse_date(grids[src["sheetId"]][src["startRowIndex"]][0])
        elif kind == "updateCells":
            at = body["start"]
            grid = grids[at["sheetId"]]
            while len(grid) <= at["rowIndex"]:
                grid.append([])
            line = grid[at["rowIndex"]]
            for i, cell in enumerate(body["rows"][0]["values"], start=at["columnIndex"]):
                while len(line) <= i:
                    line.append("")
                assert line[i] == "", f"would overwrite {line[i]!r}"
                line[i] = cell.get("userEnteredValue", {}).get("stringValue", "")


class SheetTests(unittest.TestCase):
    def setUp(self):
        random.seed(1)
        groups = [f"Group {i}" for i in range(1, 7)]
        patcher = mock.patch.object(
            s, "parse_roster",
            lambda r: groups if ROLES[r]["type"] == "group" else list(PEOPLE),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_schedule(self, grid, start, end, title="2026", unavail=None,
                     history_grid=None):
        """Returns (data, result, grids after writing, stderr)."""
        names = make_names()
        tabs = [sheets.parse_tab(title, 0, grid)] if grid else []
        read = [sheets.parse_tab("2026", 0, history_grid)] if history_grid else tabs
        data = sheets.read_tabs(read, tabs, ROLES, names, start, end, 26, s.default_week)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result, saturdays = s.schedule(ROLES, start, end, {}, unavail or {}, data)
        requests, self.summary = sheets.build_requests(
            tabs, result, saturdays, ROLES, names, data, s.default_week, read[-1].columns
        )
        grids, self.titles = {0: [list(r) for r in grid]}, {0: title}
        apply(grids, self.titles, requests)
        self.requests = requests
        return data, result, grids, err.getvalue()

    def test_history_comes_from_the_right_columns(self):
        grid = [HEADER,
                row("5.9.2026", PA, Leader="Anna Full", Musik="Budi Full", Piket="Group 1"),
                row("12.9.2026", KEB, Preacher="Citra Full", Liturgis="Dewi Full", Musik="Eko Full"),
                row("19.9.2026", KEB, Preacher="Pdt. Guest", Liturgis="Stranger")]
        data, *_ = self.run_schedule(grid, date(2026, 10, 1), date(2026, 10, 3))
        h = data.history
        self.assertEqual(h["pemimpin-pa-besar"], {"Anna": [date(2026, 9, 5)]})
        self.assertEqual(h["pemusik-pa-besar"], {"Budi": [date(2026, 9, 5)]})
        self.assertEqual(h["pemusik-ibadah"], {"Eko": [date(2026, 9, 12)]})
        self.assertEqual(h["pembawa-khotbah"], {"Citra": [date(2026, 9, 12)]})
        # An unknown liturgist is reported, a guest preacher isn't.
        self.assertEqual(len(data.warnings), 1)
        self.assertIn("Stranger", data.warnings[0])

    def test_preacher_is_kept_free_before_and_after_the_sermon(self):
        days = ["3.10.2026", "10.10.2026", "17.10.2026", "24.10.2026", "31.10.2026",
                "7.11.2026", "14.11.2026"]
        for seed in range(20):
            random.seed(seed)
            grid = [HEADER] + [row(d, PA if i % 2 == 0 else KEB) for i, d in enumerate(days)]
            grid[4] = row("24.10.2026", KEB, Preacher="Anna Full")
            _, result, _, _ = self.run_schedule(grid, date(2026, 10, 1), date(2026, 11, 14))
            for d, assigned in result.items():
                for r in ("pemimpin-pa-besar", "pemimpin-ibadah"):
                    if assigned.get(r) == "Anna":
                        self.assertGreaterEqual(abs((d - date(2026, 10, 24)).days), 28)
            others = {r: c for r, c in result[date(2026, 10, 24)].items() if c == "Anna"}
            self.assertEqual(others, {"pembawa-khotbah": "Anna"})

    def test_event_column_beats_week_parity(self):
        grid = [HEADER, row("3.10.2026", KEB), row("10.10.2026", PA), row("17.10.2026", "Retret")]
        _, result, _, _ = self.run_schedule(grid, date(2026, 10, 1), date(2026, 10, 17))
        self.assertIn("pemimpin-ibadah", result[date(2026, 10, 3)])
        self.assertNotIn("masak", result[date(2026, 10, 10)])
        self.assertEqual(result[date(2026, 10, 17)], {})

    def test_no_service_events_get_dashes(self):
        grid = [HEADER, row("3.10.2026", "Retret"),
                row("10.10.2026", "Bible Camp Pemuridan", Catatan="Anna Full"),
                row("17.10.2026", "Something else"), row("24.10.2026", "Libur"),
                row("31.10.2026", "Libur", Piket="Group 1")]
        data, _, grids, _ = self.run_schedule(grid, date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(grids[0][1], ["3.10.2026", "Retret"] + ["-"] * 9 + [""])
        self.assertEqual(grids[0][2][8], "Anna Full")  # entries already there are kept
        self.assertEqual(grids[0][3], grid[3])
        self.assertEqual(grids[0][4], ["24.10.2026", "Libur"] + ["-"] * 9 + [""])
        self.assertEqual(len(data.warnings), 1)
        self.assertIn("31.10.2026 is Libur, but the sheet still has a name in Piket", data.warnings[0])

    def test_only_blank_cells_are_filled(self):
        # apply() itself asserts that nothing is overwritten.
        grid = [HEADER, row("10.10.2026", KEB, Liturgis="Anna Full", Masak="-", Events="Online"),
                [], ["Groups", "Group 1"]]
        _, _, grids, _ = self.run_schedule(grid, date(2026, 10, 10), date(2026, 10, 10))
        cells = dict(zip([h.strip() for h in HEADER], grids[0][1]))
        self.assertEqual((cells["Liturgis"], cells["Masak"], cells["Events"]),
                         ("Anna Full", "-", "Online"))
        self.assertTrue(cells["Musik"].endswith("Full") and cells["Piket"].startswith("Group"))
        self.assertEqual((cells["Leader"], cells["Preacher"]), ("-", ""))
        self.assertEqual(grids[0][3], ["Groups", "Group 1"])

    def test_second_run_changes_nothing(self):
        grid = [HEADER, row("3.10.2026", PA), row("10.10.2026", KEB)]
        args = date(2026, 10, 1), date(2026, 10, 10)
        _, _, first, _ = self.run_schedule(grid, *args)
        _, _, second, _ = self.run_schedule(first[0], *args)
        self.assertEqual(first, second)
        self.assertEqual(self.summary, [])

    def test_unfillable_role_stays_blank(self):
        grid = [HEADER, row("10.10.2026", KEB)]
        with mock.patch.object(s, "parse_roster", lambda r: []):
            _, _, grids, _ = self.run_schedule(grid, date(2026, 10, 10), date(2026, 10, 10))
        cells = dict(zip([h.strip() for h in HEADER], grids[0][1]))
        self.assertEqual((cells["Musik"], cells["Masak"]), ("", ""))

    def test_group_piket_is_soft_but_masak_is_not(self):
        d = date(2026, 10, 10)
        tab = [HEADER, row("10.10.2026", KEB, Piket="Group 1", Masak="Group 2")]
        names = make_names()
        data = sheets.read_tabs(*[[sheets.parse_tab("2026", 0, tab)]] * 2, ROLES, names, d, d, 26,
                                s.default_week)

        def musician(roster, groups):
            with mock.patch.object(s, "parse_roster", lambda r: roster if r == "pemusik-ibadah" else []):
                result, _ = s.schedule(ROLES, d, d, groups, {}, data)
            return result[d]["pemusik-ibadah"]

        groups = {"Group 1": ["Anna"], "Group 2": ["Budi"]}
        self.assertEqual(musician(["Anna", "Citra"], groups), "Citra")
        self.assertEqual(musician(["Anna", "Budi"], groups), "Anna")
        self.assertEqual(musician(["Budi"], groups), "")

    def test_missing_dates_are_inserted_in_order(self):
        grid = [HEADER, row("3.10.2026", PA), [], row("17.10.2026", PA), [], ["Groups", "Group 1"]]
        _, _, grids, _ = self.run_schedule(grid, date(2026, 10, 1), date(2026, 10, 31))
        dates = [r[0] for r in grids[0] if r and sheets.parse_date(r[0])]
        self.assertEqual(
            dates, ["3.10.2026", "10.10.2026", "17.10.2026", "24.10.2026", "31.10.2026"])
        self.assertEqual(grids[0][-1], ["Groups", "Group 1"])
        # Google copies formatting and dropdowns separately; new rows need both.
        pasted = [r["copyPaste"]["pasteType"] for r in self.requests if "copyPaste" in r]
        self.assertEqual(pasted.count("PASTE_FORMAT"), pasted.count("PASTE_DATA_VALIDATION"))

    def test_new_year_gets_a_new_tab(self):
        grid = [HEADER, row("19.12.2026", PA, Leader="Anna Full"), [], ["Groups", "Group 1"]]
        _, _, grids, _ = self.run_schedule(grid, date(2027, 1, 1), date(2027, 1, 31))
        self.assertEqual(self.titles[2027], "2027")
        self.assertEqual(grids[0], grid)
        self.assertEqual(grids[2027][0], HEADER)
        self.assertEqual([r[0] for r in grids[2027][1:]],
                         ["2.1.2027", "9.1.2027", "16.1.2027", "23.1.2027", "30.1.2027"])

    def test_separate_read_and_write_sheets(self):
        d = date(2026, 10, 3)
        past = [HEADER, row("26.9.2026", PA, Leader="Anna Full"), row("3.10.2026", PA, Leader="Budi Full")]
        target = [HEADER, row("26.9.2026", PA, Leader="Citra Full"), row("3.10.2026", PA, Musik="Dewi Full")]
        data, result, grids, _ = self.run_schedule(target, d, d, history_grid=past)
        self.assertEqual(data.history["pemimpin-pa-besar"], {"Anna": [date(2026, 9, 26)]})
        self.assertEqual(data.pins, {(d, "pemusik-pa-besar"): "Dewi"})
        self.assertIn("ignored", data.warnings[0])
        self.assertNotEqual(result[d]["pemimpin-pa-besar"], "Anna")
        self.assertEqual(grids[0][1], target[1])

    def test_earlier_quarters_in_the_write_sheet_count_as_history(self):
        past = [HEADER, row("19.12.2026", PA, Leader="Anna Full")]
        target = [HEADER, row("27.3.2027", PA, Leader="Budi Full"), row("3.4.2027", PA)]
        d = date(2027, 4, 3)
        data, result, _, _ = self.run_schedule(target, d, d, title="2027", history_grid=past)
        self.assertEqual(data.history["pemimpin-pa-besar"],
                         {"Anna": [date(2026, 12, 19)], "Budi": [date(2027, 3, 27)]})
        self.assertNotEqual(result[d]["pemimpin-pa-besar"], "Budi")

    def test_empty_write_sheet_gets_headers(self):
        past = [HEADER, row("19.12.2026", PA, Leader="Anna Full")]
        d = date(2027, 1, 2)
        _, _, grids, _ = self.run_schedule([], d, d, history_grid=past)
        self.assertEqual(grids[2027][0], [h.strip() for h in HEADER])
        self.assertEqual(grids[2027][1][0], "2.1.2027")

    def test_unavailability_formats(self):
        path = Path(__file__).parent / "_tmp_unavailability.txt"
        self.addCleanup(path.unlink)
        with mock.patch.object(s, "UNAVAIL_FILE", path):
            path.write_text("Anna : 2027-01-30 and 2027-02-20, 2027-03-01 to 2027-03-03\n")
            self.assertEqual(s.parse_unavailability(), {"Anna": {
                date(2027, 1, 30), date(2027, 2, 20),
                date(2027, 3, 1), date(2027, 3, 2), date(2027, 3, 3)}})
            path.write_text("Anna: next week\n")
            with self.assertRaisesRegex(ValueError, "line 1"):
                s.parse_unavailability()

    def test_config_links(self):
        path = Path(__file__).parent / "_tmp_sheet_config.txt"
        self.addCleanup(path.unlink)
        path.write_text("read_from: https://docs.google.com/spreadsheets/d/aaa/edit#gid=1\nAnna: Anna Full\n")
        self.assertEqual(sheets.load_sheet_config(path)[:2], ("aaa", "aaa"))
        path.write_text("read_from: aaa\nwrite_to: https://docs.google.com/spreadsheets/d/bbb/edit\n")
        self.assertEqual(sheets.load_sheet_config(path)[:2], ("aaa", "bbb"))

    def test_dashes_in_needed_roles_are_reported(self):
        tab = sheets.parse_tab("2026", 0, [HEADER, row(
            "3.10.2026", PA, Leader="-", Liturgis="-", Musik="Anna Full", Piket="Group 1")])
        out = io.StringIO()
        with mock.patch.object(sheets, "connect", lambda *_: mock.Mock(title="Fake")), \
                mock.patch.object(sheets, "fetch_tabs", lambda *_: [tab]), \
                mock.patch.object(sheets, "load_sheet_config", lambda: ("a", "a", 26, make_names())), \
                mock.patch.object(s, "parse_config",
                                  lambda: (ROLES, date(2026, 10, 3), date(2026, 10, 3), 42)), \
                mock.patch.object(s, "parse_unavailability", dict), \
                mock.patch.object(s, "parse_groups", dict), \
                contextlib.redirect_stdout(out):
            s.run()
        # Only the role this event needs is listed, not the usual "-" in the others.
        self.assertIn("3.10.2026  Leader\n", out.getvalue())

    def test_preview_is_repeatable_despite_library_randomness(self):
        outcomes = []
        for draws in (0, 3):
            def connect(*_):
                for _ in range(draws):
                    random.random()
                return mock.Mock(title="Fake")
            tab = sheets.parse_tab("2026", 0, [HEADER, row("3.10.2026", PA), row("10.10.2026", KEB)])
            with mock.patch.object(sheets, "connect", connect), \
                    mock.patch.object(sheets, "fetch_tabs", lambda *_: [tab]), \
                    mock.patch.object(sheets, "load_sheet_config", lambda: ("a", "a", 26, make_names())), \
                    mock.patch.object(s, "parse_config",
                                      lambda: (ROLES, date(2026, 10, 1), date(2026, 10, 31), 42)), \
                    mock.patch.object(s, "parse_unavailability", dict), \
                    mock.patch.object(s, "parse_groups", dict), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                s.run()
            outcomes.append(out.getvalue())
        self.assertIn("Leader=", outcomes[0])
        self.assertEqual(outcomes[0], outcomes[1])

    def test_spelling_follows_the_column(self):
        names = make_names()
        names.note_spelling("Multimedia", "Full Budi")
        self.assertEqual(names.to_full("Budi", "Multimedia"), "Full Budi")
        self.assertEqual(names.to_full("Budi", "Akomodasi"), "Budi Full")

    def test_conflicts_in_the_sheet_are_kept_with_a_warning(self):
        d = date(2026, 10, 10)
        grid = [HEADER, row("10.10.2026", KEB, Liturgis="Anna Full", Akomodasi="Anna Full",
                            Masak="Group 1", Piket="Group 1")]
        _, result, _, err = self.run_schedule(grid, d, d, unavail={"Anna": {d}})
        self.assertEqual(result[d]["pemimpin-ibadah"], "Anna")
        self.assertEqual(result[d]["akomodasi"], "Anna")
        self.assertIn("marked unavailable", err)
        self.assertIn("Anna has more than one role", err)
        self.assertIn("Group 1 has more than one role", err)

    def test_absent_people_are_not_chosen(self):
        d = date(2026, 10, 10)
        away = {p: {d} for p in PEOPLE if p not in ("Anna", "Budi", "Citra", "Dewi")}
        _, result, _, _ = self.run_schedule([HEADER, row("10.10.2026", KEB)], d, d, unavail=away)
        people = [c for r, c in result[d].items() if ROLES[r]["type"] == "individual"]
        self.assertEqual(sorted(people), ["Anna", "Budi", "Citra", "Dewi"])

    def test_project_config_matches_the_sheet_columns(self):
        roles, start, end, _ = s.parse_config()
        self.assertEqual(set(roles), set(sheets.ROLE_COLUMN))
        self.assertLess(start, end)

    def test_entry_on_another_weekday_counts_for_gaps(self):
        grid = [HEADER, row("24.12.2026", PA, Leader="Anna Full"), row("26.12.2026", PA)]
        _, result, grids, _ = self.run_schedule(grid, date(2026, 12, 20), date(2026, 12, 31))
        self.assertNotEqual(result[date(2026, 12, 26)]["pemimpin-pa-besar"], "Anna")
        self.assertEqual(grids[0][1], grid[1])  # not a Saturday, so never filled in


if __name__ == "__main__":
    unittest.main()
