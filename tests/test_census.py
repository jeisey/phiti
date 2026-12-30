"""Census tracts to neighborhoods: nobody lost, medians not averaged, thin places left blank, bad files refused."""

import numpy as np
import pandas as pd
import pytest

from pipeline import census, config, download, geo, validate

BRACKETS = 16
LINES = {"b01001": 49, "b03002": 21, "b15003": 25, "c17002": 8, "b19001": 17, "b25002": 3, "b25003": 3}
CROSSWALK = pd.DataFrame({
    "tract": ["42101000100", "42101000200", "42101000200", "42101000300"], "neighborhood": ["A", "A", "B", "Park"],
    "residents_2020": [1000, 300, 700, 0], "homes_2020": [500, 200, 200, 0]})  # fmt: skip
AREA = pd.Series({"A": 0.5, "B": 0.25, "Park": 2.0, "Water": 1.0})


def frame(table: str, **rows) -> pd.DataFrame:
    df = pd.DataFrame(0.0, index=["42101000100", "42101000200", "42101000300"], columns=range(1, LINES[table] + 1))
    for tract, values in rows.items():
        for line, v in values.items():
            df.loc[f"4210100{tract[1:]}", line] = v
    return df


def tables(**over):
    """Tract 1: 4000 people, poor renters. Tract 2: 2000 people, rich owners, 30% of them in A."""
    return {
        "b01001": frame("b01001", t0100={1: 4000, 7: 500, 36: 500}, t0200={1: 2000, 8: 200}, t0300={1: 5}),
        "b03002": frame("b03002", t0100={1: 4000, 4: 3000, 12: 1000}, t0200={1: 2000, 3: 2000}),
        "b15003": frame("b15003", t0100={1: 3000, 22: 300}, t0200={1: 1500, 25: 1500}),
        "c17002": frame("c17002", t0100={1: 4000, 2: 1000, 3: 1000}, t0200={1: 2000}),
        "b19001": frame("b19001", t0100={1: 1000, 2: 1000}, t0200={1: 1000, 17: 1000}),
        "b25002": frame("b25002", t0100={1: 1250, 3: 250}, t0200={1: 1000}),
        "b25003": frame("b25003", t0100={1: 1000, 3: 1000}, t0200={1: 1000, 2: 1000}),
        **over,
    }


def test_tracts_are_shared_out_by_people_and_by_homes():
    s = census.neighborhood_stats(tables(), CROSSWALK, AREA, "2020-2024").set_index("neighborhood")
    assert s.residents.to_dict() == {"A": 4600, "B": 1400, "Park": 5, "Water": 0}  # residents 3:7, homes 1:1
    assert s.households.to_dict() == {"A": 1500, "B": 500, "Park": 0, "Water": 0}
    assert (s.density["A"], s.poverty_pct["A"], s.renter_pct["A"]) == (9200, 43.5, 66.7)
    assert (s.age_18_34_pct["A"], s.black_pct["A"], s.vacant_pct["A"], s.degree_pct["B"]) == (23.0, 65.2, 14.3, 100)


def test_the_median_is_of_all_households_not_of_tract_medians():
    s = census.neighborhood_stats(tables(), CROSSWALK, AREA, "2020-2024").set_index("neighborhood")
    # A holds 1000 households under $10,000 and 500 over $200,000: the middle one is poor, the average of medians is not.
    assert s.median_income["A"] == 7500 and s.median_income["B"] == 200_000


def test_places_with_few_people_get_no_shares():
    s = census.neighborhood_stats(tables(), CROSSWALK, AREA, "2020-2024").set_index("neighborhood")
    assert s.loc[["Park", "Water"], ["median_income", *census.PERCENT]].isna().all(axis=None) and s.loc[["A", "B"]].notna().all(axis=None)
    p = census.site_payload(s.reset_index(), ["A", "B", "Park", "Water"])
    assert p["income"] == [7500, 200_000, None, None] and p["residents"] == [4600, 1400, 5, 0]


def test_a_redrawn_tract_stops_the_run():
    t = tables(b25003=frame("b25003", t0100={1: 10}).rename({"42101000100": "42101000101"}))
    with pytest.raises(census.CensusError, match="redrawn"):
        census.neighborhood_stats(t, CROSSWALK, AREA, "2020-2024")


@pytest.mark.parametrize("counts, median", [([0] * 9 + [10] + [0] * 6, 55_000), ([1] + [0] * 14 + [1], 10_000), ([0] * 15 + [4], 200_000)])
def test_median_income(counts, median):
    assert census.median_income(np.array(counts, float)) == median
    assert np.isnan(census.median_income(np.zeros(BRACKETS)))


def dat(table: str, *rows) -> bytes:
    head = "GEO_ID|" + "|".join(f"{table.upper()}_E{i:03d}|{table.upper()}_M{i:03d}" for i in range(1, len(rows[0])))
    return "\n".join([head, *("|".join([r[0], *(f"{v}|9" for v in r[1:])]) for r in rows)]).encode()


def test_reading_a_published_file():
    raw = dat("b25003", ("0100000US", 9, 9, 9), ("0500000US42101", 30, 10, 20), ("1400000US42101000100", 30, 10, 20), ("1400000US42103000100", 1, 1, 0))
    tracts, city = census.read_table(raw, "b25003")
    assert tracts.index.tolist() == ["42101000100"] and tracts.loc["42101000100"].tolist() == [30, 10, 20] and city[3] == 20
    for bad in (b"<html>maintenance</html>", raw.replace(b"42101", b"42103")):
        with pytest.raises(census.CensusError, match="b25003"):
            census.read_table(bad, "b25003")


def test_the_newest_release_is_found_and_an_outage_is_not_mistaken_for_an_old_year():
    def out_until(year, code):
        def fetch(url):
            if f"/{year}/" in url:
                return b"file"
            raise download.DownloadError(f"{url}: HTTP {code}")
        return fetch

    now = pd.Timestamp("2027-02-03", tz="UTC")
    assert census.newest_year(out_until(2025, 404), now) == (2025, b"file")
    assert census.newest_year(out_until(2024, 401), now) == (2024, b"file")
    with pytest.raises(download.DownloadError):
        census.newest_year(out_until(2024, 503), now)
    with pytest.raises(census.CensusError, match="moved"):
        census.newest_year(out_until(2010, 404), now)


def test_a_run_that_does_not_add_up_writes_nothing(tmp_path):
    def fetch(url):
        table = url.rsplit("-", 1)[1][:-4]
        n = LINES.get(table, 1)
        return dat(table, (f"0500000US{census.COUNTY}", *[1_000_000] * n), ("1400000US42101000101", *[5] * n))

    with pytest.raises(census.CensusError, match="add up"):
        census.run(2024, tmp_path / "s.csv", fetch)
    assert not (tmp_path / "s.csv").exists()


# --- the committed files


def test_committed_crosswalk_holds_every_philadelphian_of_the_2020_census():
    c = census.read_crosswalk()
    assert (c.residents_2020.sum(), c.homes_2020.sum()) == (1_603_797, 726_797)
    assert not c.duplicated(["tract", "neighborhood"]).any() and set(c.neighborhood) <= set(geo.Neighborhoods().names)
    assert c.tract.str.fullmatch(r"42101\d{6}").all()


def test_committed_figures_pass_their_checks_and_say_what_philadelphians_know():
    s, names, now = census.read(), geo.Neighborhoods().names, pd.Timestamp("2026-12-26", tz="UTC")
    assert all(c.ok for c in validate.stats_checks(s, names, now)) and s.neighborhood.tolist() == names
    by = s.set_index("neighborhood")
    assert by.median_income["Society Hill"] > 2 * by.median_income["Fairhill"] and by.age_18_34_pct["University City"] > 60
    assert by.median_income[["Navy Yard", "Airport"]].isna().all()
    broken = s.assign(poverty_pct=s.poverty_pct.where(s.index != 0, 140), period="2010-2014").iloc[:-1]
    assert [c.ok for c in validate.stats_checks(broken, names, now)] == [False, False, False]
    assert config.HOOD_STATS_CSV.read_bytes() == census.to_csv_bytes(s)
