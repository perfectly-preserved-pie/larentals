"""Check address matching where a single street can identify multiple parcels."""

import json
from zipfile import ZipFile

import pytest

from functions.assessor_parcels import lookup_assessor_ain


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("25 N Cedar Avenue #004, Pasadena 91101", "0123456789"),
        ("25 N Cedar Ave Apt 5, Pasadena 91101", "0123456790"),
        ("25 N Cedar Ave, Pasadena 91101", None),
        ("25 N Cedar Ave #9, Pasadena 91101", None),
        ("25 N Cedar Ave #4, Pasadena 91102", None),
        ("25 N Cedar Ave #4, Pasadena", None),
        ("30 N Cedar Ave #9, Pasadena 91101-1234", "0123456791"),
        ("35 N Cedar Ave, Pasadena 91101", None),
        ("40 N Cedar Ave #4, Pasadena 91101", None),
    ],
)
def test_assessor_matches_only_unambiguous_addresses(tmp_path, address, expected):
    """Exercise ZIP agreement, unit identity, single parcels, and collisions."""
    index_path = tmp_path / "assessor.zip"
    with ZipFile(index_path, "w") as archive:
        archive.writestr("91101.json", json.dumps({
            "25 N CEDAR AVE": {"4": "0123456789", "5": "0123456790"},
            "30 N CEDAR AVE": {"": "0123456791"},
            "35 N CEDAR AVE": {"": None},
            "40 N CEDAR AVE": {"": "0123456792", "4": None},
        }))
    assert lookup_assessor_ain(address, index_path=index_path) == expected


@pytest.mark.parametrize(
    ("street", "subtype", "expected"),
    [
        ("25 N Cedar #004", "Condominium", "0123456789"),
        ("25 N Cedar", "Townhouse", None),
        ("30 N Cedar", "Single Family Residence", "0123456791"),
        ("30 N Cedar #4", "Townhouse", None),
        ("30 N Cedar St", "Single Family Residence", None),
        ("30 S Cedar", "Single Family Residence", None),
        ("35 N Cedar", "Single Family Residence", None),
        ("40 N Cedar #4", "Condominium", None),
        ("45 N Cedar #4", "Condominium", None),
        ("50 N Cedar", "Single Family Residence", "0123456795"),
        ("55 N Cedar #4", "Condominium", None),
    ],
)
def test_missing_suffix_requires_parcel_agreement(tmp_path, street, subtype, expected):
    """Reject ambiguous suffixes and preserve exact street match precedence."""
    index_path = tmp_path / "assessor.zip"
    with ZipFile(index_path, "w") as archive:
        archive.writestr("91101.json", json.dumps({
            "25 N CEDAR AVE": {"4": "0123456789", "5": "0123456790"},
            "30 N CEDAR AVE": {"": "0123456791"},
            "35 N CEDAR AVE": {"": "0123456791"},
            "35 N CEDAR ST": {"": "0123456792"},
            "40 N CEDAR AVE": {"4": "0123456791"},
            "40 N CEDAR ST": {"5": "0123456792"},
            "45 N CEDAR": {"4": None},
            "45 N CEDAR AVE": {"4": "0123456791"},
            "50 N CEDAR AVE": {"": "0123456795"},
            "50 N CEDAR ST": {"": "0123456795"},
            "55 N CEDAR AVE": {"4": None},
            "55 N CEDAR ST": {"4": "0123456796"},
        }))
    assert lookup_assessor_ain(f"{street}, Pasadena 91101", subtype=subtype, index_path=index_path) == expected
