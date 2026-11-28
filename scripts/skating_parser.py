"""
Figure skating protocol parser
==============================

Reads ISU "Judges Details per Skater" PDFs and Event Protocol PDFs from a
folder tree like:

    ROOT/
      12-13 Season/
        Finlandia Trophy/
          Men SP.pdf
          Men FS.pdf
          ...
          Event Protocol.pdf      (optional)
      26-27 Season/
        ...

and produces three tables (saved as CSV):

    results.csv       one row per element / program component per skater,
                      with each judge's mark in columns J1..Jn
    judges_panel.csv  one row per official per event (from Event Protocol.pdf),
                      plus a "No Event Protocol" row per event where none exists
    parse_log.csv     one row per file (and per missing Event Protocol) with
                      status, counts and any warnings

The tables link on: season, competition, event.

Requirements:  pip install pymupdf pandas

Usage:
    python skating_parser.py "C:/path/to/ROOT" --out "C:/path/to/output"
or in a notebook:
    from skating_parser import run
    results, panels, log = run("C:/path/to/ROOT")
"""

import argparse
import re
from pathlib import Path

import pandas as pd
import pymupdf  # PyMuPDF

# --------------------------------------------------------------------------
# Event names
# --------------------------------------------------------------------------
EVENTS = ["Men SP", "Men FS", "Women SP", "Women FS",
          "Pairs SP", "Pairs FS", "Dance RD", "Dance FD"]

# Spelling variants in file names that get mapped onto the names above
ALIASES = {"ladies": "women", "ice dance": "dance", "short dance": "rd",
           "sd": "rd", "free skating": "fs", "short program": "sp",
           "rhythm dance": "rd", "free dance": "fd"}

PROTOCOL_STEM = "event protocol"


def normalise_event(stem):
    """'Men_SP' / 'ladies sp' / 'Dance SD' -> 'Men SP' / 'Women SP' / 'Dance RD'."""
    s = re.sub(r"[_\-]+", " ", stem).strip().lower()
    s = re.sub(r"\s+", " ", s)
    for old, new in ALIASES.items():
        s = re.sub(rf"\b{old}\b", new, s)
    for ev in EVENTS:
        if s == ev.lower():
            return ev
    return None


# --------------------------------------------------------------------------
# PDF -> text lines
# --------------------------------------------------------------------------
def pdf_lines(path, y_tol=2.5):
    """Return [(page_no, line_text), ...] for the whole PDF.

    Words are grouped into lines by vertical position, then sorted left to
    right. This keeps table rows together even when a PDF stores cells out
    of order (as the 2011-12 protocols do).
    """
    out = []
    with pymupdf.open(path) as doc:
        for pno, page in enumerate(doc, start=1):
            words = page.get_text("words")  # x0, y0, x1, y1, text, ...
            words = [w for w in words if w[4] not in ("Info", "ofnI")]
            words.sort(key=lambda w: ((w[1] + w[3]) / 2, w[0]))
            line, line_y = [], None
            for w in words:
                yc = (w[1] + w[3]) / 2
                if line and abs(yc - line_y) > y_tol:
                    out.append((pno, " ".join(t[4] for t in sorted(line, key=lambda t: t[0]))))
                    line = []
                if not line:
                    line_y = yc
                line.append(w)
            if line:
                out.append((pno, " ".join(t[4] for t in sorted(line, key=lambda t: t[0]))))
    return out


# --------------------------------------------------------------------------
# Results ("Judges Details per Skater") parser
# --------------------------------------------------------------------------
NUM = r"-?\d+\.\d{2}"
SKATER_RE = re.compile(
    rf"^(?P<rank>\d+)\s+(?P<name>.+?)\s+(?P<nation>[A-Z]{{3}}\d?)\s+(?P<start_no>\d+)\s+"
    rf"(?P<tss>{NUM})\s+(?P<tes>{NUM})\s+(?P<pcs>{NUM})\s+(?P<ded>{NUM})$")
FLOAT_RE = re.compile(r"^-?\d+\.\d+[xX]?$")
ELEMENT_START_RE = re.compile(r"^\d{1,2}\s+\S+\s")


def to_num(tok):
    """Judge mark -> float; '-' (no mark) or anything odd -> None."""
    try:
        return float(tok)
    except (TypeError, ValueError):
        return None


def parse_element(line):
    """'4 3Lz!+3Tq ! 11.11 x -0.93 -2 -1 ... 10.18' -> dict (or None)."""
    tok = line.split()
    no, element, rest = tok[0], tok[1], tok[2:]
    i = next((k for k, t in enumerate(rest) if FLOAT_RE.match(t)), None)
    if i is None:
        return None
    info = " ".join(rest[:i]) or None
    base = rest[i]
    bonus = base[-1] in "xX"
    base = base.rstrip("xX")
    rest = rest[i + 1:]
    if rest and rest[0] in ("x", "X"):
        bonus, rest = True, rest[1:]
    if len(rest) < 2 or not FLOAT_RE.match(rest[0]) or not FLOAT_RE.match(rest[-1]):
        return None
    return {"row_type": "Element", "item_no": int(no), "item": element, "info": info,
            "base_value": float(base), "bonus_x": bonus, "goe": float(rest[0]),
            "factor": None, "judges": [to_num(t) for t in rest[1:-1]],
            "panel_score": float(rest[-1])}


def parse_component(line):
    """'Skating Skills 1.67 9.00 9.00 ... 8.82' -> dict (or None)."""
    tok = line.split()
    i = next((k for k, t in enumerate(tok) if FLOAT_RE.match(t)), None)
    if not i or len(tok) - i < 3:
        return None
    return {"row_type": "Component", "item_no": None, "item": " ".join(tok[:i]),
            "info": None, "base_value": None, "bonus_x": None, "goe": None,
            "factor": float(tok[i]), "judges": [to_num(t) for t in tok[i + 1:-1]],
            "panel_score": float(tok[-1])}


def parse_results_pdf(path):
    """Parse one results PDF -> (list of row dicts, list of warning strings).

    Works as a simple state machine over all lines of all pages, so a
    skater's section that runs onto the next page is handled automatically
    (repeated page headers simply don't match any pattern).
    """
    skaters, cur, state = [], None, None
    for page, line in pdf_lines(path):
        m = SKATER_RE.match(line)
        if m:
            cur = {k: m[k] for k in ("rank", "name", "nation", "start_no")}
            cur.update(tss=float(m["tss"]), tes=float(m["tes"]), pcs=float(m["pcs"]),
                       deductions=-abs(float(m["ded"])), deduction_detail=None,
                       page=page, rows=[], bad=[])
            skaters.append(cur)
            state = "elements"
            continue
        if cur is None:
            continue
        if line.startswith("Program Components"):
            state = "components"
        elif line.startswith("Judges Total"):
            state = "done"
        elif line.startswith("Deductions"):
            detail = re.sub(rf"^Deductions:?|\s*{NUM}$", "", line).strip()
            cur["deduction_detail"] = detail or None
            state = "done"
        elif state == "elements" and ELEMENT_START_RE.match(line):
            row = parse_element(line)
            (cur["rows"].append(row) if row else cur["bad"].append(line))
        elif state == "components" and re.match(r"^[A-Za-z]", line):
            row = parse_component(line)
            (cur["rows"].append(row) if row else cur["bad"].append(line))

    rows, warnings = [], []
    for s in skaters:
        rows_s = s.pop("rows")
        bad = s.pop("bad")
        tag = f"{s['rank']}. {s['name']}"
        # --- sanity checks --------------------------------------------------
        if bad:
            warnings.append(f"{tag}: {len(bad)} unparsed line(s) e.g. '{bad[0][:60]}'")
        el = [r for r in rows_s if r["row_type"] == "Element"]
        pc = [r for r in rows_s if r["row_type"] == "Component"]
        if not el or not pc:
            warnings.append(f"{tag}: {len(el)} elements / {len(pc)} components found")
        if el and abs(sum(r["panel_score"] for r in el) - s["tes"]) > 0.05:
            warnings.append(f"{tag}: element scores do not sum to TES {s['tes']}")
        if pc and abs(sum(r["panel_score"] * r["factor"] for r in pc) - s["pcs"]) > 0.15:
            warnings.append(f"{tag}: components do not sum to PCS {s['pcs']}")
        if len({len(r["judges"]) for r in rows_s}) > 1:
            warnings.append(f"{tag}: judge count differs between rows")
        # --- flatten --------------------------------------------------------
        for r in rows_s:
            judges = r.pop("judges")
            row = {**s, **r}
            row["n_judges"] = len(judges)
            for j, v in enumerate(judges, start=1):
                row[f"J{j}"] = v
            rows.append(row)
    return rows, warnings, len(skaters)


# --------------------------------------------------------------------------
# Event Protocol -> panel of judges
# --------------------------------------------------------------------------
ROLE_RE = re.compile(
    r"^(Judge No\.?\s*\d+|Assistant Technical Specialist|Technical Specialist|"
    r"Technical Controller|Assistant Referee|Referee|Data Operator|Replay Operator|"
    r"Data/Replay Operator|Judges?)\b\s*(.*)$")
PERSON_RE = re.compile(r"^(?:(Mr\.|Ms\.|Mrs\.|Miss|Dr\.)\s+)?(.+?)\s+([A-Z]{3})$")
SECTION_HEADINGS = {"Officials", "Judges", "Data/Replay Operator"}


def discipline_and_segments(header):
    """'ICE DANCE' -> ('Dance', ['RD','FD']);  'MEN SHORT PROGRAM' -> ('Men', ['SP'])."""
    h = header.upper()
    if "DANCE" in h:
        disc, segs = "Dance", ["RD", "FD"]
        if "FREE DANCE" in h:
            segs = ["FD"]
        elif "RHYTHM" in h or "SHORT DANCE" in h or "ORIGINAL" in h:
            segs = ["RD"]
        return disc, segs
    if "PAIRS" in h:
        disc = "Pairs"
    elif "LADIES" in h or "WOMEN" in h:
        disc = "Women"
    elif re.search(r"\bMEN\b", h):
        disc = "Men"
    else:
        return None, []
    if "SHORT" in h:
        return disc, ["SP"]
    if "FREE" in h:
        return disc, ["FS"]
    return disc, ["SP", "FS"]


def parse_panel_page(lines):
    """Lines of one 'PANEL OF JUDGES' page -> (header, [official dicts])."""
    i = next(k for k, l in enumerate(lines) if "PANEL OF JUDGES" in l)
    header = next((l for l in lines[i + 1:] if l.strip()), "")
    people, role, judge_seq = [], None, 0
    for line in lines[i + 2:]:
        line = line.strip()
        if line.startswith("printed") or not line:
            continue
        if line in SECTION_HEADINGS:
            role = line if line == "Data/Replay Operator" else None
            continue
        m = ROLE_RE.match(line)
        if m:
            role, line = m[1], m[2]
            if not line:
                continue
        p = PERSON_RE.match(line)
        if not p or role is None:
            continue
        judge_no, order = None, None
        if role.startswith("Judge"):
            judge_seq += 1
            order = judge_seq
            num = re.search(r"\d+", role)
            # judge_no links to J1..Jn in results; blank when the protocol lists
            # judges without numbers (older "random order" panels)
            judge_no = int(num[0]) if num else None
        people.append({"role": "Judge" if role.startswith("Judge") else role,
                       "judge_no": judge_no, "judge_list_order": order,
                       "title": p[1], "official_name": p[2], "official_nation": p[3]})
    return header, people


def parse_protocol_pdf(path):
    """Event Protocol PDF -> (list of row dicts, warnings)."""
    by_page = {}
    for page, line in pdf_lines(path):
        by_page.setdefault(page, []).append(line)
    rows, warnings, seen = [], [], {}
    for page, lines in by_page.items():
        if not any("PANEL OF JUDGES" in l for l in lines):
            continue
        header, people = parse_panel_page(lines)
        disc, segs = discipline_and_segments(header)
        if not disc:
            warnings.append(f"page {page}: unknown discipline header '{header}'")
            continue
        if not people:
            warnings.append(f"page {page}: no officials found for {header}")
            continue
        # Same discipline listed twice without segment -> first = SP/RD, second = FS/FD
        if len(segs) == 2:
            n = seen.get(disc, 0)
            seen[disc] = n + 1
            if n == 1:
                segs = segs[1:]
                rows = [r for r in rows if r["event"] != f"{disc} {segs[0]}"]
            elif n > 1:
                warnings.append(f"page {page}: extra panel page for {disc} ignored")
                continue
        for seg in segs:
            for p in people:
                rows.append({"event": f"{disc} {seg}", "panel_header": header,
                             "panel_page": page, **p})
    return rows, warnings


def summarise(warns, keep=3):
    """Keep log messages readable: first few warnings + a count of the rest."""
    if len(warns) <= keep:
        return "; ".join(warns)
    return "; ".join(warns[:keep]) + f"; ... (+{len(warns) - keep} more warnings)"


# --------------------------------------------------------------------------
# Folder walk
# --------------------------------------------------------------------------
def run(root, out_dir=None, verbose=True):
    root = Path(root)
    results, panels, log = [], [], []

    for season_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        season = season_dir.name
        for comp_dir in sorted(p for p in season_dir.iterdir() if p.is_dir()):
            comp = comp_dir.name
            base = {"season": season, "competition": comp}
            pdfs = sorted(comp_dir.glob("*.pdf"))
            events_found, protocol = [], None

            for pdf in pdfs:
                if pdf.stem.lower().replace("_", " ") == PROTOCOL_STEM:
                    protocol = pdf
                    continue
                event = normalise_event(pdf.stem)
                entry = {**base, "event": event, "file_type": "Results", "file": pdf.name}
                if event is None:
                    log.append({**entry, "status": "Skipped",
                                "message": "file name not recognised as an event"})
                    continue
                events_found.append(event)
                try:
                    rows, warns, n_sk = parse_results_pdf(pdf)
                    for r in rows:
                        results.append({**base, "event": event, **r, "source_file": pdf.name})
                    status = "Failed" if not rows else ("Warning" if warns else "Success")
                    msg = "no skater sections found" if not rows else summarise(warns)
                    log.append({**entry, "status": status, "skaters": n_sk,
                                "rows": len(rows), "message": msg or None})
                except Exception as e:  # keep going on any bad file
                    log.append({**entry, "status": "Failed", "message": f"{type(e).__name__}: {e}"})
                if verbose:
                    print(f"{season} | {comp} | {pdf.name}: {log[-1]['status']}")

            # ---- panel of judges ----
            entry = {**base, "event": None, "file_type": "Event Protocol",
                     "file": protocol.name if protocol else None}
            if protocol is None:
                log.append({**entry, "status": "Missing", "message": "No Event Protocol"})
                for ev in events_found:
                    panels.append({**base, "event": ev, "panel_status": "No Event Protocol"})
                continue
            try:
                rows, warns = parse_protocol_pdf(protocol)
                got = sorted({r["event"] for r in rows})
                for r in rows:
                    panels.append({**base, **r, "panel_status": "OK", "source_file": protocol.name})
                missing = [ev for ev in events_found if ev not in got]
                for ev in missing:
                    panels.append({**base, "event": ev, "panel_status": "Not found in Event Protocol"})
                if missing:
                    warns.append("no panel found for: " + ", ".join(missing))
                status = "Failed" if not rows else ("Warning" if warns else "Success")
                log.append({**entry, "status": status, "rows": len(rows),
                            "message": summarise(warns) or None,
                            "panels_found": ", ".join(got)})
            except Exception as e:
                log.append({**entry, "status": "Failed", "message": f"{type(e).__name__}: {e}"})
                for ev in events_found:
                    panels.append({**base, "event": ev, "panel_status": "Event Protocol failed to parse"})
            if verbose:
                print(f"{season} | {comp} | {protocol.name}: {log[-1]['status']}")

    results_df = pd.DataFrame(results)
    if not results_df.empty:  # put judge columns J1..Jn in numeric order at the end
        jcols = sorted([c for c in results_df if re.fullmatch(r"J\d+", c)], key=lambda c: int(c[1:]))
        other = [c for c in results_df if c not in jcols and c != "source_file"]
        results_df = results_df[other + jcols + ["source_file"]]
    panels_df = pd.DataFrame(panels)
    log_df = pd.DataFrame(log)

    if out_dir:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        results_df.to_csv(out / "results.csv", index=False)
        panels_df.to_csv(out / "judges_panel.csv", index=False)
        log_df.to_csv(out / "parse_log.csv", index=False)
        if verbose:
            print(f"\nSaved to {out.resolve()}")
    if verbose and not log_df.empty:
        print("\n" + log_df.groupby(["file_type", "status"]).size().to_string())
    return results_df, panels_df, log_df


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Parse figure skating protocol PDFs.")
    ap.add_argument("root", help="folder containing the season folders")
    ap.add_argument("--out", default="output", help="folder for the CSV files")
    a = ap.parse_args()
    run(a.root, a.out)
