# Project context: jadwal-pelayanan

Notes for whoever changes the code. How to use it is in [README.md](README.md).

## Architecture

Google Sheets is both the input and the output. Text files hold the rules.

- `scheduler.py`: reads the text files, chooses people (`schedule()`), and runs the whole thing (`run()`).
- `sheets.py`: turns tabs into data (`read_tabs()`) and a result into one batch update (`build_requests()`). Only `connect()`, `fetch_tabs()` and the final `batch_update()` in `run()` use the network, so everything else can be tested with plain lists.

Flow of `run()`: `fetch_tabs` → `read_tabs` → `schedule` → `build_requests` → `batch_update` (only with `--write`).

## Concepts

- **History**: entries before `scheduling_start`, from both spreadsheets. If a date is in both, `read_from` wins.
- **Pin**: a name already in the sheet within the date range. It is applied before anything is chosen for that date. Choices also keep their distance from pins *later* in the range.
- **Blocked**: a `-` in a role the event needs. It means nobody, on purpose.
- **Week**: `odd` is Penelaahan Alkitab, `even` is Kebaktian. The names come from the usual rhythm (1st/3rd/5th and 2nd/4th Saturday), but Acara decides. The rhythm is only used when Acara is empty.
- **`service_type`**: roles that share it also share gaps and turn counts.
- **Hidden role**: `pembawa-khotbah`. It is never chosen automatically, but a known person in Preacher counts for the gaps of the other `pemimpin` roles.

## How people are chosen

It is a greedy algorithm: dates in order, and within a date the role with the smallest roster first. For each role:

1. Drop everyone who is away, already serving by name, in the Masak group, or within the minimum gap.
2. Prefer people whose group has no duty that day. Only use the others if nobody else is left.
3. Take the one with the fewest turns, then the longest ago, then at random (`seed`).

There is no backtracking, so a role can stay empty even when a different earlier choice would have left someone free.

## Things to keep in mind

- **Only empty cells are written**, plus new rows and tabs, in one atomic batch update. The tests fail if a filled cell would be overwritten.
- **Conflicts in pins only warn**, because they record what people decided.
- **Dates are text** in the sheet (`2.1.2027`), so they are written as text.
- **Spelling depends on the column**: the dropdowns spell some names differently, so the last spelling seen in a column is used.
- **Formatting and dropdowns are copied separately**: `PASTE_FORMAT` alone leaves out the dropdowns.
- **The seed is set right before `schedule()`**, because the Google libraries may draw random numbers too.
- **The repository is public**: links and full names belong in `sheet_config.txt` and absences in `unavailability.txt`, both ignored by git. Tests use made-up names.

## Ideas

- Never choose a Masak group that the leader, liturgist or musician of that day belongs to
- Backtracking, for quarters with many absences
- Balancing turns across all roles, not only within a `service_type`
- A maximum number of turns per person
- Assigning Catatan
