import sqlite3
from typing import Any

from flask import Blueprint, Response, abort, jsonify
from loguru import logger

from functions.assessor_parcels import lookup_assessor_ain
from functions.data_paths import LARENTALS_DB_PATH
from functions.lahd import (
    load_lahd_property_record_details,
    is_listing_in_los_angeles_city,
    lahd_records_snapshot_available,
    lookup_lahd_property_for_listing,
    out_of_scope_lahd_listing_lookup_result,
    unavailable_lahd_listing_lookup_result,
)
from functions.rso import lookup_rso_property_for_listing

LEASE_LISTING_DETAIL_SQL = """
  SELECT
    mls_number,
    subtype,
    list_price,
    bedrooms,
    total_bathrooms,
    sqft,
    ppsqft,
    year_built,
    parking_spaces,
    pet_policy,
    terms,
    furnished,
    phone_number,
    security_deposit,
    pet_deposit,
    key_deposit,
    other_deposit,
    full_street_address,
    city,
    latitude,
    longitude,
    listed_date,
    listing_url,
    mls_photo,
    COALESCE(laundry_category, 'Unknown') AS laundry
  FROM lease
  WHERE mls_number = ?
  LIMIT 1
"""

BUY_LISTING_DETAIL_SQL = """
  SELECT
    mls_number,
    subtype,
    list_price,
    bedrooms,
    total_bathrooms,
    sqft,
    ppsqft,
    year_built,
    lot_size,
    garage_spaces,
    hoa_fee,
    hoa_fee_frequency,
    full_street_address,
    city,
    latitude,
    longitude,
    listed_date,
    listing_url,
    mls_photo
  FROM buy
  WHERE mls_number = ?
  LIMIT 1
"""


def build_listing_detail_payload(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Convert a single SQLite row into the popup-detail JSON payload.

    Normalizing at the API boundary keeps popup clients independent from SQLite column naming.

    Args:
        row: SQLite row returned from a page-specific listing detail query.

    Returns:
        Serializable detail payload, or `None` when the listing was not found.
    """
    if row is None:
        return None

    return {key: row[key] for key in row.keys()}


def register_listing_routes(server: Any, db_path: str = str(LARENTALS_DB_PATH)) -> None:
    """Register the detail routes fetched when a map popup opens.

    The map initially carries summary fields only. Loading full rows on demand
    keeps the map payload smaller while still giving popups current details.

    Args:
        server: The Flask server instance (typically `app.server` in Dash).
        db_path: Path to the SQLite database file.

    Returns:
        None.
    """
    bp = Blueprint("listing_api", __name__)

    @bp.get("/api/lease/listing-details/<listing_id>")
    def get_lease_listing_details(listing_id: str) -> Response:
        """Load a rental listing and its city-specific property summaries.

        A missing MLS number returns 404 so the popup can show its fallback
        state. Amenity columns are optional while older databases await their
        next pipeline run. The county assessor match supplies the parcel link
        independently of the LA City housing and rent stabilization lookups.

        Args:
            listing_id: MLS identifier supplied in the route path.

        Returns:
            JSON response containing listing details and enrichment summaries.

        Raises:
            werkzeug.exceptions.HTTPException: If the listing does not exist.
        """
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(LEASE_LISTING_DETAIL_SQL, (listing_id,)).fetchone()
            columns = {column[1] for column in conn.execute("PRAGMA table_info(lease)")}
            amenity_columns = [key for key in ("has_ac", "has_dishwasher") if key in columns]
            amenities = {}
            if row is not None and amenity_columns:
                amenity_row = conn.execute(
                    f"SELECT {', '.join(amenity_columns)} FROM lease WHERE mls_number = ? LIMIT 1",
                    (listing_id,),
                ).fetchone()
                amenities = dict(amenity_row)

        payload = build_listing_detail_payload(row)
        if payload is None:
            abort(404, f"Lease listing not found: {listing_id}")

        payload.update({key: amenities.get(key) for key in ("has_ac", "has_dishwasher")})
        payload["assessor_ain"] = lookup_assessor_ain(
            payload.get("full_street_address"), subtype=payload.get("subtype"),
        )
        payload["lahd_property_summary"] = build_lahd_listing_summary(payload)
        payload["rso_property_summary"] = build_rso_listing_summary(payload)
        return jsonify(payload)

    @bp.get("/api/buy/listing-details/<listing_id>")
    def get_buy_listing_details(listing_id: str) -> Response:
        """Load a sale listing with its county parcel and city housing context.

        Sale popups do not need the rental-only RSO lookup. A missing MLS number
        returns 404 for the popup's fallback state. Optional amenity columns
        remain unknown until an older listing table is refreshed. The county
        parcel lookup also works outside the City of Los Angeles.

        Args:
            listing_id: MLS identifier supplied in the route path.

        Returns:
            JSON response containing listing details and property enrichment.

        Raises:
            werkzeug.exceptions.HTTPException: If the listing does not exist.
        """
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(BUY_LISTING_DETAIL_SQL, (listing_id,)).fetchone()
            columns = {column[1] for column in conn.execute("PRAGMA table_info(buy)")}
            amenity_columns = [key for key in ("has_ac", "has_dishwasher") if key in columns]
            amenities = {}
            if row is not None and amenity_columns:
                amenity_row = conn.execute(
                    f"SELECT {', '.join(amenity_columns)} FROM buy WHERE mls_number = ? LIMIT 1",
                    (listing_id,),
                ).fetchone()
                amenities = dict(amenity_row)

        payload = build_listing_detail_payload(row)
        if payload is None:
            abort(404, f"Buy listing not found: {listing_id}")

        payload.update({key: amenities.get(key) for key in ("has_ac", "has_dishwasher")})
        payload["assessor_ain"] = lookup_assessor_ain(
            payload.get("full_street_address"), subtype=payload.get("subtype"),
        )
        payload["lahd_property_summary"] = build_lahd_listing_summary(payload)
        return jsonify(payload)

    server.register_blueprint(bp)


def build_lahd_listing_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Resolve Housing Department context for a listing popup.

    Resolve the APN from the local address index and read counts from the same
    committed full-dataset snapshot as the records drawer. Missing or truncated
    records are unavailable rather than a misleading partial total.

    Args:
        payload: Listing city, coordinates, and street address from the detail row.

    Returns:
        LAHD lookup result with scope and availability information.
    """
    in_scope = is_listing_in_los_angeles_city(
        city=payload.get("city"),
        latitude=payload.get("latitude"),
        longitude=payload.get("longitude"),
    )
    if in_scope is False:
        return out_of_scope_lahd_listing_lookup_result()

    if not lahd_records_snapshot_available():
        return unavailable_lahd_listing_lookup_result()

    match = lookup_lahd_property_for_listing(
        address=payload.get("full_street_address"),
        latitude=payload.get("latitude"),
        longitude=payload.get("longitude"),
    )
    if not match.get("matched") or not match.get("apn"):
        return match

    try:
        details = load_lahd_property_record_details(str(match["apn"]))
    except Exception as exc:
        logger.warning(f"Failed reading local LAHD summary for APN {match['apn']}: {exc}")
        return unavailable_lahd_listing_lookup_result()

    detail_status = details.get("detail_status") or {}
    truncated = details.get("truncated") or {}
    if detail_status.get("live_records_available") is not True or truncated.get("cases") or truncated.get("violations"):
        return unavailable_lahd_listing_lookup_result()

    summary = details.get("summary") or {}
    documented = int(summary.get("documented_issue_count") or 0)
    unresolved = int(summary.get("unresolved_issue_count") or 0)
    return {
        **match,
        "problem_score": documented + unresolved,
        "documented_issue_count": documented,
        "unresolved_issue_count": unresolved,
        "investigation_case_count": int(summary.get("case_count") or 0),
        "open_case_count": int(summary.get("open_case_count") or 0),
        "violations_cited": int(summary.get("violations_cited") or 0),
        "unresolved_violation_count": int(summary.get("unresolved_violation_count") or 0),
        "latest_case_date": summary.get("latest_case_date"),
    }


def build_rso_listing_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Resolve rent-stabilization context for a rental listing.

    A listing confirmed outside LA City is not eligible for an RSO match.
    Otherwise the address lookup supplies the result, including when city scope
    cannot be determined from the listing alone.

    Args:
        payload: Rental listing city, coordinates, and street address.

    Returns:
        RSO lookup result with a jurisdiction flag.
    """
    in_scope = is_listing_in_los_angeles_city(
        city=payload.get("city"),
        latitude=payload.get("latitude"),
        longitude=payload.get("longitude"),
    )
    if in_scope is False:
        return {"jurisdiction_in_scope": False, "data_available": True, "matched": False}

    summary = lookup_rso_property_for_listing(payload.get("full_street_address"))
    return {**summary, "jurisdiction_in_scope": True}
