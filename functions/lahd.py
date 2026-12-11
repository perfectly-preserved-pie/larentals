from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeAlias, TypedDict
import concurrent.futures
import gzip
import math
import os
import re
import time

from loguru import logger
import meteorjson
import requests
from functions.lahd_snapshot import read_records_snapshot
from shapely.geometry import Point, shape
from shapely.geometry.base import BaseGeometry
from functions.data_paths import (
    LA_CITY_BOUNDARY_PATH,
    LAHD_PROPERTY_GEOCODE_CACHE_PATH,
    LAHD_PROPERTY_HEATMAP_PATH,
    LAHD_PROPERTY_LOOKUP_PATH,
)


LAHD_INVESTIGATION_DATASET_URL = "https://data.lacity.org/resource/eagk-wq48.json"
LAHD_VIOLATION_DATASET_URL = "https://data.lacity.org/resource/cr8f-uc4j.json"
LAHD_INVESTIGATION_SOURCE_URL = "https://data.lacity.org/d/eagk-wq48"
LAHD_VIOLATION_SOURCE_URL = "https://data.lacity.org/d/cr8f-uc4j"
LAHD_PARCEL_QUERY_URL = "https://maps.lacity.org/lahub/rest/services/Landbase_Information/MapServer/7/query"
LAHD_LOCAL_ARTIFACT_PATH = LAHD_PROPERTY_HEATMAP_PATH
LAHD_LOCAL_LOOKUP_ARTIFACT_PATH = LAHD_PROPERTY_LOOKUP_PATH
LAHD_GEOCODE_CACHE_PATH = LAHD_PROPERTY_GEOCODE_CACHE_PATH
LAHD_REQUEST_TIMEOUT_SECONDS = 180
LAHD_RECORD_REQUEST_TIMEOUT_SECONDS = 15
LAHD_ARTIFACT_VERSION = 1
LAHD_DEFAULT_AGGREGATE_LIMIT = 25000
LAHD_DEFAULT_LOOKUP_LIMIT = 50000
LAHD_RECORD_DETAIL_LIMIT = 5000
LAHD_MAX_HEAT_POINTS = 10000
LAHD_MAX_MARKER_POINTS = 3000
LAHD_HEAT_INTENSITY_FLOOR = 0.12
LAHD_MARKER_ZOOM_MIN = 15
LAHD_HEAT_ZOOM_MAX = 16
LAHD_PARCEL_BATCH_SIZE = 500
LAHD_COORDINATE_BOUNDS = {
    "min_lat": 33.70,
    "max_lat": 34.35,
    "min_lon": -118.70,
    "max_lon": -118.10,
}
LAHD_AVAILABILITY_CHECK_TIMEOUT_SECONDS = 8

JsonDict: TypeAlias = dict[str, Any]
GeoJsonDict: TypeAlias = dict[str, Any]
HeatPointTuple: TypeAlias = list[float]
MarkerPointTuple: TypeAlias = list[float | int | str | None]

_STREET_DIRECTIONS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
_LA_CITY_LISTING_CITY_LABELS = {
    "ARLETA",
    "CANOGA PARK",
    "CHATSWORTH",
    "ENCINO",
    "GRANADA HILLS",
    "HARBOR CITY",
    "HOLLYWOOD",
    "LOS ANGELES",
    "NORTH HOLLYWOOD",
    "NORTHRIDGE",
    "PACIFIC PALISADES",
    "PACOIMA",
    "PANORAMA CITY",
    "PLAYA DEL REY",
    "RESEDA",
    "SAN PEDRO",
    "SHERMAN OAKS",
    "STUDIO CITY",
    "SUN VALLEY",
    "SUNLAND",
    "SYLMAR",
    "TARZANA",
    "TUJUNGA",
    "VALLEY GLEN",
    "VALLEY VILLAGE",
    "VAN NUYS",
    "VENICE",
    "WEST HILLS",
    "WESTCHESTER",
    "WESTWOOD",
    "WILMINGTON",
    "WINNETKA",
    "WOODLAND HILLS",
}
_STREET_SUFFIX_NORMALIZATION = {
    "ALY": "ALY",
    "AVE": "AVE",
    "AV": "AVE",
    "AVENUE": "AVE",
    "BLVD": "BLVD",
    "BL": "BLVD",
    "BOULEVARD": "BLVD",
    "CT": "CT",
    "COURT": "CT",
    "DR": "DR",
    "DRIVE": "DR",
    "HWY": "HWY",
    "HIGHWAY": "HWY",
    "LN": "LN",
    "LANE": "LN",
    "PKWY": "PKWY",
    "PARKWAY": "PKWY",
    "PL": "PL",
    "PLACE": "PL",
    "PLZ": "PLZ",
    "PLAZA": "PLZ",
    "RD": "RD",
    "ROAD": "RD",
    "ST": "ST",
    "STREET": "ST",
    "TER": "TER",
    "TERRACE": "TER",
    "WAY": "WAY",
}
_UNIT_RE = re.compile(
    r"\s+(?:#\s*.*|(?:APT|APARTMENT|UNIT|STE|SUITE|ROOM|RM|SPACE|SPC|BLDG|BUILDING|FL|FLOOR)\b\.?\s*.*)$",
    re.IGNORECASE,
)


class LahdPropertyAggregate(TypedDict):
    """Merged LAHD property summary used by the client-side heat layer."""

    apn: str
    address: str
    investigation_case_count: int
    closed_case_count: int
    open_case_count: int
    violation_row_count: int
    violations_cited: int
    violations_cleared: int
    unresolved_violation_count: int
    documented_issue_count: int
    unresolved_issue_count: int
    problem_score: int
    first_case_date: str | None
    latest_case_date: str | None
    lat: float
    lon: float


class LahdLayerMetadata(TypedDict):
    """Metadata attached to the derived LAHD heatmap payload."""

    aggregate_limit: int
    heat_point_count: int
    marker_point_count: int
    geocoded_property_count: int
    max_problem_score: int
    investigation_source_url: str
    violation_source_url: str
    parcel_source_url: str
    data_source: str
    generated_at: str
    artifact_version: int


class LahdLookupMetadata(TypedDict):
    """Metadata attached to the LAHD property lookup payload."""

    aggregate_limit: int
    lookup_record_count: int
    max_problem_score: int
    investigation_source_url: str
    violation_source_url: str
    parcel_source_url: str
    data_source: str
    generated_at: str
    artifact_version: int


class LahdListingLookupResult(TypedDict):
    """Popup-ready LAHD summary for a listing marker."""

    matched: bool
    data_available: bool
    match_type: str | None
    match_distance_meters: float | None
    address: str | None
    apn: str | None
    problem_score: int
    documented_issue_count: int
    unresolved_issue_count: int
    investigation_case_count: int
    open_case_count: int
    violations_cited: int
    unresolved_violation_count: int
    latest_case_date: str | None
    jurisdiction_in_scope: bool | None


def _generated_timestamp() -> str:
    """Return an RFC 3339-like UTC timestamp for payload metadata.
    Second precision keeps generated-at metadata readable and stable across
    artifact builds.


    Returns:
        The generated timestamp text.
    """
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_valid_heat_geojson(payload: Any) -> bool:
    """Check whether a decoded object looks like the expected LAHD layer payload.
    Check the collection envelope before consumers assume they can iterate its
    features.


    Args:
        payload: Structured request, listing, or artifact payload to validate or summarize.

    Returns:
        Whether the payload is a valid LAHD heatmap GeoJSON artifact.
    """
    return (
        isinstance(payload, dict)
        and payload.get("type") == "FeatureCollection"
        and isinstance(payload.get("features"), list)
    )


def load_local_lahd_property_heat_geojson() -> GeoJsonDict | None:
    """Load the precomputed LAHD property heatmap artifact when present.
    The local artifact avoids live Socrata requests during normal popup
    rendering. Invalid or unreadable files return None so callers can use the
    live fallback.


    Returns:
        The loaded local LAHD property heat GeoJSON.
    """
    artifact_path = LAHD_LOCAL_ARTIFACT_PATH
    if not artifact_path.exists():
        return None

    try:
        with gzip.open(artifact_path, "rb") as artifact_file:
            payload = meteorjson.loads(artifact_file.read())
    except OSError as exc:
        logger.warning(f"Failed reading LAHD property heatmap artifact from {artifact_path}: {exc}")
        return None
    except meteorjson.JSONDecodeError as exc:
        logger.warning(f"Failed decoding LAHD property heatmap artifact at {artifact_path}: {exc}")
        return None

    if not _is_valid_heat_geojson(payload):
        logger.warning(f"LAHD property heatmap artifact at {artifact_path} is not a valid FeatureCollection.")
        return None

    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        metadata["data_source"] = "local_artifact"
        metadata.setdefault("artifact_version", LAHD_ARTIFACT_VERSION)

    logger.info(f"Loaded LAHD property heatmap artifact from {artifact_path}.")
    return payload


def write_local_lahd_property_heat_geojson(
    payload: GeoJsonDict,
    output_path: Path | None = None,
) -> Path:
    """Persist a derived LAHD heatmap payload to the local datasets folder.
    Compress the validated collection so it can be loaded quickly without
    shipping an oversized local artifact.


    Args:
        payload: Structured request, listing, or artifact payload to validate or summarize.
        output_path: Filesystem path where the generated artifact is written.

    Returns:
        The written local LAHD property heat GeoJSON.

    Raises:
        ValueError: If the operation cannot be completed.
    """
    if not _is_valid_heat_geojson(payload):
        raise ValueError("LAHD heatmap artifact payload must be a GeoJSON FeatureCollection.")

    artifact_path = (output_path or LAHD_LOCAL_ARTIFACT_PATH).resolve()
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(artifact_path, "wb") as artifact_file:
        artifact_file.write(meteorjson.dumps(payload))

    logger.info(f"Wrote LAHD property heatmap artifact to {artifact_path}.")
    return artifact_path


def _is_valid_lookup_payload(payload: Any) -> bool:
    """Check whether a decoded object looks like the expected LAHD lookup payload.
    The records list is the minimum shape required before the loader builds its
    APN and address indexes.


    Args:
        payload: Structured request, listing, or artifact payload to validate or summarize.

    Returns:
        Whether the payload is a valid LAHD property lookup artifact.
    """
    return isinstance(payload, dict) and isinstance(payload.get("records"), list)


def write_local_lahd_property_lookup(
    payload: JsonDict,
    output_path: Path | None = None,
) -> Path:
    """Persist a derived LAHD property lookup payload to the local datasets folder.
    Reject incomplete payloads before replacing the compressed snapshot used by
    listing popups.


    Args:
        payload: Structured request, listing, or artifact payload to validate or summarize.
        output_path: Filesystem path where the generated artifact is written.

    Returns:
        The written local LAHD property lookup.

    Raises:
        ValueError: If the operation cannot be completed.
    """
    if not _is_valid_lookup_payload(payload):
        raise ValueError("LAHD lookup artifact payload must contain a records list.")

    artifact_path = (output_path or LAHD_LOCAL_LOOKUP_ARTIFACT_PATH).resolve()
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(artifact_path, "wb") as artifact_file:
        artifact_file.write(meteorjson.dumps(payload))

    logger.info(f"Wrote LAHD property lookup artifact to {artifact_path}.")
    return artifact_path


def _request_socrata_rows(url: str, params: dict[str, object]) -> list[JsonDict]:
    """Fetch a JSON row list from a Socrata endpoint.

    Per-parcel queries use a short timeout because they block an open popup;
    bulk artifact builds retain the longer timeout. Reject an API error object
    so it cannot be mistaken for a successful empty result.

    Args:
        url: Socrata dataset endpoint.
        params: Query filters and result fields.

    Returns:
        Rows returned by the dataset.

    Raises:
        requests.RequestException: If the HTTP request fails.
        ValueError: If the response is not a JSON row list.
    """
    response = requests.get(
        url,
        params=params,
        timeout=LAHD_RECORD_REQUEST_TIMEOUT_SECONDS if "apn" in params else LAHD_REQUEST_TIMEOUT_SECONDS,
        headers=_build_socrata_headers(),
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError(f"Unexpected Socrata payload from {url}; expected a row list.")
    return payload


def _request_socrata_status_code(url: str) -> int | None:
    """Return the HTTP status for a cheap Socrata availability probe.
    Request only one row with a short timeout; availability checks should not
    download a full dataset.


    Args:
        url: URL requested, validated, or downloaded by the function.

    Returns:
        The request socrata status code value, or ``None`` when unavailable.
    """
    try:
        response = requests.get(
            url,
            params={"$limit": 1},
            timeout=LAHD_AVAILABILITY_CHECK_TIMEOUT_SECONDS,
            headers=_build_socrata_headers(),
        )
    except requests.RequestException as exc:
        logger.warning(f"LAHD Socrata availability probe failed for {url}: {exc}")
        return None
    return int(response.status_code)


@lru_cache(maxsize=1)
def _get_lahd_live_dataset_status() -> JsonDict:
    """Probe both live LAHD Socrata datasets once for this app process.
    The popup needs both investigations and violations, so either unavailable
    source makes live details unavailable. The cache avoids probing on every
    popup.


    Returns:
        The requested LAHD live dataset status.
    """
    datasets = {
        "investigation": LAHD_INVESTIGATION_DATASET_URL,
        "violation": LAHD_VIOLATION_DATASET_URL,
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            dataset_name: executor.submit(_request_socrata_status_code, url)
            for dataset_name, url in datasets.items()
        }
        status_codes = {
            dataset_name: future.result()
            for dataset_name, future in futures.items()
        }
    available = all(status_code == 200 for status_code in status_codes.values())
    if not available:
        logger.warning(f"Live LAHD datasets are unavailable: {status_codes}")

    return {
        "available": available,
        "status_codes": status_codes,
        "checked_at": _generated_timestamp(),
    }


def get_lahd_live_dataset_status() -> JsonDict:
    """Return cached live LAHD dataset availability for popup UI gating.
    All callers share the process-level probe result until the cache is
    cleared.


    Returns:
        The requested LAHD live dataset status.
    """
    return _get_lahd_live_dataset_status()


def live_lahd_datasets_available() -> bool:
    """Return whether the live LAHD Socrata datasets are currently reachable.
    A single unavailable dataset disables live details so the popup does not
    present a partial record as complete.


    Returns:
        Whether both live LAHD datasets are currently available.
    """
    return bool(get_lahd_live_dataset_status().get("available"))


def prewarm_lahd_live_dataset_status_cache() -> None:
    """Resolve live LAHD dataset availability during startup.
    Run the cached probe before a user opens the first LAHD popup, avoiding
    that network wait during interaction.


    Returns:
        None.
    """
    get_lahd_live_dataset_status()


def _get_socrata_app_token() -> str | None:
    """Return the configured Socrata app token from `.env` or the environment.
    Treat blank values as absent so request headers never contain an empty
    token.


    Returns:
        The requested socrata app token text, or ``None`` when unavailable.
    """
    token = os.getenv("SOCRATA_APP_TOKEN")
    if not token:
        return None
    token = token.strip()
    return token or None


def _build_socrata_headers() -> dict[str, str]:
    """Build headers for city Socrata requests, including an optional app token.
    The stable user agent identifies this client; the app token is added only
    when configured.


    Returns:
        A mapping containing the constructed socrata headers.
    """
    headers = {
        "User-Agent": "WhereToLive.LA/1.0",
        "Accept": "application/json",
    }
    app_token = _get_socrata_app_token()
    if app_token:
        headers["X-App-Token"] = app_token
    return headers


def _fetch_investigation_rows(limit: int, *, offset: int = 0) -> list[JsonDict]:
    """Fetch top LAHD investigation/enforcement property aggregates.
    Group by APN and address, then order by case count so a bounded query
    retains the properties with the most recorded cases.


    Args:
        limit: Maximum number of records to return.
        offset: Number of source records to skip before reading the next page.

    Returns:
        A list containing the fetched investigation rows.
    """
    return _request_socrata_rows(
        LAHD_INVESTIGATION_DATASET_URL,
        {
            "$select": (
                "apn, officialaddress, count(*) AS case_count, "
                "count(closed_date) AS closed_case_count, "
                "min(case_filed_date) AS first_case_date, "
                "max(case_filed_date) AS latest_case_date"
            ),
            "$where": "officialaddress IS NOT NULL AND officialaddress != ''",
            "$group": "apn, officialaddress",
            "$order": "case_count DESC",
            "$limit": limit,
            "$offset": offset,
        },
    )


def _fetch_violation_rows(limit: int, *, offset: int = 0) -> list[JsonDict]:
    """Fetch top LAHD code-violation property aggregates.
    Group violations by APN and address and sort by citations before applying
    the row limit.


    Args:
        limit: Maximum number of records to return.
        offset: Number of source records to skip before reading the next page.

    Returns:
        A list containing the fetched violation rows.
    """
    return _request_socrata_rows(
        LAHD_VIOLATION_DATASET_URL,
        {
            "$select": (
                "apn, address, count(*) AS violation_row_count, "
                "sum(violations_cited) AS violations_cited, "
                "sum(violations_cleared) AS violations_cleared"
            ),
            "$where": "address IS NOT NULL AND address != ''",
            "$group": "apn, address",
            "$order": "violations_cited DESC",
            "$limit": limit,
            "$offset": offset,
        },
    )


def _fetch_property_investigation_records(apn: str, limit: int) -> list[JsonDict]:
    """Fetch raw LAHD investigation/enforcement rows for one property APN.
    Sort newest cases first because the drawer has a fixed row limit and should
    show the latest activity.


    Args:
        apn: Assessor Parcel Number identifying the property.
        limit: Maximum number of records to return.

    Returns:
        A list containing the fetched property investigation records.
    """
    return _request_socrata_rows(
        LAHD_INVESTIGATION_DATASET_URL,
        {
            "apn": apn,
            "$select": "apn, officialaddress, case_filed_date, closed_date, casetype",
            "$order": "case_filed_date DESC",
            "$limit": limit,
        },
    )


def _fetch_property_violation_records(apn: str, limit: int) -> list[JsonDict]:
    """Fetch raw LAHD code-violation rows for one property APN.
    Return the most cited violation types first so the limited drawer rows
    retain the most consequential records.


    Args:
        apn: Assessor Parcel Number identifying the property.
        limit: Maximum number of records to return.

    Returns:
        A list containing the fetched property violation records.
    """
    return _request_socrata_rows(
        LAHD_VIOLATION_DATASET_URL,
        {
            "apn": apn,
            "$select": "apn, address, violationtype, violations_cited, violations_cleared, countviolationtypespercase",
            "$order": "violations_cited DESC",
            "$limit": limit,
        },
    )


def _normalize_lahd_record_text(value: object) -> str:
    """Convert nullable Socrata values to compact display text.
    Strip whitespace and turn null-like values into an empty string before the
    drawer adds its own fallback label.


    Args:
        value: Raw text field from a LAHD dataset row.

    Returns:
        The normalized LAHD record text text.
    """
    return str(value or "").strip()


def _normalize_investigation_record(row: JsonDict) -> JsonDict:
    """Convert a raw investigation/enforcement row into drawer-ready data.
    A close date determines the displayed case status; absent case types get a
    readable fallback.


    Args:
        row: Raw LAHD investigation or enforcement record.

    Returns:
        The normalized investigation record.
    """
    filed_date = _coerce_date_string(row.get("case_filed_date")) or ""
    closed_date = _coerce_date_string(row.get("closed_date")) or ""

    return {
        "filed_date": filed_date,
        "closed_date": closed_date,
        "status": "Closed" if closed_date else "No close date",
        "case_type": _normalize_lahd_record_text(row.get("casetype")) or "Unknown",
        "address": _normalize_lahd_record_text(row.get("officialaddress")),
    }


def _normalize_violation_record(row: JsonDict) -> JsonDict:
    """Convert a raw code-violation row into drawer-ready data.
    Parse citation and clearance counts once so the summary can calculate
    unresolved violations consistently.


    Args:
        row: Raw LAHD property-violation record.

    Returns:
        The normalized violation record.
    """
    cited_date = _coerce_date_string(row.get("violations_cited")) or ""

    return {
        "violation_type": _normalize_lahd_record_text(row.get("violationtype")) or "Unknown",
        "cited_date": cited_date,
        "violations_cleared": _parse_int(row.get("violations_cleared")),
        "violation_types_per_case": _parse_int(row.get("countviolationtypespercase")),
        "address": _normalize_lahd_record_text(row.get("address")),
    }


def _summarize_lahd_property_records(cases: list[JsonDict], violations: list[JsonDict]) -> JsonDict:
    """Build compact counts and address/date context for one APN's record drawer.
    The source stores citation dates on violation rows, not a reliable citation
    count. Count returned rows and subtract cleared counts to estimate
    unresolved violations.


    Args:
        cases: Normalized LAHD investigation and enforcement cases to summarize.
        violations: Normalized LAHD violation records to summarize.

    Returns:
        Aggregate issue and case counts derived from the live LAHD records.
    """
    case_dates = [str(row.get("filed_date") or "") for row in cases if row.get("filed_date")]
    addresses = sorted(
        {
            str(row.get("address") or "").strip()
            for row in [*cases, *violations]
            if str(row.get("address") or "").strip()
        }
    )
    # The live dataset stores ``violations_cited`` as a date. Each returned row
    # represents one violation type record, so count rows rather than parsing the date.
    violations_cited = len(violations)
    violations_cleared = sum(_parse_int(row.get("violations_cleared")) for row in violations)
    unresolved_violations = max(0, violations_cited - violations_cleared)
    open_cases = sum(1 for row in cases if not row.get("closed_date"))

    return {
        "case_count": len(cases),
        "open_case_count": open_cases,
        "violation_row_count": len(violations),
        "violations_cited": violations_cited,
        "violations_cleared": violations_cleared,
        "unresolved_violation_count": unresolved_violations,
        "documented_issue_count": len(cases) + violations_cited,
        "unresolved_issue_count": open_cases + unresolved_violations,
        "first_case_date": min(case_dates) if case_dates else None,
        "latest_case_date": max(case_dates) if case_dates else None,
        "addresses": addresses,
    }


def _summarize_lahd_lookup_record(record: JsonDict) -> JsonDict:
    """Build drawer summary counts from the local aggregate LAHD lookup snapshot.
    The snapshot contains totals rather than individual rows, so this path
    supplies summary counts while leaving the live-record tabs empty.


    Args:
        record: Property record loaded from the local LAHD lookup artifact.

    Returns:
        Aggregate issue and case counts derived from a lookup artifact record.
    """
    address = str(record.get("address") or "").strip()
    return {
        "case_count": _parse_int(record.get("investigation_case_count")),
        "open_case_count": _parse_int(record.get("open_case_count")),
        "violation_row_count": _parse_int(record.get("violation_row_count")),
        "violations_cited": _parse_int(record.get("violations_cited")),
        "violations_cleared": _parse_int(record.get("violations_cleared")),
        "unresolved_violation_count": _parse_int(record.get("unresolved_violation_count")),
        "documented_issue_count": _parse_int(record.get("documented_issue_count")),
        "unresolved_issue_count": _parse_int(record.get("unresolved_issue_count")),
        "first_case_date": str(record.get("first_case_date") or "") or None,
        "latest_case_date": str(record.get("latest_case_date") or "") or None,
        "addresses": [address] if address else [],
    }


def _lahd_detail_unavailable_message(exc: Exception) -> str:
    """Return a user-facing explanation for live LAHD detail fetch failures.
    Give HTTP 403 a specific access message; other errors use a general
    service-unavailable message.


    Args:
        exc: Exception raised while loading the records.

    Returns:
        The LAHD detail unavailable message text.
    """
    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code == 403:
        return (
            "The City data API is currently unavailable due to logged-in access restrictions. "
            "Showing the latest local aggregate snapshot instead."
        )
    return (
        "Specific Housing Department records are unavailable from the City data API right now. "
        "Showing the latest local aggregate snapshot instead."
    )


def _build_lahd_detail_fallback_from_lookup(apn: str, exc: Exception) -> JsonDict | None:
    """Return aggregate-only LAHD details from the local lookup snapshot when live rows fail.
    Keep popup context available during a Socrata outage, while marking the
    detail rows unavailable instead of presenting aggregates as individual
    records.


    Args:
        apn: Assessor Parcel Number identifying the property.
        exc: Exception raised while loading the records.

    Returns:
        The constructed LAHD detail fallback from lookup.
    """
    record = lookup_lahd_property_record_by_apn(apn)
    if record is None:
        return None

    lookup_metadata = get_lahd_property_lookup_metadata()
    detail_status = {
        "live_records_available": False,
        "message": _lahd_detail_unavailable_message(exc),
    }
    generated_at = lookup_metadata.get("generated_at")
    if generated_at:
        detail_status["snapshot_generated_at"] = generated_at

    return {
        "apn": apn,
        "cases": [],
        "violations": [],
        "summary": _summarize_lahd_lookup_record(record),
        "truncated": {
            "cases": False,
            "violations": False,
            "row_limit": LAHD_RECORD_DETAIL_LIMIT,
        },
        "detail_status": detail_status,
        "sources": {
            "investigation_source_url": LAHD_INVESTIGATION_SOURCE_URL,
            "violation_source_url": LAHD_VIOLATION_SOURCE_URL,
        },
        "fetched_at": _generated_timestamp(),
    }


def lahd_records_snapshot_available() -> bool:
    """Check and prewarm the local raw-record snapshot without probing LAHD.

    Missing snapshots disable housing summaries while leaving listing details
    usable. Startup calls this before Gunicorn forks to share the local index.

    Returns:
        Whether the committed snapshot can supply property records.
    """
    try:
        read_records_snapshot()
    except (OSError, ValueError):
        return False
    return True


def load_lahd_property_record_details(apn: str, row_limit: int = LAHD_RECORD_DETAIL_LIMIT) -> JsonDict:
    """Read popup counts and drawer rows from the same complete local snapshot.

    No network calls occur on a visitor request. Source revisions and download
    time accompany the rows so quarterly data is not described as a live lookup.
    The drawer limit still bounds unusually large property records.

    Args:
        apn: Parcel identifier; punctuation is removed before indexing.
        row_limit: Maximum rows displayed per collection.

    Returns:
        Normalized records, summaries, truncation flags, and snapshot provenance.

    Raises:
        ValueError: If the APN is empty or the local snapshot is invalid.
        OSError: If the committed snapshot cannot be read.
    """
    normalized_apn = _normalize_apn(apn)
    if not normalized_apn:
        raise ValueError("A numeric APN is required to read LAHD property records.")
    snapshot = read_records_snapshot()
    limit = max(1, min(int(row_limit), LAHD_RECORD_DETAIL_LIMIT))
    raw_cases = snapshot["cases"].get(normalized_apn, [])
    raw_violations = snapshot["violations"].get(normalized_apn, [])
    cases = [_normalize_investigation_record(row) for row in raw_cases[:limit]]
    violations = [_normalize_violation_record(row) for row in raw_violations[:limit]]
    return {
        "apn": normalized_apn,
        "cases": cases,
        "violations": violations,
        "summary": _summarize_lahd_property_records(cases, violations),
        "truncated": {"cases": len(raw_cases) > limit, "violations": len(raw_violations) > limit, "row_limit": limit},
        # Keep the drawer's legacy row-availability flag; source_mode identifies offline data.
        "detail_status": {"live_records_available": True, "source_mode": "local_snapshot", "snapshot_generated_at": snapshot["generated_at"]},
        "sources": {
            "investigation_source_url": LAHD_INVESTIGATION_SOURCE_URL,
            "violation_source_url": LAHD_VIOLATION_SOURCE_URL,
            "revisions": snapshot["sources"],
        },
        "fetched_at": snapshot["generated_at"],
    }


@lru_cache(maxsize=512)
def fetch_lahd_property_record_details(
    apn: str,
    row_limit: int = LAHD_RECORD_DETAIL_LIMIT,
) -> JsonDict:
    """Fetch live LAHD rows for offline diagnostics of the published source.

    Visitor-facing popups and the drawer use ``load_lahd_property_record_details``
    instead. This diagnostic path retains a marked aggregate-only fallback when
    the source is unavailable; it must not be reintroduced into visitor requests.

    Args:
        apn: Assessor Parcel Number identifying the property.
        row_limit: Maximum live case and violation records retained per collection.

    Returns:
        The fetched LAHD property record details.

    Raises:
        ValueError: If the operation cannot be completed.
    """
    normalized_apn = _normalize_apn(apn)
    if not normalized_apn:
        raise ValueError("A numeric APN is required to fetch LAHD property records.")

    limit = max(1, min(int(row_limit), LAHD_RECORD_DETAIL_LIMIT))
    fetch_limit = limit + 1

    # Fetch investigation and violation records concurrently since they have separate endpoints and can be slow to respond
    # We fetch one more than the requested limit to check whether there are more records than we return
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        cases_future = executor.submit(_fetch_property_investigation_records, normalized_apn, fetch_limit)
        violations_future = executor.submit(_fetch_property_violation_records, normalized_apn, fetch_limit)
        try:
            raw_cases = cases_future.result()
            raw_violations = violations_future.result()
        except requests.RequestException as exc:
            fallback = _build_lahd_detail_fallback_from_lookup(normalized_apn, exc)
            if fallback is not None:
                logger.warning(f"Falling back to local LAHD aggregate snapshot for APN {normalized_apn}: {exc}")
                return fallback
            raise

    cases_truncated = len(raw_cases) > limit
    violations_truncated = len(raw_violations) > limit
    cases = [_normalize_investigation_record(row) for row in raw_cases[:limit]]
    violations = [_normalize_violation_record(row) for row in raw_violations[:limit]]

    return {
        "apn": normalized_apn,
        "cases": cases,
        "violations": violations,
        "summary": _summarize_lahd_property_records(cases, violations),
        "truncated": {
            "cases": cases_truncated,
            "violations": violations_truncated,
            "row_limit": limit,
        },
        "detail_status": {
            "live_records_available": True,
        },
        "sources": {
            "investigation_source_url": LAHD_INVESTIGATION_SOURCE_URL,
            "violation_source_url": LAHD_VIOLATION_SOURCE_URL,
        },
        "fetched_at": _generated_timestamp(),
    }


def _parse_int(value: object) -> int:
    """Coerce Socrata numeric strings into non-negative integers.
    Counts from the public feeds can arrive as decimals, blanks, or negative
    values. Clamp them to zero so issue scores stay usable.


    Args:
        value: Numeric-like LAHD field to parse, defaulting invalid input to zero.

    Returns:
        The parsed integer, defaulting to zero for invalid input.
    """
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _normalize_apn(value: object) -> str:
    """Normalize APNs into the digit-only form used by the LAHub parcel layer.
    The LAHub parcel service expects digits without punctuation or spreadsheet
    formatting.


    Args:
        value: Raw assessor parcel number, with or without separators.

    Returns:
        The normalized APN text.
    """
    digits = re.sub(r"\D+", "", str(value or ""))
    return digits


def _normalize_address(value: object) -> str:
    """Normalize address text for fallback de-duplication.
    Uppercase and remove punctuation so small formatting differences do not
    create duplicate properties when an APN is missing.


    Args:
        value: Raw property address used as a lookup key.

    Returns:
        The normalized address text.
    """
    return re.sub(r"[^A-Z0-9]+", " ", str(value or "").upper()).strip()


def _aggregate_key(apn: str, address: str) -> str | None:
    """Build the stable property key used to merge LAHD sources.
    Prefer APN because it is parcel-specific; use normalized address only when
    the source has no parcel number.


    Args:
        apn: Assessor Parcel Number identifying the property.
        address: Street address used to identify or geocode the property.

    Returns:
        The aggregate key text, or ``None`` when unavailable.
    """
    if apn:
        return f"apn:{apn}"
    normalized_address = _normalize_address(address)
    if normalized_address:
        return f"address:{normalized_address}"
    return None


def _blank_aggregate(apn: str = "") -> LahdPropertyAggregate:
    """Create an empty LAHD property aggregate.
    Initialize every count and coordinate field so investigation-only and
    violation-only rows can share the same merge logic.


    Args:
        apn: Assessor Parcel Number identifying the property.

    Returns:
        A zero-initialized LAHD property aggregate.
    """
    return {
        "apn": apn,
        "address": "",
        "investigation_case_count": 0,
        "closed_case_count": 0,
        "open_case_count": 0,
        "violation_row_count": 0,
        "violations_cited": 0,
        "violations_cleared": 0,
        "unresolved_violation_count": 0,
        "documented_issue_count": 0,
        "unresolved_issue_count": 0,
        "problem_score": 0,
        "first_case_date": None,
        "latest_case_date": None,
        "lat": 0.0,
        "lon": 0.0,
    }


def _coerce_date_string(value: object) -> str | None:
    """Convert a Socrata calendar-date value into a `YYYY-MM-DD` string.
    Removing the time suffix makes date strings safe to compare
    lexicographically when aggregating first and latest case dates.


    Args:
        value: Raw LAHD date field to convert to an ISO date.

    Returns:
        The converted date string text, or ``None`` when unavailable.
    """
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    return normalized.split("T", 1)[0]


def _pick_earlier_date(existing: str | None, candidate: object) -> str | None:
    """Return the earlier non-empty ISO date string.
    ISO date ordering lets the aggregate keep its earliest case date without
    reparsing every value.


    Args:
        existing: Date currently retained by the aggregate.
        candidate: New date considered as an earlier replacement.

    Returns:
        The pick earlier date text, or ``None`` when unavailable.
    """
    candidate_date = _coerce_date_string(candidate)
    if not candidate_date:
        return existing
    if not existing or candidate_date < existing:
        return candidate_date
    return existing


def _pick_later_date(existing: str | None, candidate: object) -> str | None:
    """Return the later non-empty ISO date string.
    ISO date ordering lets the aggregate keep its most recent case date without
    reparsing every value.


    Args:
        existing: Date currently retained by the aggregate.
        candidate: New date considered as a later replacement.

    Returns:
        The pick later date text, or ``None`` when unavailable.
    """
    candidate_date = _coerce_date_string(candidate)
    if not candidate_date:
        return existing
    if not existing or candidate_date > existing:
        return candidate_date
    return existing


def _merge_lahd_rows(
    investigation_rows: list[JsonDict],
    violation_rows: list[JsonDict],
) -> list[LahdPropertyAggregate]:
    """Merge investigation and violation aggregates into one property list.

    Join records by parcel number when available and otherwise by normalized
    address. The combined problem score orders properties before the heatmap
    chooses its limited set of points.

    Args:
        investigation_rows: Grouped LAHD investigation rows to merge by property.
        violation_rows: Grouped LAHD violation rows to merge by property.

    Returns:
        A list containing the merged LAHD rows.
    """
    aggregates: dict[str, LahdPropertyAggregate] = {}
    address_scores: dict[str, dict[str, int]] = {}

    def ensure_record(apn: str, address: str) -> tuple[str, LahdPropertyAggregate] | None:
        """Handle ensure record.

        The helper creates one aggregate record lazily so later source rows can update the same property totals.

        Args:
            apn: Assessor Parcel Number identifying the property.
            address: Street address used to identify or geocode the property.

        Returns:
            The aggregate key and record, or ``None`` when the row has no key.
        """
        key = _aggregate_key(apn, address)
        if not key:
            return None
        record = aggregates.setdefault(key, _blank_aggregate(apn=apn))
        if apn and not record["apn"]:
            record["apn"] = apn
        if address:
            address_scores.setdefault(key, {})
            address_scores[key][address] = address_scores[key].get(address, 0)
        return key, record

    for row in investigation_rows:
        apn = _normalize_apn(row.get("apn"))
        address = str(row.get("officialaddress") or "").strip()
        ensured = ensure_record(apn, address)
        if ensured is None:
            continue
        key, record = ensured
        case_count = _parse_int(row.get("case_count"))
        closed_case_count = _parse_int(row.get("closed_case_count"))
        record["investigation_case_count"] += case_count
        record["closed_case_count"] += min(case_count, closed_case_count)
        record["first_case_date"] = _pick_earlier_date(record["first_case_date"], row.get("first_case_date"))
        record["latest_case_date"] = _pick_later_date(record["latest_case_date"], row.get("latest_case_date"))
        if address:
            address_scores[key][address] += case_count

    for row in violation_rows:
        apn = _normalize_apn(row.get("apn"))
        address = str(row.get("address") or "").strip()
        ensured = ensure_record(apn, address)
        if ensured is None:
            continue
        key, record = ensured
        violation_row_count = _parse_int(row.get("violation_row_count"))
        violations_cited = _parse_int(row.get("violations_cited"))
        violations_cleared = _parse_int(row.get("violations_cleared"))
        record["violation_row_count"] += violation_row_count
        record["violations_cited"] += violations_cited
        record["violations_cleared"] += min(violations_cited, violations_cleared)
        if address:
            address_scores[key][address] += violations_cited

    merged: list[LahdPropertyAggregate] = []
    for key, record in aggregates.items():
        weighted_addresses = address_scores.get(key) or {}
        if weighted_addresses:
            record["address"] = max(
                weighted_addresses.items(),
                key=lambda item: (item[1], len(item[0])),
            )[0]

        record["open_case_count"] = max(
            0,
            int(record["investigation_case_count"]) - int(record["closed_case_count"]),
        )
        record["unresolved_violation_count"] = max(
            0,
            int(record["violations_cited"]) - int(record["violations_cleared"]),
        )
        record["documented_issue_count"] = int(record["investigation_case_count"]) + int(record["violations_cited"])
        record["unresolved_issue_count"] = int(record["open_case_count"]) + int(record["unresolved_violation_count"])
        record["problem_score"] = int(record["documented_issue_count"]) + int(record["unresolved_issue_count"])

        if record["problem_score"] > 0:
            merged.append(record)

    merged.sort(
        key=lambda record: (
            -int(record["problem_score"]),
            -int(record["documented_issue_count"]),
            record["address"],
        )
    )
    return merged


def _coordinates_in_bounds(lat: float, lon: float) -> bool:
    """Check whether a coordinate falls within the coarse LA City map bounds.
    This inexpensive rectangle check rejects obviously misplaced points before
    more detailed jurisdiction or distance work.


    Args:
        lat: Latitude in decimal degrees.
        lon: Longitude in decimal degrees.

    Returns:
        Whether the coordinates fall within the LAHD coverage bounds.
    """
    return (
        LAHD_COORDINATE_BOUNDS["min_lat"] <= lat <= LAHD_COORDINATE_BOUNDS["max_lat"]
        and LAHD_COORDINATE_BOUNDS["min_lon"] <= lon <= LAHD_COORDINATE_BOUNDS["max_lon"]
    )


def _coerce_float(value: object) -> float | None:
    """Convert a numeric-like value to a finite float.
    NaN and infinity are not usable coordinates, so reject them along with
    values that cannot be parsed.


    Args:
        value: Numeric-like coordinate or measurement to convert.

    Returns:
        The converted float value, or ``None`` when unavailable.
    """
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _normalize_city_label(value: object) -> str:
    """Normalize an MLS city/community label for jurisdiction fallback checks.
    Collapse whitespace and case differences so community labels compare
    consistently with the known LA City names.


    Args:
        value: Raw MLS city or community label.

    Returns:
        The normalized city label text.
    """
    return re.sub(r"\s+", " ", str(value or "").strip().upper())


@lru_cache(maxsize=2)
def _load_la_city_boundary(
    boundary_path: str,
    boundary_mtime_ns: int,
) -> BaseGeometry | None:
    """Load the official City of Los Angeles boundary geometry.

    Union every valid geometry in the source file before testing jurisdiction.
    An unreadable file yields no boundary instead of making out-of-city
    assumptions.

    Args:
        boundary_path: Filesystem path to the jurisdiction boundary GeoJSON.
        boundary_mtime_ns: File modification time included in the cache key.

    Returns:
        The loaded la city boundary.
    """
    del boundary_mtime_ns

    path = Path(boundary_path)
    try:
        payload = meteorjson.loads(path.read_bytes())
    except (OSError, meteorjson.JSONDecodeError) as exc:
        logger.warning(f"Failed loading City of Los Angeles boundary from {path}: {exc}")
        return None

    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list) or not features:
        logger.warning(f"City of Los Angeles boundary at {path} is missing GeoJSON features.")
        return None

    geometries = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        if isinstance(geometry, dict):
            geometries.append(shape(geometry))

    if not geometries:
        logger.warning(f"City of Los Angeles boundary at {path} has no usable geometries.")
        return None

    boundary = geometries[0]
    for geometry in geometries[1:]:
        boundary = boundary.union(geometry)
    return boundary


def is_listing_in_los_angeles_city(
    *,
    city: object,
    latitude: object,
    longitude: object,
    boundary_path: Path = LA_CITY_BOUNDARY_PATH,
) -> bool | None:
    """Return whether a listing appears to be within City of Los Angeles limits.

    `False` is returned only when coordinates place the listing outside the
    official city boundary and the MLS city label is not a known Los Angeles
    community label. `None` means jurisdiction could not be confidently
    determined, so callers should avoid hiding data based on scope alone.

    Args:
        city: MLS city or community label used for jurisdiction detection.
        latitude: Property latitude in decimal degrees.
        longitude: Property longitude in decimal degrees.
        boundary_path: Filesystem path to the jurisdiction boundary GeoJSON.

    Returns:
        Whether the listing is within the City of Los Angeles, or ``None``
        when its jurisdiction cannot be determined.
    """
    normalized_city = _normalize_city_label(city)
    lat = _coerce_float(latitude)
    lon = _coerce_float(longitude)

    if lat is not None and lon is not None and not _coordinates_in_bounds(lat, lon):
        return None if normalized_city in _LA_CITY_LISTING_CITY_LABELS else False

    if lat is not None and lon is not None:
        try:
            boundary_mtime_ns = boundary_path.stat().st_mtime_ns
        except OSError:
            boundary_mtime_ns = 0

        boundary = _load_la_city_boundary(str(boundary_path), boundary_mtime_ns) if boundary_mtime_ns else None
        if boundary is not None:
            if boundary.covers(Point(lon, lat)):
                return True
            if normalized_city in _LA_CITY_LISTING_CITY_LABELS:
                return True
            return False

    if normalized_city == "LOS ANGELES":
        return True
    return None


def _load_geocode_cache(cache_path: Path) -> dict[str, JsonDict]:
    """Load cached LAHD property coordinate results.

    A malformed or missing cache must degrade to an empty mapping so artifact refresh can continue.

    Args:
        cache_path: Filesystem path to the persistent cache.

    Returns:
        A mapping containing the loaded geocode cache.
    """
    if not cache_path.exists():
        return {}
    try:
        payload = meteorjson.loads(cache_path.read_bytes())
    except (OSError, meteorjson.JSONDecodeError) as exc:
        logger.warning(f"Failed reading LAHD geocode cache at {cache_path}: {exc}")
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_geocode_cache(cache_path: Path, cache: dict[str, JsonDict]) -> None:
    """Persist cached LAHD property coordinate results.

    Writing through a temporary file avoids leaving a partially written cache if the process is interrupted.

    Args:
        cache_path: Filesystem path to the persistent cache.
        cache: Mutable geocoding cache keyed by normalized property identity.

    Returns:
        None.
    """
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(meteorjson.dumps(cache, option=meteorjson.OPT_INDENT_2 | meteorjson.OPT_SORT_KEYS))


def _cache_key_for_record(record: LahdPropertyAggregate) -> str:
    """Return the coordinate-cache key for an aggregate record.

    Stable keys let repeated records reuse the same parcel coordinate without depending on mutable row order.

    Args:
        record: LAHD property record whose identity should be cached.

    Returns:
        The cache key for record text.
    """
    if record["apn"]:
        return f"apn:{record['apn']}"
    return f"address:{_normalize_address(record['address'])}"


def _centroid_from_feature(feature: JsonDict) -> tuple[float, float] | None:
    """Extract a representative lon/lat point from a GeoJSON polygon feature.

    Polygon centers provide a representative point for later parcel-distance comparisons.

    Args:
        feature: GeoJSON feature being inspected or rendered.

    Returns:
        A tuple containing the centroid from feature.
    """
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return None

    try:
        representative_point = shape(geometry).representative_point()
    except Exception:
        return None

    try:
        lon = float(representative_point.x)
        lat = float(representative_point.y)
    except (TypeError, ValueError):
        return None

    if not math.isfinite(lat) or not math.isfinite(lon) or not _coordinates_in_bounds(lat, lon):
        return None
    return lat, lon


def _quote_sql_string(value: str) -> str:
    """Quote a string for the simple ArcGIS SQL `IN (...)` clauses used here.

    Escaping embedded apostrophes keeps ArcGIS string literals valid in batched APN queries.

    Args:
        value: Literal text to escape and quote for SQL.

    Returns:
        The quote SQL string text.
    """
    return "'" + value.replace("'", "''") + "'"


def _query_parcel_centroid_chunk(
    session: requests.Session,
    apns: list[str],
) -> dict[str, tuple[float, float]]:
    """Query LAHub parcel polygons for one APN chunk and return representative points.

    The public LAHD rows do not supply reliable map coordinates. Use parcel
    geometry to place a property once its APN is known, skipping parcels
    without usable geometry.

    Args:
        session: HTTP session used to query parcel centroids from ArcGIS.
        apns: Assessor Parcel Numbers included in the parcel query.

    Returns:
        A mapping containing the query parcel centroid chunk.
    """
    if not apns:
        return {}

    response = session.post(
        LAHD_PARCEL_QUERY_URL,
        data={
            "where": f"AIN IN ({','.join(_quote_sql_string(apn) for apn in apns)})",
            "outFields": "AIN",
            "returnGeometry": "true",
            "outSR": "4326",
            "f": "geojson",
        },
        timeout=LAHD_REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()

    if isinstance(payload, dict) and payload.get("error"):
        if len(apns) > 1:
            midpoint = len(apns) // 2
            return {
                **_query_parcel_centroid_chunk(session, apns[:midpoint]),
                **_query_parcel_centroid_chunk(session, apns[midpoint:]),
            }
        logger.warning(f"LAHub parcel query failed for APN {apns[0]}: {payload.get('error')}")
        return {}

    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        return {}

    coordinates: dict[str, tuple[float, float]] = {}
    for feature in features:
        if not isinstance(feature, dict):
            continue
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            continue
        apn = _normalize_apn(properties.get("AIN"))
        if not apn:
            continue
        centroid = _centroid_from_feature(feature)
        if centroid is not None:
            coordinates[apn] = centroid

    return coordinates


def _fetch_parcel_centroids(apns: list[str]) -> dict[str, tuple[float, float]]:
    """Fetch APN representative points from the LAHub parcel layer.

    Batching APNs limits request size while avoiding one network request per property.

    Args:
        apns: Assessor Parcel Numbers included in the parcel query.

    Returns:
        A mapping containing the fetched parcel centroids.
    """
    unique_apns = sorted({apn for apn in apns if apn})
    if not unique_apns:
        return {}

    session = requests.Session()
    session.headers.update({"User-Agent": "WhereToLive.LA/1.0"})
    centroids: dict[str, tuple[float, float]] = {}

    for start in range(0, len(unique_apns), LAHD_PARCEL_BATCH_SIZE):
        chunk = unique_apns[start : start + LAHD_PARCEL_BATCH_SIZE]
        centroids.update(_query_parcel_centroid_chunk(session, chunk))

    logger.info(f"Resolved {len(centroids)} of {len(unique_apns)} LAHD APNs through LAHub parcels.")
    return centroids


def _attach_coordinates(
    records: list[LahdPropertyAggregate],
    *,
    candidate_limit: int,
    cache_path: Path,
) -> list[LahdPropertyAggregate]:
    """Attach coordinates to top LAHD property records using cached and LAHub parcel points.

    Only the highest-ranked candidates need geocoding for the bounded map
    layer. Reuse saved points first, then query missing parcels so rebuilding
    the artifact avoids repeat requests.

    Args:
        records: Property or source records to transform into the requested artifact.
        candidate_limit: Maximum parcel candidates queried in each geocoding batch.
        cache_path: Filesystem path to the persistent cache.

    Returns:
        A list containing the attach coordinates.
    """
    candidates = records[:candidate_limit]
    cache = _load_geocode_cache(cache_path)
    missing_apns: list[str] = []

    for record in candidates:
        cache_key = _cache_key_for_record(record)
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            try:
                lat = float(cached.get("lat"))
                lon = float(cached.get("lon"))
            except (TypeError, ValueError):
                lat = lon = math.nan
            if math.isfinite(lat) and math.isfinite(lon) and _coordinates_in_bounds(lat, lon):
                record["lat"] = lat
                record["lon"] = lon
                continue
        if record["apn"]:
            missing_apns.append(record["apn"])

    parcel_centroids = _fetch_parcel_centroids(missing_apns)
    for record in candidates:
        if record["lat"] and record["lon"]:
            continue
        if not record["apn"]:
            continue
        centroid = parcel_centroids.get(record["apn"])
        if centroid is None:
            continue
        lat, lon = centroid
        record["lat"] = lat
        record["lon"] = lon
        cache[_cache_key_for_record(record)] = {
            "lat": round(lat, 7),
            "lon": round(lon, 7),
            "source": "lahub_apn_parcel",
            "apn": record["apn"],
            "address": record["address"],
        }

    if parcel_centroids:
        _write_geocode_cache(cache_path, cache)

    geocoded = [
        record
        for record in candidates
        if record["lat"] and record["lon"] and _coordinates_in_bounds(record["lat"], record["lon"])
    ]
    geocoded.sort(
        key=lambda record: (
            -int(record["problem_score"]),
            -int(record["documented_issue_count"]),
            record["address"],
        )
    )
    return geocoded


def _normalize_property_address_for_lookup(value: object) -> str:
    """Normalize a listing or LAHD address to a parcel-level street-address key.

    MLS rental addresses often include unit fragments (`#4`, `APT 2`, etc.) while
    LAHD records are property-level. This strips unit text and normalizes common
    street suffixes before comparison.

    Args:
        value: Property address to canonicalize for artifact matching.

    Returns:
        The normalized property address for lookup text.
    """
    raw_value = str(value or "").strip().upper()
    if not raw_value:
        return ""

    street_only = raw_value.split(",", 1)[0]
    street_only = _UNIT_RE.sub("", street_only)
    street_only = re.sub(r"[^A-Z0-9/]+", " ", street_only)
    tokens = [token for token in street_only.split() if token]
    if tokens:
        tokens[-1] = _STREET_SUFFIX_NORMALIZATION.get(tokens[-1], tokens[-1])
    return " ".join(tokens)


def _property_address_parts(value: object) -> tuple[str, str, str] | None:
    """Separate a street number, direction, and route for cautious parcel matching.

    A listing can omit the direction present in LAHD's address. Keep it separate
    so that omission can be resolved only when the remaining address is unique.

    Args:
        value: Listing or LAHD street address.

    Returns:
        Street number, direction, and route, or ``None`` for an incomplete address.
    """
    tokens = _normalize_property_address_for_lookup(value).split()
    if len(tokens) < 3 or not tokens[0].isdigit():
        return None
    direction = tokens[1] if tokens[1] in _STREET_DIRECTIONS else ""
    route = " ".join(tokens[2:] if direction else tokens[1:])
    return (tokens[0], direction, route) if route else None


def _coerce_marker_lookup_record(point: object) -> JsonDict | None:
    """Convert a compact marker tuple into a popup lookup record.

    Compact artifact tuples are validated here so malformed coordinates never enter the lookup indexes.

    Args:
        point: Spatial point and associated property record to normalize.

    Returns:
        A normalized marker lookup record, or ``None`` if coordinates are invalid.
    """
    if not isinstance(point, list) or len(point) < 16:
        return None

    try:
        record: JsonDict = {
            "lat": float(point[0]),
            "lon": float(point[1]),
            "problem_score": _parse_int(point[2]),
            "documented_issue_count": _parse_int(point[3]),
            "unresolved_issue_count": _parse_int(point[4]),
            "investigation_case_count": _parse_int(point[5]),
            "open_case_count": _parse_int(point[6]),
            "violations_cited": _parse_int(point[7]),
            "unresolved_violation_count": _parse_int(point[8]),
            "violation_row_count": _parse_int(point[9]),
            "closed_case_count": _parse_int(point[10]),
            "violations_cleared": _parse_int(point[11]),
            "address": str(point[12] or "").strip(),
            "apn": str(point[13] or "").strip() or None,
            "first_case_date": str(point[14] or "").strip() or None,
            "latest_case_date": str(point[15] or "").strip() or None,
        }
    except (TypeError, ValueError):
        return None

    if not _coordinates_in_bounds(float(record["lat"]), float(record["lon"])):
        return None
    if not record["address"]:
        return None
    return record


def _empty_lahd_listing_lookup_result(
    *,
    data_available: bool,
    jurisdiction_in_scope: bool | None = True,
) -> LahdListingLookupResult:
    """Return the default no-match payload used by listing popups.

    A consistent payload keeps popups simple across no-match, out-of-scope, and unavailable states.

    Args:
        data_available: Whether the backing dataset was available for the lookup.
        jurisdiction_in_scope: Whether jurisdiction in scope behavior is enabled.

    Returns:
        An empty LAHD lookup result for an unmatched listing.
    """
    return {
        "matched": False,
        "data_available": data_available,
        "match_type": None,
        "match_distance_meters": None,
        "address": None,
        "apn": None,
        "problem_score": 0,
        "documented_issue_count": 0,
        "unresolved_issue_count": 0,
        "investigation_case_count": 0,
        "open_case_count": 0,
        "violations_cited": 0,
        "unresolved_violation_count": 0,
        "latest_case_date": None,
        "jurisdiction_in_scope": jurisdiction_in_scope,
    }


def out_of_scope_lahd_listing_lookup_result() -> LahdListingLookupResult:
    """Return a hidden-by-client payload for listings outside LAHD jurisdiction.

    The client can hide jurisdiction-specific rows without treating outside coverage as missing data.

    Returns:
        A lookup result indicating that the listing is outside LAHD coverage.
    """
    return _empty_lahd_listing_lookup_result(data_available=True, jurisdiction_in_scope=False)


def unavailable_lahd_listing_lookup_result() -> LahdListingLookupResult:
    """Return a hidden-by-client payload when live LAHD datasets are unavailable.

    Unavailable source data is kept distinct from a successful lookup with no matching property.

    Returns:
        A lookup result indicating that LAHD data is unavailable.
    """
    return _empty_lahd_listing_lookup_result(data_available=False)


@lru_cache(maxsize=4)
def _load_lahd_listing_lookup(
    artifact_path: str,
    artifact_mtime_ns: int,
) -> dict[str, Any]:
    """Load the LAHD property lookup records for listing popups.

    Build address and APN indexes once per artifact version. Keep every record
    at a street address so an ambiguous address cannot silently pick one APN.
    Missing or unreadable artifacts return empty indexes.

    Args:
        artifact_path: Filesystem path to the local data artifact.
        artifact_mtime_ns: Artifact modification time used to invalidate the cache.

    Returns:
        A mapping containing the loaded LAHD listing lookup.
    """
    del artifact_mtime_ns

    path = Path(artifact_path)
    if not path.exists():
        return {"records": [], "address_index": {}, "directionless_index": {}, "apn_index": {}, "metadata": {}}

    try:
        with gzip.open(path, "rb") as artifact_file:
            payload = meteorjson.loads(artifact_file.read())
    except (OSError, meteorjson.JSONDecodeError) as exc:
        logger.warning(f"Failed loading LAHD listing lookup from {path}: {exc}")
        return {"records": [], "address_index": {}, "directionless_index": {}, "apn_index": {}, "metadata": {}}

    marker_points = payload.get("records") if isinstance(payload, dict) else None
    if not isinstance(marker_points, list):
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            return {"records": [], "address_index": {}, "directionless_index": {}, "apn_index": {}, "metadata": {}}

        properties = features[0].get("properties") if isinstance(features[0], dict) else None
        marker_points = properties.get("marker_points") if isinstance(properties, dict) else None
        if not isinstance(marker_points, list):
            return {"records": [], "address_index": {}, "directionless_index": {}, "apn_index": {}, "metadata": {}}

    records = [
        record
        for record in (_coerce_marker_lookup_record(point) for point in marker_points)
        if record is not None
    ]
    address_index: dict[str, list[JsonDict]] = {}
    directionless_index: dict[tuple[str, str], list[JsonDict]] = {}
    apn_index: dict[str, JsonDict] = {}
    for record in records:
        address_key = _normalize_property_address_for_lookup(record.get("address"))
        if not address_key:
            continue
        address_index.setdefault(address_key, []).append(record)

        address_parts = _property_address_parts(record.get("address"))
        if address_parts:
            number, _, route = address_parts
            directionless_index.setdefault((number, route), []).append(record)

        apn = _normalize_apn(record.get("apn"))
        if apn:
            existing_by_apn = apn_index.get(apn)
            if existing_by_apn is None or _parse_int(record.get("problem_score")) > _parse_int(
                existing_by_apn.get("problem_score")
            ):
                apn_index[apn] = record

    metadata = payload.get("metadata") if isinstance(payload, dict) and isinstance(payload.get("metadata"), dict) else {}
    return {
        "records": records,
        "address_index": address_index,
        "directionless_index": directionless_index,
        "apn_index": apn_index,
        "metadata": metadata,
    }


def _load_lahd_lookup_artifact(artifact_path: Path = LAHD_LOCAL_LOOKUP_ARTIFACT_PATH) -> dict[str, Any]:
    """Load the cached LAHD lookup artifact with indexes.

    The artifact version keys the cache so rebuilt lookup files do not reuse stale indexes.

    Args:
        artifact_path: Filesystem path to the local data artifact.

    Returns:
        A mapping containing the loaded LAHD lookup artifact.
    """
    try:
        artifact_mtime_ns = artifact_path.stat().st_mtime_ns
    except OSError:
        return {"records": [], "address_index": {}, "directionless_index": {}, "apn_index": {}, "metadata": {}}

    return _load_lahd_listing_lookup(str(artifact_path), artifact_mtime_ns)


def lookup_lahd_property_record_by_apn(
    apn: object,
    artifact_path: Path = LAHD_LOCAL_LOOKUP_ARTIFACT_PATH,
) -> JsonDict | None:
    """Return a local aggregate LAHD lookup record by APN.

    The local index serves popup requests without issuing a live source query for each listing.

    Args:
        apn: Assessor Parcel Number identifying the property.
        artifact_path: Filesystem path to the local data artifact.

    Returns:
        The matching LAHD property record by APN.
    """
    normalized_apn = _normalize_apn(apn)
    if not normalized_apn:
        return None

    lookup = _load_lahd_lookup_artifact(artifact_path)
    apn_index: dict[str, JsonDict] = lookup.get("apn_index") or {}
    return apn_index.get(normalized_apn)


def get_lahd_property_lookup_metadata(
    artifact_path: Path = LAHD_LOCAL_LOOKUP_ARTIFACT_PATH,
) -> JsonDict:
    """Return metadata for the local LAHD aggregate lookup snapshot.

    Metadata lets callers describe the artifact snapshot without loading every record.

    Args:
        artifact_path: Filesystem path to the local data artifact.

    Returns:
        The requested LAHD property lookup metadata.
    """
    lookup = _load_lahd_lookup_artifact(artifact_path)
    metadata = lookup.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def prewarm_lahd_listing_lookup_cache() -> None:
    """Load local LAHD lookup data during app startup instead of the first popup.

    Startup loading moves disk and index work off the first user’s popup request.

    Returns:
        None.
    """
    started_at = time.time()
    try:
        lookup = _load_lahd_lookup_artifact(LAHD_LOCAL_LOOKUP_ARTIFACT_PATH)
        try:
            boundary_mtime_ns = LA_CITY_BOUNDARY_PATH.stat().st_mtime_ns
        except OSError:
            boundary_mtime_ns = 0
        if boundary_mtime_ns:
            _load_la_city_boundary(str(LA_CITY_BOUNDARY_PATH), boundary_mtime_ns)
    except Exception as exc:
        logger.warning(f"Failed prewarming LAHD listing lookup cache: {exc}")
        return

    logger.info(
        "Prewarmed LAHD listing lookup cache with "
        f"{len(lookup.get('records') or []):,} records in {time.time() - started_at:.2f}s."
    )


def _postal_zip_for_lahd_lookup(value: object) -> str | None:
    """Read a trailing five-digit ZIP from a listing or LAHD address.

    Both sources include ZIPs after the street text. Requiring ZIP agreement
    prevents an identical street address in another part of LA City from
    claiming the listing's parcel.

    Args:
        value: Full listing or LAHD address text.

    Returns:
        The five-digit ZIP, or ``None`` when the address lacks one.
    """
    match = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", str(value or ""))
    return match.group(1) if match else None


def _unique_lahd_address_record(candidates: list[JsonDict], postal_zip: str) -> JsonDict | None:
    """Accept an address only when its records identify one APN.

    Several LAHD rows can share a street address while representing separate
    parcels. Filter by ZIP first, then reject any remaining APN ambiguity;
    counts and coordinates cannot establish which parcel a listing occupies.

    Args:
        candidates: LAHD records with the same normalized street address.
        postal_zip: Listing ZIP required for parcel agreement.

    Returns:
        The single parcel's record, or ``None`` when APNs differ or are missing.
    """
    same_zip = [record for record in candidates if _postal_zip_for_lahd_lookup(record.get("address")) == postal_zip]
    apns = {_normalize_apn(record.get("apn")) for record in same_zip}
    if len(apns) != 1 or not next(iter(apns)):
        return None
    return max(same_zip, key=lambda record: _parse_int(record.get("problem_score")))


def lookup_lahd_property_for_listing(
    *,
    address: object,
    latitude: object,
    longitude: object,
    artifact_path: Path = LAHD_LOCAL_LOOKUP_ARTIFACT_PATH,
) -> LahdListingLookupResult:
    """Find the APN for a listing only from an unambiguous street address.

    MLS coordinates can be misplaced or shared by nearby parcels. Use a local
    address index and require the same ZIP to resolve the APN, allowing an omitted
    street direction only when it still identifies one parcel. Return no stored
    issue counts; the listing API fills those from live records.

    Args:
        address: Listing street address, optionally including a unit.
        latitude: Listing latitude, ignored for parcel identity.
        longitude: Listing longitude, ignored for parcel identity.
        artifact_path: Filesystem path to the local APN index.

    Returns:
        The matched LAHD parcel or an explicit no-match result.
    """
    del latitude, longitude
    try:
        artifact_mtime_ns = artifact_path.stat().st_mtime_ns
    except OSError:
        return _empty_lahd_listing_lookup_result(data_available=False)

    lookup = _load_lahd_listing_lookup(str(artifact_path), artifact_mtime_ns)
    if not lookup.get("records"):
        return _empty_lahd_listing_lookup_result(data_available=False)

    address_parts = _property_address_parts(address)
    postal_zip = _postal_zip_for_lahd_lookup(address)
    if address_parts is None or postal_zip is None:
        return _empty_lahd_listing_lookup_result(data_available=True)

    address_key = _normalize_property_address_for_lookup(address)
    address_index: dict[str, list[JsonDict]] = lookup.get("address_index") or {}
    record = _unique_lahd_address_record(address_index.get(address_key, []), postal_zip)
    if record is None and address_index.get(address_key):
        return _empty_lahd_listing_lookup_result(data_available=True)

    if record is None:
        number, direction, route = address_parts
        if direction:
            return _empty_lahd_listing_lookup_result(data_available=True)
        directionless_index: dict[tuple[str, str], list[JsonDict]] = lookup.get("directionless_index") or {}
        record = _unique_lahd_address_record(directionless_index.get((number, route), []), postal_zip)
    if record is None:
        return _empty_lahd_listing_lookup_result(data_available=True)

    return {
        **_empty_lahd_listing_lookup_result(data_available=True),
        "matched": True,
        "match_type": "address",
        "address": str(record.get("address") or "") or None,
        "apn": _normalize_apn(record.get("apn")),
    }


def _pick_quantile_threshold(values: list[int], fraction: float) -> int:
    """Return a stable integer quantile threshold from a sorted integer distribution.

    Quantile selection keeps visual tiers useful when issue counts are highly skewed.

    Args:
        values: Integer scores from which the quantile is selected.
        fraction: Quantile fraction between zero and one.

    Returns:
        The integer score at the requested quantile, bounded by the minimum.
    """
    if not values:
        return 0
    index = min(len(values) - 1, max(0, math.ceil(fraction * len(values)) - 1))
    return int(values[index])


def _marker_score_thresholds(marker_records: list[LahdPropertyAggregate]) -> tuple[int, int, int, int]:
    """Derive discrete score thresholds for zoomed-in marker styling.

    Four ordered breaks map combined property scores into the marker categories shown on the map.

    Args:
        marker_records: Property records eligible to become map markers.

    Returns:
        A tuple containing the marker score thresholds.
    """
    scores = sorted(
        int(record["problem_score"])
        for record in marker_records
        if int(record["problem_score"]) > 0
    )
    if not scores:
        return (0, 0, 0, 0)
    return (
        _pick_quantile_threshold(scores, 0.50),
        _pick_quantile_threshold(scores, 0.75),
        _pick_quantile_threshold(scores, 0.90),
        _pick_quantile_threshold(scores, 0.975),
    )


def _build_heat_points(records: list[LahdPropertyAggregate]) -> list[HeatPointTuple]:
    """Convert geocoded records into Leaflet.heat weighted point tuples.

    Heat tuples contain only valid coordinates and intensity values accepted by Leaflet.heat.

    Args:
        records: Property or source records to transform into the requested artifact.

    Returns:
        A list containing the constructed heat points.
    """
    if not records:
        return []

    max_score = max(int(record["problem_score"]) for record in records)
    if max_score <= 0:
        return []

    points: list[HeatPointTuple] = []
    for record in records:
        score = int(record["problem_score"])
        intensity = round(
            min(1.0, max(LAHD_HEAT_INTENSITY_FLOOR, math.sqrt(score / max_score))),
            4,
        )
        points.append([round(record["lat"], 6), round(record["lon"], 6), intensity])
    return points


def _build_marker_points(records: list[LahdPropertyAggregate]) -> list[MarkerPointTuple]:
    """Convert geocoded records into compact popup-ready marker tuples.

    Compact tuples keep the browser payload small while retaining fields needed by popup lookups.

    Args:
        records: Property or source records to transform into the requested artifact.

    Returns:
        A list containing the constructed marker points.
    """
    return [
        [
            round(record["lat"], 6),
            round(record["lon"], 6),
            int(record["problem_score"]),
            int(record["documented_issue_count"]),
            int(record["unresolved_issue_count"]),
            int(record["investigation_case_count"]),
            int(record["open_case_count"]),
            int(record["violations_cited"]),
            int(record["unresolved_violation_count"]),
            int(record["violation_row_count"]),
            int(record["closed_case_count"]),
            int(record["violations_cleared"]),
            record["address"],
            record["apn"],
            record["first_case_date"],
            record["latest_case_date"],
        ]
        for record in records
    ]


def _build_heat_anchor_feature(
    heat_records: list[LahdPropertyAggregate],
    marker_records: list[LahdPropertyAggregate],
) -> GeoJsonDict:
    """Build the single invisible GeoJSON anchor used to mount the LAHD heat layer.

    Dash Leaflet needs a GeoJSON feature to carry the heat and marker arrays.
    The anchor sits at their average location and remains invisible to map
    users.

    Args:
        heat_records: Geocoded LAHD records used to anchor the heatmap extent.
        marker_records: Property records eligible to become map markers.

    Returns:
        The constructed heat anchor feature.
    """
    if not heat_records:
        anchor_lat = (LAHD_COORDINATE_BOUNDS["min_lat"] + LAHD_COORDINATE_BOUNDS["max_lat"]) / 2
        anchor_lon = (LAHD_COORDINATE_BOUNDS["min_lon"] + LAHD_COORDINATE_BOUNDS["max_lon"]) / 2
    else:
        anchor_lat = round(sum(record["lat"] for record in heat_records) / len(heat_records), 6)
        anchor_lon = round(sum(record["lon"] for record in heat_records) / len(heat_records), 6)

    max_problem_score = max((int(record["problem_score"]) for record in heat_records), default=0)
    first_dates = [record["first_case_date"] for record in marker_records if record["first_case_date"]]
    latest_dates = [record["latest_case_date"] for record in marker_records if record["latest_case_date"]]

    return {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [anchor_lon, anchor_lat],
        },
        "properties": {
            "layer_role": "lahd_property_heat_anchor",
            "heat_points": _build_heat_points(heat_records),
            "marker_points": _build_marker_points(marker_records),
            "heat_max_intensity": 1.0,
            "max_problem_score": max_problem_score,
            "marker_score_breaks": list(_marker_score_thresholds(marker_records)),
            "marker_zoom_min": LAHD_MARKER_ZOOM_MIN,
            "heat_zoom_max": LAHD_HEAT_ZOOM_MAX,
            "window_start": min(first_dates) if first_dates else None,
            "window_end": max(latest_dates) if latest_dates else None,
        },
    }


def _build_lahd_property_lookup_payload(
    lookup_records: list[LahdPropertyAggregate],
    *,
    aggregate_limit: int,
) -> JsonDict:
    """Build the compact property lookup artifact used by listing popups.

    The compact payload is designed for local address, APN, and spatial matching at request time.

    Args:
        lookup_records: Normalized property records written to the lookup artifact.
        aggregate_limit: Maximum number of aggregate records to retrieve.

    Returns:
        The constructed LAHD property lookup payload.
    """
    max_problem_score = max((int(record["problem_score"]) for record in lookup_records), default=0)
    metadata: LahdLookupMetadata = {
        "aggregate_limit": aggregate_limit,
        "lookup_record_count": len(lookup_records),
        "max_problem_score": max_problem_score,
        "investigation_source_url": LAHD_INVESTIGATION_SOURCE_URL,
        "violation_source_url": LAHD_VIOLATION_SOURCE_URL,
        "parcel_source_url": LAHD_PARCEL_QUERY_URL.rsplit("/", 1)[0],
        "data_source": "socrata_lahub_live",
        "generated_at": _generated_timestamp(),
        "artifact_version": LAHD_ARTIFACT_VERSION,
    }

    return {
        "records": _build_marker_points(lookup_records),
        "metadata": metadata,
    }


def _build_live_lahd_property_lookup(
    *,
    aggregate_limit: int = LAHD_DEFAULT_LOOKUP_LIMIT,
    geocode_cache_path: Path = LAHD_GEOCODE_CACHE_PATH,
) -> JsonDict:
    """Build the full listing-popup LAHD property lookup payload.

    Live records are folded into property aggregates before they are exposed to listing popups.

    Args:
        aggregate_limit: Maximum number of aggregate records to retrieve.
        geocode_cache_path: Filesystem path to the persistent geocoding cache.

    Returns:
        The constructed live LAHD property lookup.
    """
    started_at = time.time()
    investigation_rows = _fetch_investigation_rows(aggregate_limit)
    violation_rows = _fetch_violation_rows(aggregate_limit)
    merged_records = _merge_lahd_rows(investigation_rows, violation_rows)
    lookup_records = _attach_coordinates(
        merged_records,
        candidate_limit=aggregate_limit,
        cache_path=geocode_cache_path,
    )
    payload = _build_lahd_property_lookup_payload(
        lookup_records,
        aggregate_limit=aggregate_limit,
    )
    logger.info(f"Built LAHD property lookup with {len(lookup_records)} records in {time.time() - started_at:.2f}s.")
    return payload


def _build_live_lahd_property_heat_geojson(
    *,
    aggregate_limit: int = LAHD_DEFAULT_AGGREGATE_LIMIT,
    max_heat_points: int = LAHD_MAX_HEAT_POINTS,
    max_marker_points: int = LAHD_MAX_MARKER_POINTS,
    geocode_cache_path: Path = LAHD_GEOCODE_CACHE_PATH,
) -> GeoJsonDict:
    """Build the LAHD property heatmap payload from Socrata and LAHub parcels.

    Investigation and violation aggregates are merged before ranking and
    geocoding. Separate limits for heat points and detailed markers keep the
    map responsive at different zoom levels.

    Args:
        aggregate_limit: Maximum number of aggregate records to retrieve.
        max_heat_points: Maximum number of heatmap points to emit.
        max_marker_points: Maximum number of property markers to emit.
        geocode_cache_path: Filesystem path to the persistent geocoding cache.

    Returns:
        The constructed live LAHD property heat GeoJSON.
    """
    started_at = time.time()
    investigation_rows = _fetch_investigation_rows(aggregate_limit)
    violation_rows = _fetch_violation_rows(aggregate_limit)
    merged_records = _merge_lahd_rows(investigation_rows, violation_rows)
    geocoded_records = _attach_coordinates(
        merged_records,
        candidate_limit=max(max_heat_points, max_marker_points) * 2,
        cache_path=geocode_cache_path,
    )

    heat_records = geocoded_records[:max_heat_points]
    marker_records = geocoded_records[:max_marker_points]
    max_problem_score = max((int(record["problem_score"]) for record in heat_records), default=0)
    metadata: LahdLayerMetadata = {
        "aggregate_limit": aggregate_limit,
        "heat_point_count": len(heat_records),
        "marker_point_count": len(marker_records),
        "geocoded_property_count": len(geocoded_records),
        "max_problem_score": max_problem_score,
        "investigation_source_url": LAHD_INVESTIGATION_SOURCE_URL,
        "violation_source_url": LAHD_VIOLATION_SOURCE_URL,
        "parcel_source_url": LAHD_PARCEL_QUERY_URL.rsplit("/", 1)[0],
        "data_source": "socrata_lahub_live",
        "generated_at": _generated_timestamp(),
        "artifact_version": LAHD_ARTIFACT_VERSION,
    }

    logger.info(
        f"Built LAHD property heatmap with {len(heat_records)} heat points "
        f"and {len(marker_records)} marker points in {time.time() - started_at:.2f}s."
    )
    return {
        "type": "FeatureCollection",
        "features": [_build_heat_anchor_feature(heat_records, marker_records)] if heat_records else [],
        "metadata": metadata,
    }


def build_lahd_property_heat_geojson() -> GeoJsonDict:
    """Return the preferred LAHD property heatmap payload.

    A local artifact is preferred so map rendering does not depend on live Socrata availability.

    Returns:
        The constructed LAHD property heat GeoJSON.
    """
    local_payload = load_local_lahd_property_heat_geojson()
    if local_payload is not None:
        return local_payload

    logger.warning(
        f"LAHD property heatmap artifact is missing at {LAHD_LOCAL_ARTIFACT_PATH}. "
        "Generate it offline with `uv run build-lahd-property-heatmap`."
    )
    return {"type": "FeatureCollection", "features": []}


def refresh_local_lahd_property_heat_geojson(
    *,
    output_path: Path | None = None,
    aggregate_limit: int = LAHD_DEFAULT_AGGREGATE_LIMIT,
    max_heat_points: int = LAHD_MAX_HEAT_POINTS,
    max_marker_points: int = LAHD_MAX_MARKER_POINTS,
    geocode_cache_path: Path = LAHD_GEOCODE_CACHE_PATH,
) -> Path:
    """Rebuild the LAHD heatmap payload and write it to disk.

    The refresh writes a reusable artifact so normal map requests avoid rebuilding source aggregates.

    Args:
        output_path: Filesystem path where the generated artifact is written.
        aggregate_limit: Maximum number of aggregate records to retrieve.
        max_heat_points: Maximum number of heatmap points to emit.
        max_marker_points: Maximum number of property markers to emit.
        geocode_cache_path: Filesystem path to the persistent geocoding cache.

    Returns:
        The refreshed local LAHD property heat GeoJSON.

    Raises:
        RuntimeError: If the operation cannot be completed.
    """
    payload = _build_live_lahd_property_heat_geojson(
        aggregate_limit=aggregate_limit,
        max_heat_points=max_heat_points,
        max_marker_points=max_marker_points,
        geocode_cache_path=geocode_cache_path,
    )
    if not payload.get("features"):
        raise RuntimeError("Live LAHD property heatmap build returned no features.")
    return write_local_lahd_property_heat_geojson(payload, output_path=output_path)


def refresh_local_lahd_property_lookup(
    *,
    output_path: Path | None = None,
    aggregate_limit: int = LAHD_DEFAULT_LOOKUP_LIMIT,
    geocode_cache_path: Path = LAHD_GEOCODE_CACHE_PATH,
) -> Path:
    """Rebuild the listing-popup LAHD lookup payload and write it to disk.

    Persisting the lookup snapshot keeps popup matching local and consistent between requests.

    Args:
        output_path: Filesystem path where the generated artifact is written.
        aggregate_limit: Maximum number of aggregate records to retrieve.
        geocode_cache_path: Filesystem path to the persistent geocoding cache.

    Returns:
        The refreshed local LAHD property lookup.

    Raises:
        RuntimeError: If the operation cannot be completed.
    """
    payload = _build_live_lahd_property_lookup(
        aggregate_limit=aggregate_limit,
        geocode_cache_path=geocode_cache_path,
    )
    if not payload.get("records"):
        raise RuntimeError("Live LAHD property lookup build returned no records.")
    return write_local_lahd_property_lookup(payload, output_path=output_path)
