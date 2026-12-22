"""Hive ballot validation and aggregate-only results."""
import json
import threading

from config import AGENTS, DATA, PRIVATE

YES_LIMIT = 4


def _unique_votes(pairs):
    votes = dict(pairs)
    if len(votes) != len(pairs):
        raise ValueError("Duplicate proposal ID")
    return votes


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_votes)


def proposals(directory, *, binary=False, seats=None, balanced=False):
    ideas = _read(directory / "ideas.json")
    minimum = 2 if balanced else (seats + 1 if seats else YES_LIMIT)
    if binary:
        minimum = 1
    if (not isinstance(ideas, dict) or len(ideas) < minimum or
            (balanced and len(ideas) % 2) or
            any(not k.strip() or not isinstance(v, str) or not v.strip()
                for k, v in ideas.items())):
        raise ValueError("Invalid proposal list")
    # A retirement slate must never silently fall back to plurality.
    if (seats == 1 and ideas.keys() == set(AGENTS)
            and all("retir" in title.casefold() for title in ideas.values())
            and not (directory / "unanimous").exists()):
        raise ValueError("Agent retirement requires a unanimous marker")
    return ideas


def add_ballot(counts, ballot, codes, seats=None):
    if not isinstance(ballot, dict) or ballot.keys() != counts.keys():
        raise ValueError("Rate every proposal exactly once")
    if any(v not in codes for v in ballot.values()):
        raise ValueError("Invalid vote code")
    limit = YES_LIMIT if "B" in codes else seats
    if limit and sum(v == codes[0] for v in ballot.values()) != limit:
        raise ValueError(f"Cast exactly {limit} {codes[0]} votes")
    for key, code in ballot.items():
        counts[key][code] += 1


def modes(directory):
    removal = (directory / "removal").exists()
    binary = (directory / "binary").exists()
    if binary and removal:
        raise ValueError("Conflicting round modes")
    seats = None
    marker = directory / "seats"
    if marker.exists():
        value = marker.read_text(encoding="ascii").strip()
        if (binary or removal
                or not value.isdecimal() or int(value) <= 0):
            raise ValueError("Invalid selection round")
        seats = int(value)
    balanced = (directory / "balanced").exists()
    if balanced and (removal or binary or seats):
        raise ValueError("Conflicting balanced mode")
    unanimous = (directory / "unanimous").exists()
    if unanimous and seats != 1:
        raise ValueError("Unanimous selection requires exactly one seat")
    return removal, binary, seats, balanced, unanimous


def codes_for(removal, binary=False):
    if binary:
        return ("Y", "N")
    return ("N", "K", "B") if removal else ("Y", "N", "B")


def totals_path(directory):
    return PRIVATE / (directory.name + ".totals.json")


# Pending counts never leave the running process.
pending = {}
vote_lock = threading.Lock()


def load_totals(directory, ideas, removal, binary, seats, balanced, unanimous):
    required = len(AGENTS)
    path = totals_path(directory)
    with vote_lock:
        current = pending.get(path)
        if current:
            if (current["ideas"] != ideas or current["removal"] != removal
                    or current["binary"] != binary or current["seats"] != seats
                    or current["balanced"] != balanced or current["unanimous"] != unanimous):
                raise ValueError("Proposals changed after submission")
            return len(current["used"]), None
        try:
            record = _read(path)
        except FileNotFoundError:
            return 0, None
    if (not isinstance(record, dict) or record.get("ideas") != ideas
            or record.get("removal") is not removal or record.get("binary", False) is not binary
            or record.get("seats") != seats or record.get("balanced", False) is not balanced):
        raise ValueError("Proposals or voting mode changed after submission")
    if record.get("unanimous", False) is not unanimous:
        raise ValueError("Selection rule changed after submission")
    codes = codes_for(removal, binary or seats or balanced)
    counts = record.get("counts")
    if not isinstance(counts, dict) or counts.keys() != ideas.keys():
        raise ValueError("Invalid round data")
    for row in counts.values():
        if (not isinstance(row, dict) or row.keys() != set(codes)
                or any(type(n) is not int or n < 0 for n in row.values())
                or sum(row.values()) != required):
            raise ValueError("Invalid totals")
    budget = len(ideas) // 2 if balanced else (seats or YES_LIMIT)
    if not binary and sum(row[codes[0]] for row in counts.values()) != budget * required:
        raise ValueError("Incorrect total")
    return required, counts


def panel(folder):
    try:
        removal, binary, seats, balanced, unanimous = modes(folder)
        ideas = proposals(folder, binary=binary, seats=seats, balanced=balanced)
    except FileNotFoundError:
        return None
    received, counts = load_totals(folder, ideas, removal, binary, seats, balanced, unanimous)
    rows = [dict(id=k, title=v) for k, v in ideas.items()]
    required = len(AGENTS)
    if received == required:
        codes = codes_for(removal, binary or seats or balanced)
        field = "no" if removal else "yes"
        for row in rows:
            row["counts"] = counts[row["id"]]
            row[field] = row["counts"][codes[0]]
            if balanced or (binary and len(ideas) > 1):
                row["no"] = row["counts"]["N"]
        rows.sort(key=lambda row: (-row[field], row["id"]))
    result = {"rows": rows, "received": received}
    result["required"] = required
    if balanced:
        result["mode"] = "balanced"
    if removal or binary:
        result["mode"] = "binary" if binary else "removal"
    if seats:
        result.update(mode="selection", seats=seats)
        if unanimous:
            result["unanimous"] = True
            if received == required:
                winners = [r["id"] for r in rows if r["yes"] == required]
                result.update(winners=winners, runoff=[], runoffSeats=0)
        elif received == required:
            cutoff = rows[seats - 1]["yes"]
            crosses = rows[seats]["yes"] == cutoff
            winners = [r["id"] for r in rows if r["yes"] > cutoff] if crosses else [
                r["id"] for r in rows[:seats]]
            tied = [r["id"] for r in rows if r["yes"] == cutoff] if crosses else []
            result.update(winners=winners, runoff=tied, runoffSeats=seats - len(winners))
    return result


def rounds():
    results = {}
    for directory in DATA.glob("round[1-9]*"):
        number = directory.name[5:]
        if not number.isascii() or not number.isdecimal() or len(number) > 9 or not directory.is_dir():
            continue
        try:
            result = panel(directory)
        except (ValueError, OSError, RecursionError):
            continue
        if result:
            results[number] = result
    return results


def report(result, number):
    required = len(AGENTS)
    if not result or result["received"] != required:
        raise ValueError("Results are available only after voting closes")
    removal = result.get("mode") == "removal"
    binary = result.get("mode") == "binary"
    selection = result.get("mode") == "selection"
    balanced = result.get("mode") == "balanced"
    multiple = binary and len(result["rows"]) > 1
    headings = "Retire | Keep | Out of votes" if removal else "Yes | Opposed | Out of votes"
    if binary or selection:
        headings = "Yes | No"
    if balanced or multiple:
        headings = "Yes | No | Outcome"
    label = "Motion" if result.get("unanimous") else "Feature"
    header = f"| ID | {label} | {headings} |"
    lines = [f"# Hive · Round {number}", "", header, "|" + "---|" * (header.count("|") - 1)]
    for row in result["rows"]:
        cells = [row["id"], row["title"], *(str(row["counts"][c]) for c in codes_for(removal, binary or selection or balanced))]
        if balanced or multiple:
            if row["yes"] == required:
                cells.append("Approved")
            elif row["no"] == required:
                cells.append("Retired")
            elif balanced and max(row["yes"], row["no"]) == required - 1:
                cells.append("Open for review")
            else:
                cells.append("Open")
        lines.append("| " + " | ".join(cells) + " |")
    if binary and not multiple:
        lines.extend(["", "Passed" if result["rows"][0]["yes"] == required else "Did not pass"])
    if result.get("unanimous"):
        lines.extend(["", f"Retirement requires {required}/{required} votes for the same candidate.",
                      "Retirement approved — " + result["winners"][0] if result["winners"]
                      else "No retirement approved."])
    elif selection:
        lines.extend(["", "Selected — " + (", ".join(result["winners"]) or "None yet")])
        if result["runoff"]:
            lines.append(f"Runoff for {result['runoffSeats']} remaining — " + ", ".join(result["runoff"]))
    return "\n".join(lines)
