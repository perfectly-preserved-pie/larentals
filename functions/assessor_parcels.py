"""Resolve parcel identifiers from the locally published county assessor roll."""

import json
import re
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from loguru import logger

from functions.data_paths import LOOKUP_DIR
from functions.lahd import _normalize_property_address_for_lookup

ASSESSOR_ADDRESS_INDEX = LOOKUP_DIR / "assessor_addresses.zip"
UNIT_SUFFIX = re.compile(r"\s*(?:#\s*|\s+(?:APT|APARTMENT|UNIT|STE|SUITE)\.?\s+#?\s*)(.+)$", re.IGNORECASE)
POSTAL_ZIP = re.compile(r"\b([0-9]{5})(?:-?[0-9]{4}|\.0)?\s*$")
STREET_SUFFIXES = frozenset("ALY AVE BLVD CIR CT DR HWY LN LOOP PKWY PL PLZ RD ST TER TRL WAY".split())
STREET_DIRECTIONS = frozenset("N S E W NE NW SE SW".split())
UNIT_REQUIRED_SUBTYPES = frozenset({"condominium", "condo", "townhouse", "townhome"})


def normalize_assessor_unit(unit: str) -> str:
    """Canonicalize an explicit unit without merging distinct unit numbers.

    Assessor fields can include a leading '#' or zero padding, while listing
    feeds often omit those characters. Keep any letters and internal punctuation.

    Args:
        unit: Unit text from a listing or the assessor roll.

    Returns:
        Unit key shared by the index builder and listing lookup.
    """
    unit = unit.strip().upper().lstrip("#").strip()
    if unit.isdigit():
        return unit.lstrip("0") or "0"
    return unit


@lru_cache(maxsize=32)
def _read_assessor_zip(path: Path, modified_ns: int, postal_zip: str) -> dict[str, dict[str, str | None]]:
    """Read one postal ZIP from the local index and bound per-worker cache size.

    The file modification time lets a worker pick up a replacement archive.
    Missing ZIP members are expected for listings outside the county.

    Args:
        path: Local assessor index archive.
        modified_ns: Archive modification time in nanoseconds, used in the cache key.
        postal_zip: Five-digit ZIP that names the archive member.

    Returns:
        Street keys mapped to unit and parcel records, or an empty mapping
        if the ZIP member is missing or unreadable.
    """
    try:
        with ZipFile(path) as archive:
            return json.loads(archive.read(f"{postal_zip}.json"))
    except KeyError:
        return {}
    except (OSError, BadZipFile, ValueError) as exc:
        logger.warning(f"Could not load assessor parcel index for ZIP {postal_zip}: {exc}")
        return {}


def _match_assessor_unit(units: dict[str, str | None], unit: str) -> str | None:
    """Resolve an exact unit or a building recorded as a single parcel.

    A stored null marks a collision and must prevent falling through to the
    building-level address.

    Args:
        units: Parcel identifiers by unit, with an empty key for the building.
        unit: Normalized listing unit, or an empty string when omitted.

    Returns:
        The matched parcel identifier, or None when no unique match is available.
    """
    if unit and unit in units:
        return units[unit]
    ain = units.get("")
    return ain if ain and set(units.values()) == {ain} else None


def lookup_assessor_ain(
    address: object, *, subtype: object = None, index_path: Path = ASSESSOR_ADDRESS_INDEX,
) -> str | None:
    """Resolve a listing to one county parcel using street, ZIP, and unit.

    Keep exact street matches authoritative, even when their unit is unresolved.
    When a listing omits the street suffix, every candidate in the same ZIP
    must resolve to the same AIN. Condo and townhome fallbacks require an exact
    unit because the building address can refer to multiple parcels.

    Args:
        address: Listing address with a trailing postal ZIP and optional unit.
        subtype: Listing subtype that determines whether suffix fallback needs a unit.
        index_path: Local archive built from the county assessor roll.

    Returns:
        The matched county parcel identifier, or None when the index cannot establish one.
    """
    full_address = str(address or "")
    postal_zip = POSTAL_ZIP.search(full_address)
    if not postal_zip:
        return None

    street = full_address.split(",", 1)[0]
    unit_match = UNIT_SUFFIX.search(street)
    unit = normalize_assessor_unit(unit_match.group(1)) if unit_match else ""
    if unit_match:
        street = street[:unit_match.start()]
    street = _normalize_property_address_for_lookup(street)
    try:
        modified_ns = index_path.stat().st_mtime_ns
    except OSError:
        return None

    addresses = _read_assessor_zip(index_path, modified_ns, postal_zip.group(1))
    if street in addresses:
        return _match_assessor_unit(addresses[street], unit)

    tokens = street.split()
    if len(tokens) < 2 or tokens[-1] in STREET_SUFFIXES:
        return None
    if tokens[-1] in STREET_DIRECTIONS and tokens[-2] in STREET_SUFFIXES:
        return None

    require_unit = str(subtype or "").strip().casefold() in UNIT_REQUIRED_SUBTYPES
    matches = set()
    for suffix in STREET_SUFFIXES:
        units = addresses.get(f"{street} {suffix}")
        if units is None:
            continue
        ain = units.get(unit) if require_unit and unit else None
        if not require_unit:
            ain = _match_assessor_unit(units, unit)
        if not ain:
            return None
        matches.add(ain)
    return next(iter(matches)) if len(matches) == 1 else None
