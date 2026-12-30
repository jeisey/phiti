"""Census figures per neighborhood -> data/ref/neighborhood_stats.csv.

Source: the American Community Survey's 5-year tables, as the plain files the Census Bureau publishes (its API wants
a key, the files do not). They come by census tract, and Philadelphia's neighborhoods ignore tract lines, so each
tract is shared out by where its people live: data/ref/tract_neighborhoods.csv counts the residents and homes of the
2020 Census block by block, each block placed in a neighborhood on the map. Counts are shared out and added up, and
shares and medians worked out only then, because medians cannot be averaged.

A new year comes out every December or January. `python -m pipeline census` takes the newest there is.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import shapely

from . import config, download, geo, store

COUNTY = "42101"  # Philadelphia, city and county alike
# Lower edge of each household income bracket of table B19001, in dollars. The last one has no upper edge.
INCOME_EDGES = np.array([0, 10, 15, 20, 25, 30, 35, 40, 45, 50, 60, 75, 100, 125, 150, 200]) * 1000
YOUNG = [*range(7, 13), *range(31, 37)]  # B01001: men, then women, from 18 to 34
# table -> what its rows are shared out by
TABLES = {"b01001": "residents_2020", "b03002": "residents_2020", "b15003": "residents_2020", "c17002": "residents_2020",
          "b19001": "homes_2020", "b25002": "homes_2020", "b25003": "homes_2020"}  # fmt: skip
PERCENT = ["poverty_pct", "renter_pct", "vacant_pct", "degree_pct", "age_18_34_pct", "white_pct", "black_pct", "hispanic_pct", "asian_pct"]
COLUMNS = ["neighborhood", "period", "residents", "households", "density", "median_income", *PERCENT]
CROSSWALK_COLUMNS = ["tract", "neighborhood", "residents_2020", "homes_2020"]


class CensusError(RuntimeError):
    """The Census files are not what they should be; nothing was written."""


@dataclass
class Report:
    period: str
    neighborhoods: int
    residents: int
    city_median_income: int
    published_median_income: int
    changed: bool


# ------------------------------------------------------------------------------------------- reading


def table_url(year: int, table: str) -> str:
    return f"https://www2.census.gov/programs-surveys/acs/summary_file/{year}/table-based-SF/data/5YRData/acsdt5y{year}-{table}.dat"


def read_table(raw: bytes, table: str) -> tuple[pd.DataFrame, pd.Series]:
    """(estimates by tract, the city's own row). Columns are the line numbers of the published table."""
    lines = raw.split(b"\n")
    keep = [ln for ln in lines[1:] if ln.startswith((f"1400000US{COUNTY}".encode(), f"0500000US{COUNTY}|".encode()))]
    if not lines[0].startswith(f"GEO_ID|{table.upper()}_E001|".encode()) or not keep:
        raise CensusError(f"table {table} does not look like an ACS summary file for Philadelphia")
    df = pd.read_csv(io.BytesIO(b"\n".join([lines[0], *keep])), sep="|", dtype=str).set_index("GEO_ID")
    df = df[[c for c in df if "_E" in c]].apply(pd.to_numeric, errors="coerce")
    df.columns = [int(c.rsplit("_E", 1)[1]) for c in df.columns]
    city = df.loc[f"0500000US{COUNTY}"]
    tracts = df.drop(index=city.name)
    tracts.index = tracts.index.str[9:]
    return tracts, city


def median_income(brackets: np.ndarray) -> float:
    """Median of households counted per bracket, assuming an even spread inside the middle one. 200000 means "or more"."""
    total, upto = brackets.sum(), np.cumsum(brackets)
    if total <= 0:
        return float("nan")
    i = int(np.searchsorted(upto, total / 2))
    if i == len(INCOME_EDGES) - 1:
        return float(INCOME_EDGES[-1])
    return float(INCOME_EDGES[i] + (INCOME_EDGES[i + 1] - INCOME_EDGES[i]) * (total / 2 - upto[i] + brackets[i]) / brackets[i])


# ----------------------------------------------------------------------------------- neighborhoods


def share_out(tracts: pd.DataFrame, crosswalk: pd.DataFrame, by: str) -> pd.DataFrame:
    """Tract counts -> neighborhood counts, in proportion to the residents or homes on each side of a border."""
    if unknown := set(tracts.index[tracts.sum(axis=1) > 0]) - set(crosswalk.tract):
        raise CensusError(f"{len(unknown)} tracts are missing from {config.TRACT_HOODS_CSV.name} (for example {min(unknown)}): were tracts redrawn?")
    whole = crosswalk.groupby("tract")[by].transform("sum")
    share = (crosswalk[by] / whole).where(whole > 0, 1 / crosswalk.groupby("tract")[by].transform("size"))
    parts = tracts.reindex(crosswalk.tract).fillna(0).mul(share.to_numpy(), axis=0)
    return parts.groupby(crosswalk.neighborhood.to_numpy()).sum()


def square_miles(hoods: geo.Neighborhoods) -> pd.Series:
    flat = shapely.transform(hoods.polygons, lambda c: geo.to_metres(c[:, 0], c[:, 1]))
    return pd.Series(shapely.area(flat) / 1609.344**2, index=hoods.names)


def neighborhood_stats(tables: dict[str, pd.DataFrame], crosswalk: pd.DataFrame, area: pd.Series, period: str) -> pd.DataFrame:
    t = {name: share_out(tables[name], crosswalk, by).reindex(area.index, fill_value=0.0) for name, by in TABLES.items()}
    people, race, homes, tenure, school, poverty = (t[k] for k in ("b01001", "b03002", "b25002", "b25003", "b15003", "c17002"))

    def pct(part: pd.Series, whole: pd.Series) -> pd.Series:
        return (100 * part / whole.where(whole > 0)).round(1)

    out = pd.DataFrame({
        "neighborhood": area.index, "period": period,
        "residents": people[1].round().astype(int), "households": tenure[1].round().astype(int),
        "density": (people[1] / area).round(-1).astype(int),
        "median_income": (t["b19001"][list(range(2, 18))].apply(lambda r: median_income(r.to_numpy()), axis=1) / 100).round() * 100,
        "poverty_pct": pct(poverty[2] + poverty[3], poverty[1]),
        "renter_pct": pct(tenure[3], tenure[1]),
        "vacant_pct": pct(homes[3], homes[1]),
        "degree_pct": pct(school[[22, 23, 24, 25]].sum(axis=1), school[1]),
        "age_18_34_pct": pct(people[YOUNG].sum(axis=1), people[1]),
        "white_pct": pct(race[3], race[1]), "black_pct": pct(race[4], race[1]),
        "hispanic_pct": pct(race[12], race[1]), "asian_pct": pct(race[6], race[1]),
    })
    # A handful of households in a park or a rail yard says nothing about a neighborhood.
    out.loc[~settled(out), ["median_income", *PERCENT]] = float("nan")
    return out[COLUMNS].reset_index(drop=True)


def settled(stats: pd.DataFrame) -> pd.Series:
    """Neighborhoods with enough people for a survey of a few percent of homes to describe them."""
    return (stats.residents >= config.STATS_MIN_RESIDENTS) & (stats.households >= config.STATS_MIN_HOUSEHOLDS)


# ------------------------------------------------------------------------------------------- files


def read_crosswalk(path: Path = config.TRACT_HOODS_CSV) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"tract": str, "neighborhood": str}, encoding="utf-8")
    if list(df.columns) != CROSSWALK_COLUMNS:
        raise ValueError(f"{path}: columns do not match the data contract")
    return df


def read(path: Path = config.HOOD_STATS_CSV) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8")
    if list(df.columns) != COLUMNS:
        raise ValueError(f"{path}: columns do not match the data contract")
    return df


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    out = df.copy()
    out["median_income"] = out.median_income.map(lambda v: "" if pd.isna(v) else f"{v:.0f}")
    for c in PERCENT:
        out[c] = out[c].map(lambda v: "" if pd.isna(v) else f"{v:.1f}")
    return out.to_csv(index=False, lineterminator="\n").encode()


def newest_year(fetch, today: pd.Timestamp) -> tuple[int, bytes]:
    """The newest release and its smallest table. The 5-year figures through 2024 are the "2024" release, out in January 2026."""
    for year in range(today.year - 1, today.year - 4, -1):
        try:
            return year, fetch(table_url(year, "b19013"))
        except download.DownloadError as e:
            if not any(code in str(e) for code in ("HTTP 401", "HTTP 403", "HTTP 404")):  # those mean: not out yet
                raise
    raise CensusError("no release of the last three years could be found; has the Census Bureau moved its files?")


def run(year: int | None = None, path: Path = config.HOOD_STATS_CSV, fetch=download.get, today: pd.Timestamp | None = None) -> Report:
    year, raw = (year, fetch(table_url(year, "b19013"))) if year else newest_year(fetch, today or pd.Timestamp.now(tz="UTC"))
    published = float(read_table(raw, "b19013")[1][1])
    tables, cities = {}, {}
    for name in TABLES:
        tables[name], cities[name] = read_table(fetch(table_url(year, name)), name)
    period = f"{year - 4}-{year}"
    out = neighborhood_stats(tables, read_crosswalk(), square_miles(geo.Neighborhoods()), period)
    # Two proofs before anything is written: nobody got lost between tracts and neighborhoods, and the median
    # worked out from brackets comes out where the Census Bureau's own does.
    people, city = int(out.residents.sum()), float(cities["b01001"][1])
    if abs(people - city) > 0.002 * city:
        raise CensusError(f"the neighborhoods add up to {people:,} residents, the city has {city:,.0f}")
    ours = median_income(cities["b19001"][list(range(2, 18))].to_numpy())
    if abs(ours - published) > 0.03 * published:
        raise CensusError(f"the city's median income comes out at ${ours:,.0f}, published is ${published:,.0f}")
    return Report(period, len(out), people, round(ours), round(published), store.atomic_write(path, to_csv_bytes(out)))


def prepare_crosswalk(source: Path, dest: Path = config.TRACT_HOODS_CSV) -> None:
    """One-off, until the 2030 Census: its block counts (pa2020.pl.zip, "PL 94-171") -> residents and homes per tract and neighborhood."""
    blocks = []
    with zipfile.ZipFile(source) as z, z.open("pageo2020.pl") as f:
        for line in f:
            p = line.decode("latin-1").rstrip("\r\n").split("|")
            if p[2] == "750" and p[9].startswith(COUNTY):  # summary level 750: one block
                blocks.append((p[9][:11], int(p[90]), int(p[91]), float(p[92]), float(p[93])))
    b = pd.DataFrame(blocks, columns=["tract", "residents_2020", "homes_2020", "lat", "lon"])
    b["neighborhood"] = geo.Neighborhoods().assign(b.lat, b.lon)
    b = b[(b.residents_2020 > 0) | (b.homes_2020 > 0)]
    if (b.neighborhood == "").any():
        raise CensusError("some inhabited blocks fall in no neighborhood")
    out = b.groupby(["tract", "neighborhood"], as_index=False)[["residents_2020", "homes_2020"]].sum()
    store.atomic_write(dest, out[CROSSWALK_COLUMNS].to_csv(index=False, lineterminator="\n").encode())


def site_payload(stats: pd.DataFrame, hoods: list[str]) -> dict:
    """One list per figure, in the order of manifest.hoods. null where too few people live to say."""
    s = stats.set_index("neighborhood").reindex(hoods)

    def whole(c: str) -> list:
        return [None if pd.isna(v) else round(v) for v in s[c]]

    return {"v": 1, "period": s.period.iloc[0], "residents": whole("residents"), "density": whole("density"), "income": whole("median_income"),
            "poverty": whole("poverty_pct"), "renters": whole("renter_pct"), "vacant": whole("vacant_pct"), "degree": whole("degree_pct"), "young": whole("age_18_34_pct")}  # fmt: skip
