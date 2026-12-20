# jadwal-pelayanan

Fills in the church service schedule in Google Sheets, one quarter at a time. It reads who served before, keeps everything you already entered, and fills the empty cells fairly.

## Every quarter

1. **In the sheet**, set **Acara** for each Saturday and enter the **Preacher** names you know.
2. **In `config.txt`**, set `scheduling_start` and `scheduling_end`.
3. **In `unavailability.txt`**, enter who is away and when.
4. **Preview.** This never changes the sheet:

   ```bash
   .venv/bin/python scheduler.py
   ```

5. **Fill in the sheet:**

   ```bash
   .venv/bin/python scheduler.py --write
   ```

Both commands give the same schedule, as long as the sheet and the text files stay the same.

## How it reads the sheet

| Cell | Meaning |
|------|---------|
| a name | Kept, never overwritten. Counts for gaps and fair turns |
| `-` | Nobody, on purpose. Left alone |
| empty | Filled in by the scheduler |

| Acara | What is filled in |
|-------|-------------------|
| `Penelaahan Alkitab` | Leader, Musik, Piket |
| `Kebaktian` | Liturgis, Musik, Multimedia, Akomodasi, Masak, Piket |
| `Libur`, `Retret`, `Bible Camp Pemuridan` | `-` everywhere |
| empty | The 1st, 3rd and 5th Saturday of the month become Penelaahan Alkitab, the others Kebaktian |

- Roles an event doesn't need get `-`.
- **Preacher** of a Kebaktian is always yours to enter. If it is someone from `sheet_config.txt`, that person gets no other role that day, and doesn't lead within the minimum gap before or after. Guest preachers are ignored.
- **Catatan** is not assigned (it only gets `-` when there is no service).
- A Saturday without a row gets a new row, and a year without a tab gets a new tab, with formatting and dropdowns copied from existing rows.

### Changing the schedule

- **One person:** pick another name in the sheet.
- **Let it choose again:** empty the cells with the Delete key, then run it again. Choosing `-` doesn't work, because that means "nobody".
- **A different arrangement:** change `seed` in `config.txt` before writing. This only matters when several people are equally suitable, so sometimes nothing changes.
- **A different event:** after changing Acara, empty the rest of that row's cells too.

If nobody is available for a role, it stays empty and you get a warning.

## Rules

| Rule | |
|------|---|
| One role per person per day, and one per group | Always |
| Minimum gap in weeks for the same role or a related one (e.g. Leader, Liturgis and Preacher) | Always |
| Nobody is assigned on a date they are away. Their group can still serve | Always |
| If the Masak group is already known, its members get no other role that day | Always |
| Members of the Piket group get no other role that day | If possible |
| Fewest turns first, then longest ago | If possible |

Names you enter yourself are kept even if they break a rule. You get a warning if someone is away or has two roles on one day.

**Not covered yet:** the scheduler may choose a Masak group that the liturgist or musician of that day belongs to. Check this in the preview.

## Files

| File | Contents |
|------|----------|
| `config.txt` | Dates, seed, and the rules for each role |
| `unavailability.txt` | Who is away when. Private, not in git |
| `groups.txt` | Members of each group |
| `rosters/<role>.txt` | Who can do each role: one name per line, `#` to pause someone |
| `sheet_config.txt` | Links to the sheets, and full names. Private, not in git |
| `scheduler.py` | Chooses who serves when |
| `sheets.py` | Reads and writes Google Sheets |
| `unit-tests/` | Tests, which need no internet or Google key |

### config.txt

```
scheduling_start: 2027-01-01
scheduling_end: 2027-03-31
seed: 42

pemimpin-ibadah: min_gap=4, type=individual, week=even, service_type=pemimpin
piket: min_gap=2, type=group, week=all
```

| Field | Meaning |
|-------|---------|
| `min_gap` | Minimum weeks between two turns |
| `type` | `individual` or `group` |
| `week` | `odd` = Penelaahan Alkitab, `even` = Kebaktian, `all` = both |
| `service_type` | Optional. Roles with the same value share their gaps and turns |
| `hidden` | Optional. `true` = never chosen by the scheduler, only entered by you (Preacher) |

Keep the fields in this order. Each role belongs to a column of the sheet, listed in `ROLE_COLUMN` in `sheets.py`.

### unavailability.txt

Create this file yourself. Without it, everyone counts as available.

```
Anna: 2027-01-30, 2027-02-20
Budi: 2027-02-15 to 2027-03-15, 2027-03-27
```

### sheet_config.txt

Copy `sheet_config.example.txt` to get started.

- `read_from`: the sheet with past schedules.
- `write_to`: the sheet to fill in. Earlier quarters in it count as history too. Without it, `read_from` is used for both.
- `history_weeks`: how far back to look.
- One line per person: the name used in `rosters/`, then the full name in the sheet, then any other spellings.

For a new year in a separate file, use *File > Make a copy* in Google Sheets to keep the dropdowns, and empty the copied rows. Then set `read_from` to the old file and `write_to` to the new one.

## Setup (once)

1. [Create a Google Cloud project](https://console.cloud.google.com/projectcreate) and enable the [Google Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com) in it.
2. Under [Service Accounts](https://console.cloud.google.com/iam-admin/serviceaccounts), create one. Open it and choose *Keys > Add key > Create new key > JSON*.
3. Save that file as `~/.config/gspread/service_account.json`. Treat it like a password.
4. Share the sheets with the service account's email address: **Editor** for `write_to`, and at least **Viewer** for `read_from`.
5. Copy `sheet_config.example.txt` to `sheet_config.txt` and fill it in.
6. Install the Google Sheets library (needs Python 3.10 or newer):

   ```bash
   python3 -m venv --without-pip .venv && python3 -m pip --python .venv/bin/python install gspread
   ```

## Tests

```bash
.venv/bin/python -m unittest discover -s unit-tests
```

## License

Free to use and modify.
