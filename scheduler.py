"""Fills in the church service schedule in Google Sheets, one quarter at a time.

Without options it only previews. With --write it fills in the sheet.
"""
import argparse
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import sheets

BASE_DIR = Path(__file__).parent
ROSTERS_DIR = BASE_DIR / "rosters"
CONFIG_FILE = BASE_DIR / "config.txt"
GROUPS_FILE = BASE_DIR / "groups.txt"
UNAVAIL_FILE = BASE_DIR / "unavailability.txt"


def parse_config():
    roles = {}
    start = end = None
    seed = 42
    with open(CONFIG_FILE) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("scheduling_start:"):
                start = datetime.strptime(line.split(":", 1)[1].strip(), "%Y-%m-%d").date()
            elif line.startswith("scheduling_end:"):
                end = datetime.strptime(line.split(":", 1)[1].strip(), "%Y-%m-%d").date()
            elif line.startswith("seed:"):
                seed = int(line.split(":", 1)[1].strip())
            else:
                match = re.match(
                    r"([\w-]+):\s*min_gap=(\d+),\s*type=(individual|group),\s*week=(odd|even|all)"
                    r"(?:,\s*service_type=(\w+))?(?:,\s*hidden=(true|false))?",
                    line,
                )
                if match:
                    roles[match.group(1)] = {
                        "min_gap": int(match.group(2)),
                        "type": match.group(3),
                        "week": match.group(4),
                        "service_type": match.group(5),
                        "hidden": match.group(6) == "true",
                    }
    return roles, start, end, seed


def parse_groups():
    groups = {}
    if not GROUPS_FILE.exists():
        return groups
    with open(GROUPS_FILE) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, members = line.split(":", 1)
            groups[name.strip()] = [m.strip() for m in members.split(",")]
    return groups


def parse_roster(role_name):
    path = ROSTERS_DIR / f"{role_name}.txt"
    candidates = []
    if not path.exists():
        return candidates
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            candidates.append(line)
    return candidates


def parse_unavailability():
    unavail = {}
    if not UNAVAIL_FILE.exists():
        return unavail
    with open(UNAVAIL_FILE) as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                name, dates_str = line.split(":", 1)
                dates = unavail.setdefault(name.strip(), set())
                for part in re.split(r",|\band\b", dates_str):
                    first, _, last = part.partition(" to ")
                    d = datetime.strptime(first.strip(), "%Y-%m-%d").date()
                    end = datetime.strptime((last or first).strip(), "%Y-%m-%d").date()
                    while d <= end:
                        dates.add(d)
                        d += timedelta(days=1)
            except ValueError:
                raise ValueError(
                    f"unavailability.txt line {lineno}: expected 'Name: YYYY-MM-DD, "
                    f"YYYY-MM-DD to YYYY-MM-DD', got: {line}"
                )
    return unavail


def get_saturdays(start, end):
    dates = []
    d = start
    while d.weekday() != 5:
        d += timedelta(days=1)
    while d <= end:
        dates.append(d)
        d += timedelta(days=7)
    return dates


def saturday_week_number(date):
    """Returns which Saturday of the month this is (1-based)."""
    count = 0
    d = date.replace(day=1)
    while d <= date:
        if d.weekday() == 5:
            count += 1
        d += timedelta(days=1)
    return count


def default_week(date):
    """Odd or even by position in the month, for dates the sheet says nothing about."""
    return "odd" if saturday_week_number(date) % 2 == 1 else "even"


def warn(message):
    print(f"Warning: {message}", file=sys.stderr)


def get_sibling_roles(role, roles):
    """Get all roles sharing the same service_type (excluding self)."""
    st = roles[role].get("service_type")
    if not st:
        return []
    return [r for r in roles if r != role and roles[r].get("service_type") == st]


def schedule(roles, start, end, groups, unavail, sheet):
    """Returns ({date: {role: candidate, or "" if nobody is eligible}}, saturdays).

    sheet is a sheets.SheetData: the history, and what people already entered for
    these dates. Those entries are kept even if they conflict; that only warns.
    """
    saturdays = get_saturdays(start, end)
    saturday_set = set(saturdays)
    rosters = {role: parse_roster(role) for role in roles}

    # The sheet can hold entries on other weekdays (e.g. Christmas Eve). They are
    # never filled in, but they do count for gaps.
    all_dates = sorted(saturday_set | {d for d, _ in sheet.pins})
    result = {date: {} for date in all_dates}

    # Dates each candidate is already entered for, so that auto-assignment also
    # keeps its distance from entries later in the quarter.
    pinned_dates = {}
    for (d, role), cand in sheet.pins.items():
        pinned_dates.setdefault((role, cand), []).append(d)

    # Per role and candidate: the last date served, and how often
    last_assigned = {
        role: {cand: max(dates) for cand, dates in sheet.history[role].items()} for role in roles
    }
    total_count = {
        role: {cand: len(dates) for cand, dates in sheet.history[role].items()} for role in roles
    }

    for date in all_dates:
        named_today = set()  # people serving today by name
        used_groups = set()  # groups serving today
        group_members = set()  # people whose group serves today
        cooking_today = set()  # the part of group_members whose group does masak

        def assign(role, cand):
            result[date][role] = cand
            last_assigned[role][cand] = date
            total_count[role][cand] = total_count[role].get(cand, 0) + 1
            if roles[role]["type"] == "individual":
                named_today.add(cand)
            else:
                used_groups.add(cand)
                group_members.update(groups.get(cand, []))
                if role == "masak":
                    cooking_today.update(groups.get(cand, []))

        # Start with what is already in the sheet.
        pins = {role: cand for (d, role), cand in sheet.pins.items() if d == date}
        for role, cand in pins.items():
            if roles[role]["type"] == "individual":
                if date in unavail.get(cand, ()):
                    warn(f"In the sheet, {cand} is {role} on {date}, but is marked unavailable")
                if cand in named_today:
                    warn(f"In the sheet, {cand} has more than one role on {date}")
            elif cand in used_groups:
                warn(f"In the sheet, {cand} has more than one role on {date}")
            assign(role, cand)

        # Hidden roles (pembawa-khotbah) are never auto-assigned. They only get a
        # value from the sheet, and count for the gaps of their sibling roles.
        week = sheet.weeks.get(date, default_week(date))
        open_roles = [
            r for r in roles
            if date in saturday_set and sheets.is_needed(roles[r], week) and r not in pins
            and (date, r) not in sheet.blocked and not roles[r]["hidden"]
        ]
        # Smallest roster first, because it has the fewest alternatives.
        for role in sorted(open_roles, key=lambda r: len(rosters[r])):
            individual = roles[role]["type"] == "individual"
            min_gap_days = roles[role]["min_gap"] * 7
            related = [role, *get_sibling_roles(role, roles)]
            eligible = []
            fallback = []  # free, except that their group has a duty today

            for cand in rosters[role]:
                if individual:
                    # Being away only excuses the person, not their group.
                    if date in unavail.get(cand, ()) or cand in named_today | cooking_today:
                        continue
                elif cand in used_groups:
                    continue
                if any(
                    cand in last_assigned[r] and (date - last_assigned[r][cand]).days < min_gap_days
                    for r in related
                ):
                    continue
                if any(
                    0 < (d - date).days < min_gap_days
                    for r in related
                    for d in pinned_dates.get((r, cand), [])
                ):
                    continue
                if individual and cand in group_members:
                    fallback.append(cand)
                else:
                    eligible.append(cand)

            def score(cand):
                """Fewest turns first, then longest ago, then random."""
                count = sum(total_count[r].get(cand, 0) for r in related)
                served = [last_assigned[r][cand] for r in related if cand in last_assigned[r]]
                days_since = (date - max(served)).days if served else 9999
                return count, -days_since, random.random()

            if eligible or fallback:
                assign(role, min(eligible or fallback, key=score))
            else:
                result[date][role] = ""

    return result, saturdays


def run(write=False):
    roles, start, end, seed = parse_config()
    groups, unavail = parse_groups(), parse_unavailability()
    read_id, write_id, history_weeks, names = sheets.load_sheet_config()
    source = sheets.connect(read_id, "read_from")
    read = sheets.fetch_tabs(source, start, end, history_weeks)
    if not read:
        raise sheets.SheetError("The read_from spreadsheet has no tab named after a year in range")
    if write_id == read_id:
        target, tabs = source, read
    else:
        target = sheets.connect(write_id, "write_to")
        tabs = sheets.fetch_tabs(target, start, end, history_weeks)
    print(f"Reading history from: {source.title}")
    print(f"Filling in:           {target.title}")
    data = sheets.read_tabs(read, tabs, roles, names, start, end, history_weeks, default_week)
    for message in data.warnings:
        warn(message)

    # Seeded only now: the Google libraries draw random numbers too, which would
    # make --write differ from the preview.
    random.seed(seed)
    result, saturdays = schedule(roles, start, end, groups, unavail, data)

    for date in saturdays:
        for role, cand in result[date].items():
            if not cand:
                warn(f"Nobody is eligible for {role} on {date}, so it stays blank")

    skipped = {}
    for date, role in sorted(data.blocked):
        if not roles[role]["hidden"]:
            skipped.setdefault(date, []).append(sheets.ROLE_COLUMN[role])
    if skipped:
        print("\nSkipped, because the sheet has '-' there (nobody on purpose):")
        for date, columns in skipped.items():
            print(f"  {sheets.format_date(date):>10}  {', '.join(columns)}")
        print("To have these filled in, empty the cells (Delete key) and run this again.")

    requests, summary = sheets.build_requests(
        tabs, result, saturdays, roles, names, data, default_week, read[-1].columns
    )
    if not requests:
        print("\nNothing to fill in: no role has an empty cell in this date range.")
        return
    print("\n" + "\n".join(summary))
    if write:
        target.batch_update({"requests": requests})
        print("\nWritten to the sheet.")
    else:
        print("\nPreview only, the sheet was not changed. Add --write to fill it in.")


def main():
    parser = argparse.ArgumentParser(
        description="Preview the schedule for the dates in config.txt, or fill it in."
    )
    parser.add_argument("--write", action="store_true", help="fill in the empty cells of the sheet")
    parser.add_argument("--sheet", action="store_true", help=argparse.SUPPRESS)  # former name of the preview
    args = parser.parse_args()
    try:
        run(write=args.write)
    except (sheets.SheetError, ValueError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
