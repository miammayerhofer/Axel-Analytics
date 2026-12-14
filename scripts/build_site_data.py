"""
Build the website's data files from your processed CSVs.

    python3 scripts/build_site_data.py

Reads   data/processed/results.csv          (required, from skating_parser)
        data/processed/event_dates.csv      (optional: season,competition,date)
Writes  js/data.js       skaters, competitions, per-event results
        js/elements.js   element-level aggregates for the Elements tab
        js/datalog.js    download log + parser issues for the Data Info tab (via build_data_log.py)

Run it after pull_protocols + skating_parser, then refresh the browser.
Requires pandas  (pip install pandas)
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
PROCESSED = ROOT / "data" / "processed"
RESULTS_CSV = PROCESSED / "results.csv"
DATES_CSV = PROCESSED / "event_dates.csv"

# ---------------------------------------------------------------------------
# Settings you may want to tweak
# ---------------------------------------------------------------------------

# Rough calendar order within a season, used when no real date is known.
# (The Grand Prix order changes year to year; add data/processed/event_dates.csv
#  with columns season,competition,date for exact ordering.)
EVENT_ORDER = {
    "Finlandia Trophy": 1, "Skate America": 2, "Skate Canada": 3,
    "Cup of China": 4, "Gran Premio d'Italia": 5, "Rostelecom Cup": 5,
    "MK John Wilson Trophy": 5, "NHK Trophy": 6, "Grand Prix de France": 7,
    "Grand Prix Final": 8, "European Championships": 9,
    "Four Continents": 10, "Olympic Games": 10.5, "World Championships": 11,
}
# Team-event segments (files ending in "Team", e.g. the Olympic team event) are kept
# apart from the individual event while building, under "<competition><TEAM_TAG>".
# Their scores count like any other result; on the site they belong to the same
# competition and show as a separate "Team Event" section on the All Results tab.
TEAM_TAG = " | Team Event"
DISCIPLINE = {"Men": "Men", "Women": "Women", "Pairs": "Pairs", "Dance": "Dance"}
SHORT_SEGMENTS = {"SP", "RD"}          # short program / rhythm (short) dance
FREE_SEGMENTS = {"FS", "FD"}           # free skate / free dance
GOE_PLUS5_FROM = "18-19 Season"        # first season of the -5..+5 GOE scale
TOP_PERFORMER_MIN_ATTEMPTS = 1     # rank everyone who tried the element at least once


def season_label(s: str) -> str:
    """'10-11 Season' -> '2010–11'"""
    m = re.match(r"(\d{2})-(\d{2})", s)
    return f"20{m.group(1)}–{m.group(2)}" if m else s


def slug(*parts: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", " ".join(parts).lower()).strip("-")


# ---------------------------------------------------------------------------
# Element classification
# ---------------------------------------------------------------------------
JUMP_RE = re.compile(r"^([1-4]?)(Eu|Lz|Lo|A|F|S|T)(.*)$")
JUMP_BV_RANK = {"A": 6, "Lz": 5, "F": 4, "Lo": 3, "S": 2, "T": 1, "Eu": 0}
COMBO_TAGS = {"SEQ", "COMBO", "REP"}


def parse_jump(token: str):
    """'3F<' -> ('3F', '<'); returns None if not a jump."""
    m = JUMP_RE.match(token)
    if not m:
        return None
    rest = m.group(3)
    if rest and not re.fullmatch(r"[<>!q e*]*", rest.replace("<<", "")):
        return None
    rot = m.group(1)
    if not rot:
        if m.group(2) != "Eu":
            return None          # e.g. bare "A*" = no jump credited
        rot = "1"                # older protocols wrote the Euler as "Eu"
    return f"{rot}{m.group(2)}", rest


def classify(item: str, disc: str):
    """Return (category, family, level, jump_list) for one element code."""
    item = str(item).strip()
    tokens = [t for t in item.split("+") if t]
    core = [t for t in tokens if t not in COMBO_TAGS]

    if disc != "Dance":
        jumps = [parse_jump(t) for t in core]
        if core and all(jumps):
            fam = "+".join(j[0] for j in jumps)
            return "Jump", fam, None, [j[0] for j in jumps]

    first = core[0] if core else item
    if first.startswith("Ch"):
        cat = "Choreo"
    elif disc == "Dance" and (re.match(r"^\d", first) or re.match(r"^[A-Z]+\d(Se|Sq)", first)):
        cat = "Pattern"          # pattern dance / key points (incl. 2010-11 "GW1Se", "R1Sq")
    elif "Th" in first:
        cat = "Throw"
    elif disc == "Pairs" and re.match(r"^\d(Lz|F|Lo|A|S|T)?Tw", first):
        cat = "Twist"
    elif "Li" in first:
        cat = "Lift"
    elif "Ds" in first:
        cat = "Death spiral"
    elif "Sp" in first:
        cat = "Spin"
    elif "Tw" in first:
        cat = "Twizzles"
    elif "St" in first or "OFT" in first:
        cat = "Steps"
    else:
        cat = "Other"

    def base(tok: str) -> str:
        tok = re.sub(r"(?<=Sp)\dp", "", tok)                   # 2014-16 "CCoSp3p4": 3 positions
        tok = re.sub(r"(\d+|B)p?V?$", "", tok)                 # level (+ old 'p' / 'V' marks)
        if disc == "Dance":
            tok = re.sub(r"(W|M|L)$", "", tok)                 # woman/man/lady part
        return tok

    if cat == "Pattern":
        fam = re.sub(r"(\d+|B)$", "", first)
    else:
        parts = []
        for t in core:
            if t.startswith("kp"):
                continue
            b = base(t)
            if b and b not in parts:
                parts.append(b)
        fam = "+".join(parts) or item

    lvl = None
    m = re.search(r"(\d|B)p?V?$", first)
    if m and cat in {"Spin", "Steps", "Lift", "Twizzles", "Death spiral", "Twist", "Pattern"}:
        lvl = 0 if m.group(1) == "B" else int(m.group(1))
    return cat, fam, lvl, []


def flags(info, item: str) -> dict:
    text = f"{'' if pd.isna(info) else info} {item}"
    return {
        "fall": "F" in str(info) if not pd.isna(info) else False,
        "dg": "<<" in text,
        "ur": bool(re.search(r"(?<!<)<(?!<)", text)),
        "q": bool(re.search(r"q", str(info))) if not pd.isna(info) else bool(re.search(r"\dq", item)),
        "edge": bool(re.search(r"[e!]", str(info))) if not pd.isna(info) else False,
    }


# ---------------------------------------------------------------------------
def main():
    if not RESULTS_CSV.exists():
        sys.exit(f"Can't find {RESULTS_CSV}. Put your parser output there first.")
    print(f"Reading {RESULTS_CSV.relative_to(ROOT)} …")
    df = pd.read_csv(RESULTS_CSV, low_memory=False)
    df["discipline"] = df["event"].str.split().str[0].map(DISCIPLINE)
    df["segment"] = df["event"].str.split().str[1].str.upper()
    df = df[df["discipline"].notna()]
    if "team_event" in df:
        team = df["team_event"].astype(str).str.strip().str.lower().isin(["true", "1", "yes"])
        df.loc[team, "competition"] = df.loc[team, "competition"] + TEAM_TAG
    parent = lambda comp: comp[:-len(TEAM_TAG)] if comp.endswith(TEAM_TAG) else comp

    # ---- 1. Drop segments that are exact copies of another season's segment
    seg_keys = ["season", "competition", "event"]
    fp = (df.groupby(seg_keys)
            .apply(lambda g: hash(tuple(sorted(zip(g["name"], g["tss"].round(2), g["item"].astype(str))))),
                   include_groups=False)
            .rename("fp").reset_index())
    # A short dance contains pattern elements (codes starting with a digit, e.g. 1RH2);
    # a free dance doesn't. Used to tell which label is right when RD and FD are copies.
    has_pattern = (df[(df["discipline"] == "Dance") & (df["row_type"] == "Element")]
                   .groupby(seg_keys)["item"].apply(lambda s: s.astype(str).str.match(r"^\d").any()))

    def keep_score(r):
        if r.event.startswith("Dance"):
            looks_short = has_pattern.get((r.season, r.competition, r.event), False)
            label_short = r.event.endswith("RD")
            if looks_short != label_short:
                return 1   # label doesn't match content → drop this one first
        return 0

    fp["bad_label"] = [keep_score(r) for r in fp.itertuples()]
    # earliest season wins (a later copy is a re-download); within a competition, the correctly-labelled copy wins
    fp = fp.sort_values(["season", "bad_label", "event"], kind="stable")
    dup = fp[fp.duplicated("fp", keep="first")]
    warnings = []
    for _, r in dup.iterrows():
        orig = fp[(fp.fp == r.fp)].iloc[0]
        warnings.append(f"Skipped {r.season} {r.competition} {r.event}: identical to "
                        f"{orig.season} {orig.competition} {orig.event}")
    if len(dup):
        drop = df.set_index(seg_keys).index.isin(dup.set_index(seg_keys).index)
        df = df[~drop]

    # ---- 1b. Drop segments whose content doesn't match the discipline
    #          (e.g. a pairs protocol saved as "Women FS")
    team_share = df.groupby(seg_keys)["name"].apply(lambda s: s.str.contains(" / ").mean())
    bad = []
    for (season, comp, event), share in team_share.items():
        is_team_event = event.split()[0] in ("Pairs", "Dance")
        if (is_team_event and share < 0.5) or (not is_team_event and share > 0.5):
            bad.append((season, comp, event))
            warnings.append(f"Skipped {season} {comp} {event}: skaters don't match the discipline "
                            f"({'teams' if share > 0.5 else 'individuals'} found) — check the source file")
    if bad:
        df = df[~df.set_index(seg_keys).index.isin(bad)]

    # ---- 1c. Drop free segments that don't follow their short segment
    #          (e.g. a qualifying round saved as the final): most of the
    #          short-program top 10 should skate the free.
    bad = []
    for (season, comp, disc), g in df.groupby(["season", "competition", "discipline"]):
        if comp.endswith(TEAM_TAG):
            continue  # team event: different skaters may do the short and the free
        segs = {e.split()[1].upper(): sg for e, sg in g.groupby("event")}
        short = next((segs[s] for s in SHORT_SEGMENTS if s in segs), None)
        free_key = next((s for s in FREE_SEGMENTS if s in segs), None)
        if short is None or free_key is None:
            continue
        top10 = set(short.loc[short["rank"] <= 10, "name"])
        free_names = set(segs[free_key]["name"])
        overlap = len(top10 & free_names) / max(1, len(top10))
        event = f"{disc} {free_key}"
        if overlap < 0.5:
            bad.append((season, comp, event))
            warnings.append(f"Skipped {season} {comp} {event}: only {overlap:.0%} of the short-program top 10 "
                            f"appear in it (qualifying round saved as the final?) — check the source file")
        elif len(free_names) > short["name"].nunique():
            bad.append((season, comp, event))
            warnings.append(f"Skipped {season} {comp} {event}: more skaters ({len(free_names)}) than the short "
                            f"segment ({short['name'].nunique()}), so it's probably from a different event — check the source file")
    if bad:
        df = df[~df.set_index(seg_keys).index.isin(bad)]
    for w in warnings:
        print("  ⚠", w)

    # ---- 2. Competitions
    dates = {}
    if DATES_CSV.exists():
        d = pd.read_csv(DATES_CSV)
        dates = {(r.season, r.competition): str(r.date) for r in d.itertuples()}
    seasons = sorted(df["season"].unique())
    s_idx = {s: i for i, s in enumerate(seasons)}
    comps = []
    for season, comp in sorted({(s, parent(c)) for s, c in zip(df["season"], df["competition"])}):
        order = EVENT_ORDER.get(comp, 6)
        dt = dates.get((season, comp))
        comps.append({
            "id": slug(season[:5], comp), "name": comp,
            "season": season_label(season), "seasonIdx": s_idx[season],
            "order": order, "date": dt,
            "t": round(s_idx[season] + order / 12, 4),
        })
    if dates:  # real dates win for ordering within a season
        for c in comps:
            if c["date"]:
                c["t"] = round(c["seasonIdx"] + (pd.Timestamp(c["date"]).dayofyear % 366) / 1000, 4)
    comps.sort(key=lambda c: c["t"])
    comp_id = {(c["season"], c["name"]): c["id"] for c in comps}

    # ---- 3. Segment scores per skater → event results
    seg = (df.groupby(["season", "competition", "discipline", "segment", "name", "nation"], as_index=False)
             .agg(rank=("rank", "first"), tss=("tss", "first"), tes=("tes", "first"),
                  pcs=("pcs", "first"), ded=("deductions", "first")))
    seg["kind"] = seg["segment"].map(lambda s: "sp" if s in SHORT_SEGMENTS else "fs")

    skaters = {}
    results = []
    for (season, comp, disc), g in seg.groupby(["season", "competition", "discipline"]):
        entries = {}
        is_team = comp.endswith(TEAM_TAG)
        for r in g.itertuples():
            sid = slug(disc, r.name, r.nation)
            skaters.setdefault(sid, {"id": sid, "name": r.name, "country": r.nation, "discipline": disc})
            e = entries.setdefault(sid, {"competitionId": comp_id[(season_label(season), parent(comp))], "skaterId": sid})
            if is_team:
                e["team"] = True
            k = r.kind
            e[k] = round(r.tss, 2)
            e[f"{k}Rank"] = int(r.rank)
            e[f"{k}Tes"] = round(r.tes, 2)
            e[f"{k}Pcs"] = round(r.pcs, 2)
        rows = list(entries.values())
        if is_team:
            # Team event: placings are per segment (spRank / fsRank); no overall place or total
            for e in rows:
                e["rank"] = None
                e["total"] = None
            results.extend(rows)
            continue
        for e in rows:
            e["total"] = round(e.get("sp", 0) + e.get("fs", 0), 2)
        rows.sort(key=lambda e: (-(("sp" in e) + ("fs" in e)), -e["total"]))
        for i, e in enumerate(rows, 1):
            e["rank"] = i
        results.extend(rows)

    # ---- 4. Elements
    el = df[df["row_type"] == "Element"].copy()
    cls = {}
    for disc, item in el[["discipline", "item"]].drop_duplicates().itertuples(index=False):
        cls[(disc, item)] = classify(item, disc)
    el["cat"] = [cls[(d, i)][0] for d, i in zip(el["discipline"], el["item"])]
    el["fam"] = [cls[(d, i)][1] for d, i in zip(el["discipline"], el["item"])]
    el["lvl"] = [cls[(d, i)][2] for d, i in zip(el["discipline"], el["item"])]
    fl = [flags(inf, str(it)) for inf, it in zip(el["info"], el["item"])]
    for k in ("fall", "dg", "ur", "q", "edge"):
        el[k] = [f[k] for f in fl]
    el["kind"] = el["segment"].map(lambda s: "sp" if s in SHORT_SEGMENTS else "fs")
    el["pos"] = el["goe"] > 0
    el["neg"] = el["goe"] < 0
    el["goePct"] = (el["goe"] / el["base_value"]).where(el["base_value"] > 0)
    el["lvl4"] = el["lvl"] == 4
    el["hasLvl"] = el["lvl"].notna()

    agg = (el.groupby(["discipline", "season", "kind", "cat", "fam"])
             .agg(n=("item", "size"), bv=("base_value", "sum"), goe=("goe", "sum"),
                  score=("panel_score", "sum"), goePctSum=("goePct", "sum"), goePctN=("goePct", "count"),
                  pos=("pos", "sum"), neg=("neg", "sum"), fall=("fall", "sum"), ur=("ur", "sum"),
                  dg=("dg", "sum"), q=("q", "sum"), edge=("edge", "sum"),
                  lvl4=("lvl4", "sum"), lvlN=("hasLvl", "sum"))
             .reset_index())
    summary_cols = ["d", "s", "k", "cat", "fam", "n", "bv", "goe", "score", "goePctSum", "goePctN",
                    "pos", "neg", "fall", "ur", "dg", "q", "edge", "lvl4", "lvlN"]
    summary = [[r.discipline, s_idx[r.season], r.kind, r.cat, r.fam, int(r.n), round(r.bv, 2), round(r.goe, 2),
                round(r.score, 2), round(r.goePctSum, 4), int(r.goePctN), int(r.pos), int(r.neg), int(r.fall),
                int(r.ur), int(r.dg), int(r.q), int(r.edge), int(r.lvl4), int(r.lvlN)]
               for r in agg.itertuples()]

    programs = (el.groupby(["discipline", "season", "kind"])
                  .apply(lambda g: g[["competition", "name"]].drop_duplicates().shape[0], include_groups=False)
                  .reset_index(name="n"))
    program_rows = [[r.discipline, s_idx[r.season], r.kind, int(r.n)] for r in programs.itertuples()]

    # Individual jump attempts (combo components counted separately)
    jrows = {}
    for d, s, k, item, cat in el[["discipline", "season", "kind", "item", "cat"]].itertuples(index=False):
        if cat != "Jump":
            continue
        for j in cls[(d, item)][3]:
            key = (d, s_idx[s], k, j)
            jrows[key] = jrows.get(key, 0) + 1
    jump_rows = [[*k, v] for k, v in jrows.items()]

    # Level counts per element type (spins, steps, twists, lifts ...) for the Elements tab's level charts.
    # Level 0 = base level ("B").
    pl = el[el["hasLvl"]]
    levels = (pl.groupby(["discipline", "season", "kind", "cat", "lvl"]).size().reset_index(name="n"))
    level_rows = [[r.discipline, s_idx[r.season], r.kind, r.cat, int(r.lvl), int(r.n)] for r in levels.itertuples()]

    # Top performers per element family, current GOE scale only
    recent = el[(el["season"] >= GOE_PLUS5_FROM) & el["goePct"].notna()].copy()
    recent["sid"] = [slug(d, n, c) for d, n, c in zip(recent["discipline"], recent["name"], recent["nation"])]
    perf = (recent.groupby(["discipline", "fam", "sid"])
                  .agg(n=("goe", "size"), goePct=("goePct", "mean"), goe=("goe", "mean"),
                       score=("panel_score", "mean"))
                  .reset_index())
    top = {}
    for (d, fam), g in perf[perf["n"] >= TOP_PERFORMER_MIN_ATTEMPTS].groupby(["discipline", "fam"]):
        best = g.sort_values(["goePct", "n"], ascending=False).head(10)
        top[f"{d}|{fam}"] = [[r.sid, int(r.n), round(r.goePct, 4), round(r.goe, 2), round(r.score, 2)]
                            for r in best.itertuples()]

    # ---- 5. Write files
    meta = {
        "generated": date.today().isoformat(),
        "seasons": [season_label(s) for s in seasons],
        "goePlus5FromIdx": s_idx.get(GOE_PLUS5_FROM),
        "warnings": warnings,
        "orderIsApproximate": not dates,
    }
    data = {"meta": meta, "skaters": sorted(skaters.values(), key=lambda s: s["name"]),
            "competitions": comps, "results": results}
    elements = {"summaryCols": summary_cols, "summary": summary, "programs": program_rows,
                "jumps": jump_rows, "levels": level_rows, "topPerformers": top,
                "topPerformersSince": season_label(GOE_PLUS5_FROM), "topPerformersMin": TOP_PERFORMER_MIN_ATTEMPTS}

    header = "// AUTO-GENERATED by scripts/build_site_data.py — edit the script, not this file.\n"
    (ROOT / "js" / "data.js").write_text(
        header + "window.AXEL_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n", encoding="utf-8")
    (ROOT / "js" / "elements.js").write_text(
        header + "window.AXEL_ELEMENTS = " + json.dumps(elements, separators=(",", ":")) + ";\n", encoding="utf-8")

    print(f"✓ {len(skaters):,} skaters/teams · {len(comps)} competitions · {len(results):,} event results")
    print(f"✓ {len(el):,} elements → {len(summary):,} summary rows")
    print("Wrote js/data.js and js/elements.js — refresh your browser.")

    # Data Info tab: download log (data_download_log.xlsx) + parser issues
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import build_data_log
        build_data_log.main()
    except Exception as e:  # never fail the main build over the log
        print(f"  ⚠ Couldn't build js/datalog.js: {e}")


if __name__ == "__main__":
    main()
