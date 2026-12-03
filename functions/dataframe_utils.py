from functions.mls_image_processing_utils import imagekit_transform
from functions.webscraping_utils import (
    agency_circuit_pause_remaining,
    check_expired_listing_bhhs,
    check_expired_listing_rentcast,
    check_expired_listing_theagency,
    extract_agency_subtype,
    fetch_agency_detail,
    fetch_the_agency_data,
    HostCircuitOpen,
    listing_subtype,
    webscrape_bhhs,
)
from functions.listing_pipeline_checkpoint import (
    CheckpointPersistenceError,
    ListingCheckpointStore,
    SUCCESS_STATUSES,
    TERMINAL_SCRAPE_STATUSES,
    address_fingerprint,
    inactive_check_fingerprint,
    listing_input_fingerprint,
    photo_fingerprint,
)
from functions.listing_report_utils import normalize_mls_number
from loguru import logger
from typing import Any, Sequence
from collections.abc import Callable
import json
import os
import pandas as pd
import re
import requests
import time
from urllib.parse import urlsplit


def _format_duration(seconds: float) -> str:
    """Format a duration for compact progress logs.

    Human-readable elapsed time keeps progress logs compact for long-running imports.

    Args:
        seconds: Elapsed duration in seconds.

    Returns:
        The formatted duration text.
    """
    seconds = max(0, round(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def _source_label(sources: set[str]) -> str:
    """Return listing sources in their preferred lookup order.

    Preferred ordering keeps a stable source label when several listing aliases are present.

    Args:
        sources: Source metadata or source labels to combine.

    Returns:
        The source label text.
    """
    return "+".join(
        source for source in ("BHHS", "The Agency") if source in sources
    ) or "none"


def _url_hostname_matches(url: str, expected_domain: str) -> bool:
    """Check the parsed hostname before selecting a listing provider.

    A substring check would also trust lookalike hosts such as
    expected.example.evil.test. Malformed URLs are treated as unmatched.

    Args:
        url: Listing URL to inspect.
        expected_domain: Provider domain, without a URL scheme.

    Returns:
        Whether the host is the provider domain or one of its subdomains.
    """
    try:
        hostname = urlsplit(url).hostname
    except ValueError:
        return False
    if not hostname:
        return False
    normalized_host = hostname.lower().rstrip(".")
    normalized_domain = expected_domain.lower().rstrip(".")
    return (
        normalized_host == normalized_domain
        or normalized_host.endswith(f".{normalized_domain}")
    )


def _ensure_object_columns(
    df: pd.DataFrame,
    columns: Sequence[str],
) -> None:
    """Prepare columns that will receive several kinds of Python values.

    Pandas 3 rejects assignments that do not match a column's inferred dtype.
    These enrichment columns can contain strings, timestamps, and missing
    values, so they deliberately use the flexible object dtype.

    Args:
        df: Dataframe to ensure object columns.
        columns: Column names to read or process.

    Returns:
        None.
    """
    for column in columns:
        if column in df.columns:
            df[column] = df[column].astype("object")
        else:
            df[column] = pd.Series(index=df.index, dtype="object")


def normalize_reported_inactive_flags(series: pd.Series) -> pd.Series:
    """Convert stored inactive-listing flags into nullable pandas booleans.

    SQLite and older pipeline runs may represent the same flag as an integer,
    float, string, or boolean. Missing and unrecognized values are treated as
    false.

    Args:
        series: Reported-inactive flag series to normalize.

    Returns:
        The normalized reported inactive flags.
    """
    truthy_values = {"1", "1.0", "true", "t", "yes", "y"}

    def is_reported(value: object) -> bool:
        """Handle is reported.

        Explicit reported flags are checked before inferred values to preserve source intent.

        Args:
            value: Raw reported-inactive flag from pandas or SQLite.

        Returns:
            Whether the listing is marked as reported inactive.
        """
        try:
            if bool(pd.isna(value)):
                return False
        except (TypeError, ValueError):
            return False
        return str(value).strip().lower() in truthy_values

    return pd.Series(
        (is_reported(value) for value in series),
        index=series.index,
        dtype="boolean",
    )


def _check_listing_inactive_sources(
    *,
    url: str,
    full_street_address: object,
    mls_number: str,
    listing_type: str,
    on_agency_detail: Callable[[dict | None], None] | None = None,
) -> tuple[bool | None, str]:
    """Check a listing through the ordered provider fallback chain.

    Brokerage sources remain first because they carry CRMLS-derived records and
    do not consume a metered API allowance. RentCast is only used when enabled
    and the MLS-backed sources cannot determine a status.
    Forwarding Agency detail objects lets the caller fill missing subtypes
    without issuing another request for the same listing. If the fallbacks
    leave an open Agency circuit as the blocker, wait once and retry the same
    listing. A failed recovery stops staging so a later run can resume from
    completed checkpoints.

    Args:
        url: Saved public listing URL, if one is available.
        full_street_address: Property address used by address-based fallbacks.
        mls_number: MLS identifier whose current status is being checked.
        listing_type: Listing category, either ``buy`` or ``lease``.
        on_agency_detail: Consumer of Agency objects, or None for a missing active record.

    Returns:
        The nullable inactive flag and a label describing the checked sources.

    Raises:
        HostCircuitOpen: The Agency circuit reopened before status could be resolved.
    """
    checked: list[str] = []
    result: bool | None = None
    agency_blocked = False
    agency_options = {"on_detail": on_agency_detail} if on_agency_detail is not None else {}

    if _url_hostname_matches(url, "bhhscalifornia.com"):
        checked.append("BHHS")
        result = check_expired_listing_bhhs(url, mls_number)
    if result is None:
        checked.append("The Agency")
        try:
            result = check_expired_listing_theagency(url, mls_number, **agency_options)
        except HostCircuitOpen:
            agency_blocked = True

    if result is None and os.getenv("RENTCAST_API_KEY"):
        checked.append("RentCast")
        address = full_street_address if isinstance(full_street_address, str) else ""
        result = check_expired_listing_rentcast(
            address,
            mls_number,
            listing_type,
        )

    if result is None and agency_blocked:
        pause = agency_circuit_pause_remaining()
        logger.warning(
            f"[{listing_type}] Agency status checks paused for "
            f"{_format_duration(pause)}; retrying MLS {mls_number} after cooldown."
        )
        time.sleep(pause)
        checked.append("The Agency retry")
        try:
            result = check_expired_listing_theagency(url, mls_number, **agency_options)
        except HostCircuitOpen as error:
            raise HostCircuitOpen(
                f"[{listing_type}] Agency status checks still unavailable after "
                f"cooldown for MLS {mls_number}; resume from the listing checkpoint."
            ) from error

    return result, "→".join(checked) or "none"


def remove_inactive_listings(
    df: pd.DataFrame,
    table_name: str,
    *,
    checkpoint_store: ListingCheckpointStore | None = None,
    source_file_hash: str = "ad-hoc",
) -> pd.DataFrame:
    """Remove listings that have expired or been sold from the DataFrame.

    Completed provider checks are checkpointed one listing at a time. A result
    is reusable only while both the source-file revision and listing URL match,
    which makes an interrupted run resumable without making future weekly
    refreshes stale. ImageKit cleanup runs after the listing tables are
    published, so an interrupted pipeline cannot delete a photo still used by
    the database.
    Missing subtypes are recovered from the same Agency status responses and
    checkpointed, so older inventory can be backfilled without duplicate HTTP
    requests. Cached status checks also restore any saved subtype. Unknown
    statuses are retained and counted separately from confirmed active rows.

    Args:
        df: Dataframe to remove inactive listings.
        table_name: SQLite table to inspect or modify.
        checkpoint_store: Optional checkpoint store used to resume prior processing.
        source_file_hash: Fingerprint identifying the source listing file.

    Returns:
        Listings without a confirmed inactive status.

    Raises:
        HostCircuitOpen: Cleanup could not resume after the Agency cooldown.
    """
    to_delete = []
    unknown_count = 0
    total_rows = len(df)
    started_at = time.monotonic()
    if "subtype" in df.columns:
        df["subtype"] = df["subtype"].astype(object)
    logger.info(
        f"Checking {total_rows} {table_name} listings for inactive status "
        "(MLS-backed sources with optional RentCast fallback)."
    )

    for position, row in enumerate(df.itertuples(), start=1):
        raw = getattr(row, 'listing_url', '')
        # guard against NaN, floats, etc.
        if pd.isna(raw) or not isinstance(raw, str):
            url = ""
        else:
            url = raw
        mls = getattr(row, 'mls_number', '')

        provider = "none"
        inactive = False
        cached = False
        check_result: bool | None = None
        check_hash = inactive_check_fingerprint(
            url,
            source_file_hash=source_file_hash,
        )
        record = checkpoint_store.get(mls) if checkpoint_store else None
        needs_subtype = "subtype" in df.columns and not listing_subtype(getattr(row, "subtype", None))
        agency_details: list[dict | None] = []
        subtype = None
        cached_result = record.get("inactive_check_is_inactive") if record else None
        cached = bool(
            record
            and record.get("inactive_check_input_hash") == check_hash
            and record.get("inactive_check_status") == "success"
            and cached_result is not None
        )
        if cached:
            inactive = bool(cached_result)
            check_result = inactive
            provider = str(record.get("inactive_check_provider") or "unknown")
            if needs_subtype:
                subtype = listing_subtype(record.get("scraped_subtype"))
        else:
            check_result, provider = _check_listing_inactive_sources(
                url=url,
                full_street_address=getattr(row, "full_street_address", ""),
                mls_number=mls,
                listing_type=table_name,
                on_agency_detail=agency_details.append if needs_subtype else None,
            )
            subtype = next((
                cleaned for payload in agency_details
                if payload is not None and (cleaned := extract_agency_subtype(payload))
            ), None)
            checkpoint_fields: dict[str, Any] = {}
            if agency_details:
                checkpoint_fields.update(
                    scraped_subtype=subtype,
                    subtype_lookup_status=(
                        "success" if subtype else "not_found"
                        if any(payload is not None for payload in agency_details) else "unavailable"
                    ),
                )
            # ``None`` means no provider could determine status. Leave it
            # uncached so a later run or newly configured fallback retries it.
            if check_result is not None:
                inactive = bool(check_result)
                checkpoint_fields.update(
                    inactive_check_input_hash=check_hash,
                    inactive_check_status="success",
                    inactive_check_provider=provider,
                    inactive_check_is_inactive=inactive,
                )
            if checkpoint_store and checkpoint_fields:
                checkpoint_store.checkpoint(mls, **checkpoint_fields)

        if needs_subtype and subtype:
            df.at[row.Index, "subtype"] = subtype

        if inactive:
            to_delete.append(mls)
        if check_result is None:
            unknown_count += 1

        elapsed = time.monotonic() - started_at
        remaining = elapsed / position * (total_rows - position)
        result = (
            "removed"
            if inactive
            else "kept"
            if check_result is False
            else "kept (status unknown)"
        )
        checked = "checkpoint" if cached else provider
        logger.info(
            f"[{table_name} inactive-check {position}/{total_rows} "
            f"({position / total_rows:.1%})] MLS {mls}: result={result}, "
            f"checked={checked}; elapsed={_format_duration(elapsed)}, "
            f"ETA={_format_duration(remaining)}."
        )

    df_clean = df[~df['mls_number'].isin(to_delete)].reset_index(drop=True)
    logger.info(
        f"Finished checking {total_rows} {table_name} listings in "
        f"{_format_duration(time.monotonic() - started_at)}; "
        f"removed {len(to_delete)} inactive listings, "
        f"confirmed {total_rows - len(to_delete) - unknown_count} active, "
        f"kept {unknown_count} with unknown status."
    )
    return df_clean

def update_dataframe_with_listing_data(
    df: pd.DataFrame,
    imagekit_instance: Any,
    *,
    listing_type: str = "lease",
    checkpoint_store: ListingCheckpointStore | None = None,
    source_file_hash: str = "ad-hoc",
) -> pd.DataFrame:
    """Update listing fields from The Agency, with BHHS as a fallback.

    Reuse checkpointed scrape and image results when their inputs still match.
    BHHS fills fields The Agency did not supply, avoiding repeat requests and
    image uploads for listings already processed. Missing subtypes use explicit
    provider types while source subtypes remain authoritative. Checkpointed
    subtype and amenity attempts avoid repeat lookups when nothing was found.
    Labeled AC/dishwasher statuses stay unknown when a provider omits them.

    Parameters:
    df (pd.DataFrame): The DataFrame to update.
    imagekit_instance: The ImageKit instance for image transformations.
    listing_type: Listing market, either ``buy`` or ``lease``.
    checkpoint_store: Optional store used to resume prior enrichment work.
    source_file_hash: Fingerprint identifying the source listing file.

    Returns:
    pd.DataFrame: The updated DataFrame.

    Raises:
        ValueError: If the operation cannot be completed.
    """
    if listing_type not in {"buy", "lease"}:
        raise ValueError(f"Unsupported listing type: {listing_type!r}")

    if "subtype" in df.columns:
        df["subtype"] = df["subtype"].astype(object)

    total_rows = len(df)
    started_at = time.monotonic()
    logger.info(
        f"Enriching {total_rows} {listing_type} listings "
        "(The Agency primary; BHHS fills missing fields)."
    )

    _ensure_object_columns(
        df,
        (
            "has_ac",
            "has_dishwasher",
            "listed_date",
            "listing_url",
            "source_photo_url",
            "mls_photo",
            "listing_input_hash",
            "scrape_status",
            "image_status",
            "image_source_hash",
        ),
    )

    def usable(value: Any) -> bool:
        """Handle usable.

        The helper filters blank and null-like cells before selecting fallback columns.

        Args:
            value: Candidate enrichment field to check for meaningful content.

        Returns:
            Whether the value is present and usable.
        """
        if value is None or value is pd.NA:
            return False
        try:
            return not bool(pd.isna(value))
        except (TypeError, ValueError):
            return True

    def first_usable(*values: Any) -> Any:
        """Handle first usable.

        Returning the first populated alias preserves source priority without leaking missing markers.

        Args:
            *values: Candidate values ordered by preference.

        Returns:
            The first present, non-placeholder input, or ``None`` if none qualify.
        """
        return next((value for value in values if usable(value)), None)

    for position, row_index in enumerate(df.index, start=1):
        row = df.loc[row_index]
        mls_number = normalize_mls_number(row["mls_number"])
        input_hash = listing_input_fingerprint(
            row,
            source_file_hash=source_file_hash,
        )
        record = checkpoint_store.get(mls_number) if checkpoint_store else None
        needs_subtype = "subtype" in df.columns and (
            not usable(row.get("subtype"))
            or str(row.get("subtype")).strip().lower() in {"", "unknown", "none", "null", "nan", "n/a"}
        )
        scraped_subtype = None

        scrape_was_cached = bool(
            record
            and record.get("listing_input_hash") == input_hash
            and record.get("scrape_status") in TERMINAL_SCRAPE_STATUSES
            and (not needs_subtype or record.get("subtype_lookup_status") in {"success", "not_found", "unavailable"})
            and record.get("amenity_lookup_status")
        )

        try:
            if scrape_was_cached:
                amenities = {key: record.get(key) for key in ("has_ac", "has_dishwasher")}
                scraped_subtype = record.get("scraped_subtype")
                listed_date = record.get("listed_date")
                listing_url = record.get("listing_url")
                source_photo_url = record.get("source_photo_url")
                scrape_status = "cached"
                scrape_error = None
                checked_sources = "checkpoint"
                selected_sources: set[str] = set()
            else:
                agency_data = fetch_the_agency_data(
                    mls_number,
                    row_index=position - 1,
                    total_rows=total_rows,
                )
                scraped_subtype = listing_subtype(agency_data[3]) if len(agency_data) > 3 else None
                amenities = agency_data[4] if len(agency_data) > 4 else {}
                bhhs_data = (None, None, None)
                bhhs_was_checked = not all(usable(value) for value in agency_data[:3]) or (needs_subtype and not scraped_subtype)
                if bhhs_was_checked:
                    listing_path = "for-sale" if listing_type == "buy" else "for-lease"
                    bhhs_data = webscrape_bhhs(
                        url=f"https://www.bhhscalifornia.com/{listing_path}/{mls_number}-t_q;/",
                        row_index=position - 1,
                        mls_number=mls_number,
                        total_rows=total_rows,
                    )

                if not scraped_subtype and len(bhhs_data) > 3:
                    scraped_subtype = listing_subtype(bhhs_data[3])

                fallback_amenities = bhhs_data[4] if len(bhhs_data) > 4 else {}
                amenities = {key: first_usable(amenities.get(key), fallback_amenities.get(key)) for key in ("has_ac", "has_dishwasher")}

                # Photo and URL positions differ between provider tuples.
                listed_date = first_usable(agency_data[0], bhhs_data[0])
                source_photo_url = first_usable(agency_data[2], bhhs_data[1])
                listing_url = first_usable(agency_data[1], bhhs_data[2])
                selected_sources = set()
                for agency_value, bhhs_value in (
                    (agency_data[0], bhhs_data[0]),
                    (agency_data[2], bhhs_data[1]),
                    (agency_data[1], bhhs_data[2]),
                ):
                    if usable(agency_value):
                        selected_sources.add("The Agency")
                    elif usable(bhhs_value):
                        selected_sources.add("BHHS")
                checked_sources = (
                    "The Agency→BHHS" if bhhs_was_checked else "The Agency"
                )
                scrape_status = (
                    "success"
                    if any(
                        usable(value)
                        for value in (listed_date, listing_url, source_photo_url)
                    )
                    else "not_found"
                )
                scrape_error = None

            source_photo_hash = photo_fingerprint(source_photo_url)
            reusable_image = bool(
                source_photo_hash
                and record
                and record.get("image_source_hash") == source_photo_hash
                and record.get("image_status") in SUCCESS_STATUSES
                and usable(record.get("mls_photo"))
            )

            if reusable_image:
                mls_photo = record.get("mls_photo")
                image_status = "cached"
                image_error = None
            elif source_photo_hash:
                mls_photo = imagekit_transform(
                    source_photo_url,
                    mls_number,
                    imagekit_instance=imagekit_instance,
                    folder=f"/listings/{listing_type}",
                )
                image_status = "success" if usable(mls_photo) else "failed"
                image_error = None if usable(mls_photo) else "ImageKit upload failed"
            else:
                mls_photo = None
                image_status = "not_found"
                image_error = None

            if needs_subtype and scraped_subtype:
                df.at[row_index, "subtype"] = scraped_subtype
            for key, status in amenities.items():
                df.at[row_index, key] = row.get(key) if row.get(key) in {"Yes", "No"} else status
            df.at[row_index, "listed_date"] = listed_date
            df.at[row_index, "listing_url"] = listing_url
            df.at[row_index, "source_photo_url"] = source_photo_url
            df.at[row_index, "mls_photo"] = mls_photo
            df.at[row_index, "listing_input_hash"] = input_hash
            df.at[row_index, "scrape_status"] = scrape_status
            df.at[row_index, "image_status"] = image_status
            df.at[row_index, "image_source_hash"] = source_photo_hash

            if checkpoint_store and (
                not scrape_was_cached or not reusable_image
            ):
                checkpoint_store.checkpoint(
                    mls_number,
                    listing_input_hash=input_hash,
                    scrape_status=(
                        record.get("scrape_status")
                        if scrape_was_cached and record
                        else scrape_status
                    ),
                    scrape_error=scrape_error,
                    has_ac=amenities.get("has_ac"),
                    has_dishwasher=amenities.get("has_dishwasher"),
                    amenity_lookup_status="checked",
                    scraped_subtype=scraped_subtype,
                    subtype_lookup_status=(
                        record.get("subtype_lookup_status") if scrape_was_cached
                        else "success" if scraped_subtype else "not_found"
                    ),
                    listed_date=listed_date,
                    listing_url=listing_url,
                    source_photo_url=source_photo_url,
                    image_status=(
                        record.get("image_status")
                        if reusable_image and record
                        else image_status
                    ),
                    image_error=image_error,
                    image_source_hash=source_photo_hash,
                    mls_photo=mls_photo,
                )

            populated_fields = sum(
                usable(value)
                for value in (listed_date, listing_url, source_photo_url)
            )
            elapsed = time.monotonic() - started_at
            remaining = (
                elapsed / position * (total_rows - position)
                if position and total_rows
                else 0
            )
            source = (
                "checkpoint"
                if scrape_was_cached
                else _source_label(selected_sources)
            )
            image_result = {
                "success": "uploaded",
                "cached": "cached",
                "not_found": "no source photo",
                "failed": "failed",
            }.get(image_status, image_status)
            logger.info(
                f"[{listing_type} {position}/{total_rows} "
                f"({position / total_rows:.1%})] MLS {mls_number}: "
                f"listing={scrape_status} ({populated_fields}/3 fields), "
                f"source={source}, checked={checked_sources}, "
                f"image={image_result}; elapsed={_format_duration(elapsed)}, "
                f"ETA={_format_duration(remaining)}."
            )
        except CheckpointPersistenceError:
            raise
        except Exception as error:
            elapsed = time.monotonic() - started_at
            remaining = (
                elapsed / position * (total_rows - position)
                if position and total_rows
                else 0
            )
            logger.error(
                f"[{listing_type} {position}/{total_rows} "
                f"({position / total_rows:.1%})] MLS {mls_number}: failed: "
                f"{error}; elapsed={_format_duration(elapsed)}, "
                f"ETA={_format_duration(remaining)}."
            )
            df.at[row_index, "listing_input_hash"] = input_hash
            df.at[row_index, "scrape_status"] = "failed"
            df.at[row_index, "image_status"] = "failed"
            if checkpoint_store:
                checkpoint_store.checkpoint(
                    mls_number,
                    listing_input_hash=input_hash,
                    scrape_status="failed",
                    scrape_error=str(error),
                    image_status="failed",
                    image_error=str(error),
                )
    logger.info(
        f"Finished enriching {total_rows} {listing_type} listings in "
        f"{_format_duration(time.monotonic() - started_at)}."
    )
    return df


def update_missing_listing_subtypes(
    df: pd.DataFrame,
    *,
    checkpoint_store: ListingCheckpointStore,
) -> pd.DataFrame:
    """Fill Unknown types after older listings have been merged into a run.

    Normal detail enrichment only sees the incoming source rows. This pass
    reaches older retained listings using subtype-only Agency requests, with
    no image or geocoding work. Reuse successful types and completed no-type
    lookups from the normal enrichment checkpoint, avoiding a second request
    for incoming rows. Failed requests stay retryable; an open host circuit
    leaves remaining rows untouched so the pipeline can finish.

    Args:
        df: Combined listing inventory, updated in place only where type is missing.
        checkpoint_store: Market-specific store shared with detail enrichment.

    Returns:
        The same dataframe with recovered subtypes applied.
    """
    if "subtype" not in df.columns:
        return df
    df["subtype"] = df["subtype"].astype(object)
    pending = df.index[df["subtype"].apply(listing_subtype).isna()]
    logger.info(f"Checking {len(pending)} missing listing subtypes after merging inventory.")
    for index in pending:
        mls = normalize_mls_number(df.at[index, "mls_number"])
        record = checkpoint_store.get(mls) or {}
        subtype = listing_subtype(record.get("scraped_subtype"))
        if record.get("subtype_lookup_status") not in {"success", "not_found", "unavailable"}:
            try:
                raw_url = df.loc[index].get("listing_url")
                url = raw_url if isinstance(raw_url, str) else None
                subtype = extract_agency_subtype(fetch_agency_detail(mls, url))
                status = "success" if subtype else "not_found"
            except HostCircuitOpen:
                logger.warning("Stopping subtype backfill while the Agency host circuit is open.")
                break
            except (requests.RequestException, ValueError) as exc:
                code = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
                status = "unavailable" if code in {404, 410} else "failed"
                subtype = None
                logger.warning(f"Subtype lookup for MLS {mls}: {exc}")
            checkpoint_store.checkpoint(
                mls,
                scraped_subtype=subtype,
                subtype_lookup_status=status,
            )
        if subtype:
            df.at[index, "subtype"] = subtype
    return df


def merge_listing_dataframes(
    new_df: pd.DataFrame,
    old_df: pd.DataFrame,
) -> pd.DataFrame:
    """Merge listing refreshes per column while preserving trusted old enrichment.

    Source columns prefer non-null incoming values. Enrichment values only win
    when their stage succeeded; otherwise legacy values fill the gaps. Changed
    addresses invalidate legacy coordinates, and a changed upstream photo
    invalidates the legacy ImageKit URL when its replacement failed.
    Missing or Unknown incoming subtypes retain a known stored subtype so a
    later source refresh cannot undo a subtype-only backfill.

    Args:
        new_df: Dataframe to merge listing dataframes.
        old_df: Dataframe to merge listing dataframes.

    Returns:
        The merged listing dataframes dataframe.
    """
    if old_df.empty:
        return new_df.drop_duplicates(subset=["mls_number"], keep="last").copy()
    if new_df.empty:
        return old_df.drop_duplicates(subset=["mls_number"], keep="last").copy()

    new = new_df.copy()
    old = old_df.copy()
    new["_merge_mls"] = new["mls_number"].apply(normalize_mls_number)
    old["_merge_mls"] = old["mls_number"].apply(normalize_mls_number)
    new = new.drop_duplicates("_merge_mls", keep="last").set_index("_merge_mls")
    old = old.drop_duplicates("_merge_mls", keep="last").set_index("_merge_mls")

    enrichment_policies = {
        "scrape_status": ("listed_date", "listing_url", "source_photo_url"),
        "image_status": ("mls_photo",),
        "geocode_status": ("latitude", "longitude"),
    }
    for status_column, protected_columns in enrichment_policies.items():
        if status_column not in new.columns:
            continue
        failed_or_incomplete = (
            new[status_column].notna()
            & ~new[status_column].isin(SUCCESS_STATUSES)
        )
        for column in protected_columns:
            if column in new.columns:
                new.loc[failed_or_incomplete, column] = pd.NA

    combined = new.combine_first(old)
    overlap = new.index.intersection(old.index)

    if "subtype" in new.columns and "subtype" in old.columns:
        for index in overlap:
            if not listing_subtype(new.at[index, "subtype"]) and listing_subtype(old.at[index, "subtype"]):
                combined.at[index, "subtype"] = old.at[index, "subtype"]

    if len(overlap) > 0 and "geocode_status" in new.columns:
        new_derived_address_hash = new.get(
            "full_street_address",
            pd.Series(index=new.index, dtype="str"),
        ).apply(address_fingerprint)
        new_address_hash = (
            new["geocode_address_hash"].combine_first(new_derived_address_hash)
            if "geocode_address_hash" in new.columns
            else new_derived_address_hash
        )
        old_derived_address_hash = old.get(
            "full_street_address",
            pd.Series(index=old.index, dtype="str"),
        ).apply(address_fingerprint)
        old_address_hash = (
            old["geocode_address_hash"].combine_first(old_derived_address_hash)
            if "geocode_address_hash" in old.columns
            else old_derived_address_hash
        )
        address_changed = (
            new_address_hash.loc[overlap].notna()
            & old_address_hash.loc[overlap].notna()
            & (new_address_hash.loc[overlap] != old_address_hash.loc[overlap])
        )
        geocode_succeeded = new.loc[overlap, "geocode_status"].isin(
            SUCCESS_STATUSES
        )
        old_latitude = pd.to_numeric(
            old.get(
                "latitude",
                pd.Series(index=old.index, dtype="float64"),
            ).loc[overlap],
            errors="coerce",
        )
        old_longitude = pd.to_numeric(
            old.get(
                "longitude",
                pd.Series(index=old.index, dtype="float64"),
            ).loc[overlap],
            errors="coerce",
        )
        old_coordinates_usable = (
            old_latitude.between(-90, 35.393528, inclusive="both")
            & old_longitude.between(-180, 180, inclusive="both")
        )
        invalidate_coordinates = (
            address_changed | ~old_coordinates_usable
        ) & ~geocode_succeeded
        invalid_coordinate_indexes = invalidate_coordinates[
            invalidate_coordinates
        ].index
        for column in ("latitude", "longitude"):
            if column in combined.columns:
                combined.loc[invalid_coordinate_indexes, column] = pd.NA

    if (
        len(overlap) > 0
        and "image_status" in new.columns
        and "image_source_hash" in new.columns
        and "image_source_hash" in old.columns
    ):
        new_photo_hash = new.loc[overlap, "image_source_hash"]
        old_photo_hash = old.loc[overlap, "image_source_hash"]
        photo_changed = (
            new_photo_hash.notna()
            & old_photo_hash.notna()
            & (new_photo_hash != old_photo_hash)
        )
        image_succeeded = new.loc[overlap, "image_status"].isin(SUCCESS_STATUSES)
        invalidate_image = photo_changed & ~image_succeeded
        invalid_image_indexes = invalidate_image[invalidate_image].index
        if "mls_photo" in combined.columns:
            combined.loc[invalid_image_indexes, "mls_photo"] = pd.NA

    return combined.reset_index(drop=True)


def reconstruct_missing_address_components(df: pd.DataFrame) -> pd.DataFrame:
    """Restore address components from ``full_street_address`` when possible.

    Merging current listings with SQLite data can leave ZIP and street-number
    columns with a numeric dtype. Cast the destination columns to object before
    assigning extracted text so pandas does not reject valid string values.

    Args:
        df: Dataframe to reconstruct missing address components.

    Returns:
        The reconstruct missing address components dataframe.
    """
    result = df.copy()
    required_columns = ("street_address", "city", "zip_code", "street_number")
    for column in required_columns:
        if column not in result.columns:
            result[column] = pd.NA

    missing_street = (
        result["street_address"].isna()
        & result["full_street_address"].notna()
    )
    if not missing_street.any():
        return result

    reconstructed = result.loc[
        missing_street, "full_street_address"
    ].astype("string").str.extract(
        r"^(?P<street_address>.*?), (?P<city>.*?) (?P<zip_code>\d{5})$"
    )
    reconstructed["street_number"] = reconstructed[
        "street_address"
    ].str.extract(r"^(?P<street_number>\d+)")

    for column in required_columns:
        valid_indexes = reconstructed.index[reconstructed[column].notna()]
        if valid_indexes.empty:
            continue
        result[column] = result[column].astype("object")
        result.loc[valid_indexes, column] = reconstructed.loc[
            valid_indexes, column
        ].astype("object")

    return result


def categorize_laundry_features(feature: object) -> str:
    """Map raw laundry text or values to the application's laundry category.

    Collapsing provider wording gives page filters a stable set of laundry categories.

    Args:
        feature: GeoJSON feature being inspected or rendered.

    Returns:
        The categorize laundry features text.
    """
    # If it's NaN, treat as unknown
    if pd.isna(feature):
        return 'Unknown'

    # Convert to string, lowercase, and strip whitespace
    feature_str = str(feature).lower().strip()

    # If it's empty or literally 'unknown', just call it 'Unknown'
    if feature_str in ['', 'unknown']:
        return 'Unknown'

    # Split on commas
    tokens = [token.strip() for token in feature_str.split(',')]

    has_any = lambda keywords: any(any_kw in t for t in tokens for any_kw in keywords)

    if has_any(['in closet', 'in kitchen', 'in garage', 'inside', 'individual room']):
        return 'In Unit'
    elif has_any(['community laundry', 'common area', 'shared']):
        return 'Shared'
    elif has_any(['hookup', 'electric dryer hookup', 'gas dryer hookup', 'washer hookup']):
        return 'Hookups'
    elif has_any(['dryer included', 'dryer', 'washer included', 'washer']):
        return 'Included Appliances'
    elif has_any(['outside', 'upper level', 'in carport']):
        return 'Location Specific'
    elif feature_str == 'none':
        return 'None'
    else:
        return 'Other'

def flatten_subtype_column(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten the 'subtype' column in-place by mapping attached/detached abbreviations
    (e.g. 'SFR/A', 'SFR/D', 'CONDO/A', etc.) to a simplified label
    (e.g. 'Single Family', 'Condominium', etc.).

    :param df: A pandas DataFrame with a column named 'subtype'.
    :return: The same DataFrame (df) with its 'subtype' column flattened.

    Args:
        df: Dataframe to flatten subtype column.

    Returns:
        The flatten subtype column dataframe.
    """

    # Create a mapping from various raw subtype strings → flattened label
    subtype_map = {
        "Apartment": "Apartment",
        "APT": "Apartment",
        "APT/A": "Apartment",
        "APT/D": "Apartment",
        "Co-Ownership": "Co-Ownership",
        "CONDO": "Condominium",
        "CONDO/A": "Condominium",
        "CONDO/D": "Condominium",
        "Condominium": "Condominium",
        "DPLX": "Duplex",
        "DPLX/A": "Duplex",
        "DPLX/D": "Duplex",
        "Loft": "Loft",
        "MH": "Manufactured Home",
        "Own Your Own": "Own Your Own",
        "OwnYourOwn": "Own Your Own",
        "OYO": "Own Your Own",
        "OYO/A": "Own Your Own",
        "OYO/D": "Own Your Own",
        "QUAD": "Quadruplex",
        "QUAD/A": "Quadruplex",
        "QUAD/D": "Quadruplex",
        "SFR": "Single Family Residence",
        "SFR/A": "Single Family Residence",
        "SFR/D": "Single Family Residence",
        "Single Family Residence": "Single Family Residence",
        "Stock Cooperative": "Stock Cooperative",
        "Townhouse": "Townhouse",
        "TPLX": "Triplex",
        "TPLX/A": "Triplex",
        "TPLX/D": "Triplex",
        "TWNHS": "Townhouse",
        "TWNHS/A": "Townhouse",
        "TWNHS/D": "Townhouse",
    }

    # Apply the subtype_map only to known subtypes
    df['subtype'] = df['subtype'].apply(lambda x: subtype_map.get(x, x) if pd.notnull(x) and x != '' else 'Unknown')

    return df

def refresh_invalid_mls_photos(
    input_geojson_path: str,
    output_geojson_path: str,
    imagekit_instance: Any,
) -> None:
    """Loads a GeoJSON file as JSON, checks if the 'mls_photo' URL for each feature is valid,
    regenerates data for features with invalid photos using update_dataframe_with_listing_data,
    and writes out the updated GeoJSON.

    Args:
        input_geojson_path: Filesystem path for the input geojson.
        output_geojson_path: Filesystem path for the output geojson.
        imagekit_instance: Configured ImageKit client used for image operations.

    Returns:
        None.
    """
    try:
        with open(input_geojson_path, 'r') as f:
            geojson = json.load(f)
    except Exception as e:
        logger.error(f"Error loading GeoJSON from {input_geojson_path}: {e}")
        return

    features = geojson.get('features', [])
    if not features:
        logger.warning(f"No features found in {input_geojson_path}")
    # build a DataFrame of properties so we can call the existing update logic
    props_df = pd.json_normalize([feat.get('properties', {}) for feat in features])
    # retain the original indices so we can map back
    props_df.index = range(len(features))

    for idx, row in props_df.iterrows():
        photo_url = row.get('mls_photo')
        if not photo_url or pd.isna(photo_url):
            continue
        try:
            resp = requests.head(photo_url, timeout=5)
            if resp.status_code != 200:
                logger.info(f"Photo invalid for feature {idx}, regenerating.")
                single = row.to_frame().T.copy()
                updated = update_dataframe_with_listing_data(single, imagekit_instance)
                props_df.loc[idx, updated.columns] = updated.iloc[0].to_dict()
        except requests.RequestException:
            logger.info(f"Request error on photo for feature {idx}, regenerating.")
            single = row.to_frame().T.copy()
            updated = update_dataframe_with_listing_data(single, imagekit_instance)
            props_df.loc[idx, updated.columns] = updated.iloc[0].to_dict()

    # write properties back into geojson structure
    for i, feat in enumerate(features):
        feat['properties'] = props_df.iloc[i].to_dict()

    try:
        with open(output_geojson_path, 'w') as f:
            json.dump(geojson, f)
        logger.info(f"Saved the updated GeoJSON to {output_geojson_path}.")
    except Exception as e:
        logger.error(f"Error saving updated GeoJSON to {output_geojson_path}: {e}")

def reduce_geojson_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Drops specified columns from a DataFrame.

    The following columns will be dropped if they exist in the DataFrame:
      - latitude
      - longitude
      - la county homes 1-13-25
      - street_name
      - Full Bathrooms
      - Half Bathrooms
      - Three Quarter Bathrooms
      - short_address
      - zip_code
      - city
      - street_number
      - street_address

    Args:
        df (pd.DataFrame): The input DataFrame.

    Returns:
        pd.DataFrame: A new DataFrame with the specified columns removed.
    """
    cols_to_drop = [
        'latitude',
        'longitude',
        'la county homes 1-13-25',
        'street_name',
        'Full Bathrooms',
        'Half Bathrooms',
        'Three Quarter Bathrooms',
        'short_address',
        'zip_code',
        'city',
        'street_number',
        'street_address'
    ]
    # Drop only the columns that exist in the GeoDataFrame
    existing_cols = [col for col in cols_to_drop if col in df.columns]
    reduced_gdf = df.drop(columns=existing_cols)
    return reduced_gdf


def remove_trailing_zero(df: pd.DataFrame) -> pd.DataFrame:
    """Remove trailing '.0' from all columns except hoa_fee and space_rent in the given DataFrame. Convert to string if necessary.

    CSV numeric coercion can append `.0` to identifiers and labels, but deposit fields keep meaningful decimal values.

    Args:
        df: Dataframe to remove trailing zero.

    Returns:
        The updated trailing zero dataframe.
    """
    for col in df.columns:
        if col not in ['hoa_fee', 'space_rent']:
            if pd.api.types.is_object_dtype(df[col].dtype):
                df[col] = df[col].apply(
                    lambda x: re.sub(r"\.0$", "", x) if isinstance(x, str) else x
                )
            elif pd.api.types.is_string_dtype(df[col].dtype):
                df[col] = df[col].str.replace(r"\.0$", "", regex=True)
            elif pd.api.types.is_numeric_dtype(df[col]):
                df[col] = (
                    df[col]
                    .astype("string")
                    .str.replace(r"\.0$", "", regex=True)
                )
    return df
