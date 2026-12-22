"""Tests for core.repository (E2-01..E2-07 in edge-case.md)."""

import numpy as np
import pandas as pd
import pytest

from core.repository import DatasetError, RestaurantRepository, budget_tier_infos
from tests.conftest import make_repo, restaurant


def test_missing_file(tmp_path):  # E2-01
    with pytest.raises(DatasetError, match="build_dataset"):
        RestaurantRepository.from_parquet(tmp_path / "nope.parquet", 300, 700)


def test_corrupt_file(tmp_path):  # E2-02
    path = tmp_path / "bad.parquet"
    path.write_text("not parquet")
    with pytest.raises(DatasetError, match="Could not read"):
        RestaurantRepository.from_parquet(path, 300, 700)


def test_missing_columns(sample_rows):  # E2-02
    df = pd.DataFrame(sample_rows).drop(columns=["tags"])
    with pytest.raises(DatasetError, match="tags"):
        RestaurantRepository(df, 300, 700)


def test_empty_dataset(sample_rows):  # E2-03
    df = pd.DataFrame(sample_rows).iloc[0:0]
    with pytest.raises(DatasetError, match="no restaurants"):
        RestaurantRepository(df, 300, 700)


def test_round_trip_through_parquet(tmp_path, sample_rows):
    path = tmp_path / "r.parquet"
    pd.DataFrame(sample_rows).to_parquet(path, index=False)
    repo = RestaurantRepository.from_parquet(path, 300, 700)
    # numpy arrays from Parquet are turned into lists
    assert isinstance(repo.df["cuisines"].iloc[0], list)
    assert not isinstance(repo.df["cuisines"].iloc[0], np.ndarray)


def test_metadata(repo):  # E2-06
    meta = repo.get_metadata()
    assert meta.locations == ["Indiranagar", "Koramangala 5th Block"]
    assert meta.cuisines == sorted(meta.cuisines)
    assert "pizza" in meta.cuisines
    assert [t.tier for t in meta.budget_tiers] == ["low", "medium", "high"]
    assert meta.min_rating == 3.6 and meta.max_rating == 4.5
    assert meta.restaurant_count == 6


def test_metadata_is_cached(repo):  # E4-12
    assert repo.get_metadata() is repo.get_metadata()


def test_budget_labels():
    labels = [t.label for t in budget_tier_infos(300, 700)]
    assert labels == ["up to ₹300 for two", "₹301 – ₹700 for two", "above ₹700 for two"]
    assert budget_tier_infos(500, 1200)[2].label == "above ₹1,200 for two"


@pytest.mark.parametrize("query", ["Indiranagar", "indiranagar", "  INDIRANAGAR  ", "Indiranagar"])
def test_resolve_location(repo, query):  # E2-11
    assert repo.resolve_location(query) == "Indiranagar"


def test_resolve_unknown_location(repo):  # E2-10
    assert repo.resolve_location("Delhi") is None


def test_split_cuisines(repo):  # E2-14
    assert repo.split_cuisines(["Chinese", "martian"]) == (["chinese"], ["martian"])


def test_get_by_ids_keeps_order_skips_unknown_and_duplicates(repo):  # E2-04, E2-05
    out = repo.get_by_ids(["a3", "zzz", "a1", "a3"])
    assert out["id"].tolist() == ["a3", "a1"]
    assert repo.get_by_ids([]).empty


def test_small_location_still_listed():  # E2-07
    repo = make_repo([restaurant("x", "Only One", location="Jakkur")])
    assert repo.get_metadata().locations == ["Jakkur"]
