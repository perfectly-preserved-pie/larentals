from __future__ import annotations

from io import BytesIO, StringIO
from pathlib import Path
import re
import sqlite3
from unittest.mock import Mock

import pandas as pd
import pytest
from loguru import logger

from functions import dataframe_utils as frames
from functions import webscraping_utils as scraping
from functions.dataframe_utils import (
    merge_listing_dataframes,
    normalize_reported_inactive_flags,
    reconstruct_missing_address_components,
    remove_inactive_listings,
    remove_trailing_zero,
    update_dataframe_with_listing_data,
)
from functions.geocoding_utils import (
    _google_result_matches_address,
    _google_result_rejection_reason,
    _google_verified_zip_correction,
    _census_suffix_candidates,
    return_coordinates,
    fill_missing_location_fields_with_checkpoint,
    re_geocode_above_lat_threshold,
    update_dataframe_with_geocoding,
)
from functions.listing_location_overrides import apply_reviewed_location_overrides
from functions.normalization_utils import normalize_repeated_unit_prefix
from functions.listing_pipeline_checkpoint import (
    ListingCheckpointStore,
    address_fingerprint,
    photo_fingerprint,
)


@pytest.mark.parametrize("recovered", [True, False])
def test_inactive_cleanup_retries_listing_after_agency_cooldown(
    monkeypatch: pytest.MonkeyPatch, recovered: bool
) -> None:
    """Retry the same listing after the shared Agency cooldown.

    A second circuit failure must stop cleanup before it can skip the listing.

    Args:
        monkeypatch: Fixture that replaces the real Agency request and clock.
        recovered: Whether the Agency request succeeds on retry.

    Returns:
        None.
    """
    blocked = scraping.HostCircuitOpen("paused")
    response = Mock(status_code=200)
    response.json.return_value = {"Status": "Leased"}
    agency = Mock(side_effect=[blocked, response if recovered else blocked])
    pause = Mock(return_value=900.0)
    clock = Mock(wraps=frames.time)
    clock.sleep = Mock()
    monkeypatch.setattr(frames, "time", clock)
    monkeypatch.setattr(frames, "agency_circuit_pause_remaining", pause)
    monkeypatch.setattr(scraping, "get_with_backoff", agency)
    monkeypatch.delenv("RENTCAST_API_KEY", raising=False)
    source = pd.DataFrame({"mls_number": ["MLS-1"], "listing_url": [""]})

    if recovered:
        assert remove_inactive_listings(source, "lease").empty
    else:
        with pytest.raises(scraping.HostCircuitOpen, match="still unavailable"):
            remove_inactive_listings(source, "lease")

    clock.sleep.assert_called_once_with(900.0)
    first_call, retry_call = agency.call_args_list
    assert first_call == retry_call
    assert first_call.args[0].endswith("/detail/clr/MLS-1")


class RecordingS3Client:
    def __init__(self) -> None:
        """Initialize the instance.

        The fake checkpoint store starts with isolated state for each test instance.

        Returns:
            None.
        """
        self.objects: dict[tuple[str, str], bytes] = {}
        self.put_count = 0

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: BytesIO,
        **kwargs: object,
    ) -> dict[str, object]:
        """Handle put object.

        The fake remote write captures a database snapshot so upload integrity can be checked.

        Args:
            Bucket: S3 bucket receiving or containing the object.
            Key: S3 object key identifying the uploaded or requested object.
            Body: Binary object body uploaded to S3.
            **kwargs: Additional keyword arguments forwarded to the dependency.

        Returns:
            A mapping containing the put object.
        """
        self.objects[(Bucket, Key)] = Body.read()
        self.put_count += 1
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, BytesIO]:
        """Handle get object.

        The fake remote read restores the saved snapshot into the requested local path.

        Args:
            Bucket: S3 bucket receiving or containing the object.
            Key: S3 object key identifying the uploaded or requested object.

        Returns:
            A mapping containing the requested object.
        """
        return {"Body": BytesIO(self.objects[(Bucket, Key)])}


class FakeLocation:
    latitude = 34.05
    longitude = -118.25

    def __init__(self, query: str) -> None:
        """Create a rooftop result matching the fake geocoder query.

        Echo the street number and ZIP so the coordinate validator accepts the synthetic result.

        Args:
            query: Address passed to the fake geocoder.

        Returns:
            None.
        """
        number = re.search(r"\b(\d+)\s+Main St", query)
        zip_code = re.search(r"(?<!\d)(\d{5})\s*$", query)
        self.raw = {
            "geometry": {"location_type": "ROOFTOP"},
            "address_components": [
                {"long_name": number.group(1) if number else "200", "types": ["street_number"]},
                {"long_name": "Main St", "types": ["route"]},
                {"long_name": "Los Angeles", "types": ["locality"]},
                {"long_name": zip_code.group(1) if zip_code else "90002", "types": ["postal_code"]},
            ],
        }


class FakeGeolocator:
    def __init__(self) -> None:
        """Initialize the instance.

        The fake checkpoint store starts with isolated state for each test instance.

        Returns:
            None.
        """
        self.calls = 0

    def geocode(self, *args: object, **kwargs: object) -> FakeLocation:
        """Handle geocode.

        The stub records calls so tests can assert when address-cache reuse occurs.

        Args:
            *args: Additional positional arguments forwarded to the dependency.
            **kwargs: Additional keyword arguments forwarded to the dependency.

        Returns:
            A fixed fake geocoder result for Los Angeles.
        """
        self.calls += 1
        return FakeLocation(str(args[0]) if args else "")


def test_checkpoint_is_committed_and_uploaded_as_valid_sqlite(tmp_path: Path) -> None:
    """Verify that checkpoint is committed and uploaded as valid sqlite.

    A remote checkpoint must contain a closed, committed SQLite database that can be reopened independently.

    Args:
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    s3 = RecordingS3Client()
    checkpoint_path = tmp_path / "buy.sqlite"
    store = ListingCheckpointStore(
        checkpoint_path,
        listing_type="buy",
        s3_bucket="example-bucket",
        s3_key="checkpoints/buy.sqlite",
        s3_client=s3,
        restore_remote=False,
    )

    store.checkpoint(
        "MLS-1",
        scrape_status="success",
        listing_input_hash="input-1",
        listing_url="https://example.test/listing",
    )

    assert s3.put_count == 1
    assert s3.objects[("example-bucket", "checkpoints/buy.sqlite")].startswith(
        b"SQLite format 3"
    )
    with sqlite3.connect(checkpoint_path) as connection:
        row = connection.execute(
            """
            SELECT scrape_status, listing_url
            FROM listing_checkpoint
            WHERE listing_type = 'buy' AND mls_number = 'MLS-1'
            """
        ).fetchone()
    assert row == ("success", "https://example.test/listing")

    restored = ListingCheckpointStore(
        tmp_path / "restored.sqlite",
        listing_type="buy",
        s3_bucket="example-bucket",
        s3_key="checkpoints/buy.sqlite",
        s3_client=s3,
    )
    assert restored.get("MLS-1")["listing_url"] == "https://example.test/listing"


def test_checkpoint_store_upgrades_an_existing_older_schema(
    tmp_path: Path,
) -> None:
    """Verify that checkpoint store upgrades an existing older schema.

    Upgrades must add current fields without discarding checkpoints written by older runs.

    Args:
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    checkpoint_path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(checkpoint_path) as connection:
        connection.execute(
            """
            CREATE TABLE listing_checkpoint (
                listing_type TEXT NOT NULL,
                mls_number TEXT NOT NULL,
                scrape_status TEXT,
                listing_url TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (listing_type, mls_number)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO listing_checkpoint (
                listing_type,
                mls_number,
                scrape_status,
                listing_url,
                updated_at
            )
            VALUES ('buy', 'MLS-1', 'success', 'https://example.test/old', '2026-01-01')
            """
        )

    store = ListingCheckpointStore(
        checkpoint_path,
        listing_type="buy",
    )
    store.checkpoint(
        "MLS-1",
        geocode_status="success",
        latitude=34.05,
        longitude=-118.25,
    )

    restored = store.get("MLS-1")
    assert restored["listing_url"] == "https://example.test/old"
    assert restored["geocode_status"] == "success"
    assert restored["latitude"] == pytest.approx(34.05)


def test_listing_scrape_and_image_are_reused_from_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that listing scrape and image are reused from checkpoint.

    Unchanged listings should skip both provider scraping and image upload work on a resumed run.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    calls = {"scrape": 0, "image": 0}

    def fake_scrape(**kwargs: object) -> tuple[pd.Timestamp, str, str]:
        """Handle fake scrape.

        The scrape stub provides deterministic listing fields without contacting a provider.

        Args:
            **kwargs: Additional keyword arguments forwarded to the dependency.

        Returns:
            A tuple containing the fake scrape.
        """
        calls["scrape"] += 1
        return (
            pd.Timestamp("2026-07-20"),
            "https://images.example.test/MLS-1.jpg",
            "https://example.test/MLS-1",
        )

    def fake_image(
        source_url: str,
        mls: str,
        imagekit_instance: object,
        folder: str | None = None,
    ) -> str:
        """Handle fake image.

        The image stub makes repeat and invalidation behavior observable without uploading files.

        Args:
            source_url: URL for the source.
            mls: MLS identifier for the listing.
            imagekit_instance: Configured ImageKit client used for image operations.
            folder: ImageKit destination folder for the listing image.

        Returns:
            The fake image text.
        """
        calls["image"] += 1
        assert folder == "/listings/buy"
        return "https://ik.example.test/listings/buy/MLS-1.jpg"

    monkeypatch.setattr("functions.dataframe_utils.webscrape_bhhs", fake_scrape)
    monkeypatch.setattr("functions.dataframe_utils.imagekit_transform", fake_image)

    store = ListingCheckpointStore(
        tmp_path / "buy.sqlite",
        listing_type="buy",
    )
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "full_street_address": "100 Main St, Los Angeles 90001",
                "list_price": 500_000,
                "listed_date": float("nan"),
                "listing_url": float("nan"),
                "source_photo_url": float("nan"),
                "mls_photo": float("nan"),
                "listing_input_hash": float("nan"),
                "scrape_status": float("nan"),
                "image_status": float("nan"),
                "image_source_hash": float("nan"),
            }
        ]
    )

    first = update_dataframe_with_listing_data(
        source.copy(),
        imagekit_instance=object(),
        listing_type="buy",
        checkpoint_store=store,
        source_file_hash="same-workbook",
    )
    second = update_dataframe_with_listing_data(
        source.copy(),
        imagekit_instance=object(),
        listing_type="buy",
        checkpoint_store=store,
        source_file_hash="same-workbook",
    )

    assert calls == {"scrape": 1, "image": 1}
    assert first.loc[0, "scrape_status"] == "success"
    assert first.loc[0, "image_status"] == "success"
    assert second.loc[0, "scrape_status"] == "cached"
    assert second.loc[0, "image_status"] == "cached"
    assert second.loc[0, "mls_photo"] == first.loc[0, "mls_photo"]


def test_listing_progress_log_identifies_type_fallback_source_and_eta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that listing progress log identifies type fallback source and eta.

    Progress output is the operator’s only live indication of source choice and remaining work.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.

    Returns:
        None.
    """
    messages: list[str] = []

    monkeypatch.setattr(
        "functions.dataframe_utils.webscrape_bhhs",
        lambda **kwargs: (
            pd.Timestamp("2026-07-20"),
            "https://images.example.test/MLS-2.jpg",
            "https://www.bhhscalifornia.com/listing/MLS-2",
        ),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.fetch_the_agency_data",
        lambda *args, **kwargs: (None, None, None),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.imagekit_transform",
        lambda *args, **kwargs: "https://ik.example.test/listings/buy/MLS-2.jpg",
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.logger.info",
        messages.append,
    )

    result = update_dataframe_with_listing_data(
        pd.DataFrame([{"mls_number": "MLS-2"}]),
        imagekit_instance=object(),
        listing_type="buy",
    )

    assert result.loc[0, "scrape_status"] == "success"
    assert any(
        "[buy 1/1 (100.0%)] MLS MLS-2" in message
        and "source=BHHS" in message
        and "checked=The Agency→BHHS" in message
        and "ETA=" in message
        for message in messages
    )


def test_complete_agency_result_skips_bhhs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A complete primary response should avoid a BHHS request entirely.

    This protects the pipeline from adding needless latency or replacing a
    usable provider result with secondary-provider data.

    Args:
        monkeypatch: Fixture for substituting the service calls used by this test.

    Returns:
        None.
    """
    bhhs_calls: list[dict[str, object]] = []

    monkeypatch.setattr(
        "functions.dataframe_utils.fetch_the_agency_data",
        lambda *args, **kwargs: (
            pd.Timestamp("2026-07-20").date(),
            "https://www.theagencyre.com/listing/MLS-2",
            "https://images.example.test/MLS-2.jpg",
        ),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.webscrape_bhhs",
        lambda **kwargs: bhhs_calls.append(kwargs),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.imagekit_transform",
        lambda *args, **kwargs: "https://ik.example.test/listings/buy/MLS-2.jpg",
    )

    result = update_dataframe_with_listing_data(
        pd.DataFrame([{"mls_number": "MLS-2"}]),
        imagekit_instance=object(),
        listing_type="buy",
    )

    assert bhhs_calls == []
    assert result.loc[0, "listing_url"] == "https://www.theagencyre.com/listing/MLS-2"
    assert result.loc[0, "scrape_status"] == "success"


def test_inactive_check_log_identifies_type_provider_result_and_eta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that inactive check log identifies type provider result and eta.

    Inactive-check logs need the provider result and timing context for support investigations.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.

    Returns:
        None.
    """
    messages: list[str] = []
    agency_checks: list[tuple[str, str]] = []

    def fake_agency_check(url: str, mls: str) -> bool:
        """Handle fake agency check.

        The provider stub isolates checkpoint behavior from live Agency responses.

        Args:
            url: URL requested, validated, or downloaded by the function.
            mls: MLS identifier for the listing.

        Returns:
            Whether the fake agency reports the listing as inactive.
        """
        agency_checks.append((url, mls))
        return False

    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_theagency",
        fake_agency_check,
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.logger.info",
        messages.append,
    )

    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-3",
                "listing_url": "https://www.theagencyre.com/listing/MLS-3",
            }
        ]
    )
    result = remove_inactive_listings(source, table_name="lease")

    assert len(result) == 1
    assert agency_checks == [
        ("https://www.theagencyre.com/listing/MLS-3", "MLS-3")
    ]
    assert any(
        "[lease inactive-check 1/1 (100.0%)] MLS MLS-3" in message
        and "result=kept" in message
        and "checked=The Agency" in message
        and "ETA=" in message
        for message in messages
    )


def test_inactive_check_falls_back_from_bhhs_to_agency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable BHHS page should fall back to the Agency index.

    An unavailable primary provider should not make a valid public listing look inactive.

    Args:
        monkeypatch: Pytest fixture used to replace status providers.

    Returns:
        None.
    """
    checks: list[str] = []

    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_bhhs",
        lambda url, mls: checks.append("BHHS"),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_theagency",
        lambda url, mls: checks.append("The Agency") or True,
    )

    result = remove_inactive_listings(
        pd.DataFrame(
            [
                {
                    "mls_number": "MLS-4",
                    "listing_url": "https://www.bhhscalifornia.com/listing/MLS-4",
                    "full_street_address": "100 Main St, Los Angeles 90001",
                }
            ]
        ),
        table_name="buy",
    )

    assert result.empty
    assert checks == ["BHHS", "The Agency"]


def test_inactive_check_ignores_spoofed_bhhs_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spoofed hostname should not trigger the BHHS provider path.

    Provider routing must use the parsed hostname so lookalike domains cannot
    receive BHHS-specific handling.

    Args:
        monkeypatch: Fixture for substituting the service calls used by this test.

    Returns:
        None.
    """
    checks: list[str] = []

    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_bhhs",
        lambda url, mls: checks.append("BHHS"),
    )
    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_theagency",
        lambda url, mls: checks.append("The Agency") or False,
    )

    result = remove_inactive_listings(
        pd.DataFrame(
            [
                {
                    "mls_number": "MLS-6",
                    "listing_url": (
                        "https://www.bhhscalifornia.com.attacker.test/listing/MLS-6"
                    ),
                }
            ]
        ),
        table_name="buy",
    )

    assert result["mls_number"].tolist() == ["MLS-6"]
    assert checks == ["The Agency"]


def test_inactive_check_uses_rentcast_for_missing_listing_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public-data fallback should cover listings with no brokerage URL.

    The fallback must still work when no agency URL was stored with the listing.

    Args:
        monkeypatch: Pytest fixture used to replace status providers.

    Returns:
        None.
    """
    checks: list[tuple[str, str, str]] = []
    monkeypatch.setenv("RENTCAST_API_KEY", "configured")
    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_theagency",
        lambda url, mls: None,
    )

    def fake_rentcast(address: str, mls: str, listing_type: str) -> bool:
        """Record and satisfy one RentCast fallback lookup.

        Recording each fallback request verifies both call count and provider selection.

        Args:
            address: Property address submitted to RentCast.
            mls: MLS identifier submitted to RentCast.
            listing_type: Listing category submitted to RentCast.

        Returns:
            True to identify the listing as inactive.
        """
        checks.append((address, mls, listing_type))
        return True

    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_rentcast",
        fake_rentcast,
    )

    result = remove_inactive_listings(
        pd.DataFrame(
            [
                {
                    "mls_number": "MLS-5",
                    "listing_url": pd.NA,
                    "full_street_address": "200 Main St, Los Angeles 90001",
                }
            ]
        ),
        table_name="lease",
    )

    assert result.empty
    assert checks == [
        ("200 Main St, Los Angeles 90001", "MLS-5", "lease")
    ]


def test_inactive_checks_resume_from_checkpoint_until_source_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that inactive checks resume from checkpoint until source changes.

    A completed check is reusable only until its identifying source data changes.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    checks: list[tuple[str, str]] = []

    def fake_agency_check(url: str, mls: str) -> bool:
        """Handle fake agency check.

        The provider stub isolates checkpoint behavior from live Agency responses.

        Args:
            url: URL requested, validated, or downloaded by the function.
            mls: MLS identifier for the listing.

        Returns:
            Whether the fake agency reports the listing as inactive.
        """
        checks.append((url, mls))
        return mls == "MLS-INACTIVE"

    monkeypatch.setattr(
        "functions.dataframe_utils.check_expired_listing_theagency",
        fake_agency_check,
    )
    store = ListingCheckpointStore(
        tmp_path / "lease.sqlite",
        listing_type="lease",
    )
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-ACTIVE",
                "listing_url": "https://www.theagencyre.com/listing/active",
            },
            {
                "mls_number": "MLS-INACTIVE",
                "listing_url": "https://www.theagencyre.com/listing/inactive",
            },
        ]
    )

    first = remove_inactive_listings(
        source.copy(),
        table_name="lease",
        checkpoint_store=store,
        source_file_hash="report-1",
    )
    second = remove_inactive_listings(
        source.copy(),
        table_name="lease",
        checkpoint_store=store,
        source_file_hash="report-1",
    )
    third = remove_inactive_listings(
        source.copy(),
        table_name="lease",
        checkpoint_store=store,
        source_file_hash="report-2",
    )

    assert first["mls_number"].tolist() == ["MLS-ACTIVE"]
    assert second["mls_number"].tolist() == ["MLS-ACTIVE"]
    assert third["mls_number"].tolist() == ["MLS-ACTIVE"]
    assert checks == [
        ("https://www.theagencyre.com/listing/active", "MLS-ACTIVE"),
        ("https://www.theagencyre.com/listing/inactive", "MLS-INACTIVE"),
        ("https://www.theagencyre.com/listing/active", "MLS-ACTIVE"),
        ("https://www.theagencyre.com/listing/inactive", "MLS-INACTIVE"),
    ]
    assert store.get("MLS-ACTIVE")["inactive_check_status"] == "success"
    assert store.get("MLS-INACTIVE")["inactive_check_is_inactive"] == 1


def test_google_result_requires_matching_street_and_zip() -> None:
    """Keep wrong numbers and low precision out while allowing verified partials.

    Returns:
        None.
    """
    address = "200 Main St, Los Angeles 90002"
    exact = FakeLocation(address).raw
    assert _google_result_matches_address(address, exact)
    assert _google_result_matches_address(address, {**exact, "partial_match": True})
    assert not _google_result_matches_address(
        address, {**exact, "geometry": {"location_type": "APPROXIMATE"}}
    )
    wrong_number = {**exact, "address_components": [
        {**part, "long_name": "201"} if "street_number" in part["types"] else part
        for part in exact["address_components"]
    ]}
    assert not _google_result_matches_address(address, wrong_number)
    assert not _google_result_matches_address(
        address, {**wrong_number, "partial_match": True}
    )
    wrong_route = {**exact, "address_components": [
        {**part, "long_name": "Oak Street"} if "route" in part["types"] else part
        for part in exact["address_components"]
    ]}
    assert not _google_result_matches_address(address, wrong_route)




def test_google_accepts_fractional_numbers_on_the_same_building() -> None:
    """Use a fractional neighbor's pin only when its base number and route match.

    Returns:
        None.
    """
    raw = FakeLocation("5257 Main St, Los Angeles 90002").raw
    for address in (
        "5257 Main St, Los Angeles 90002",
        "5257 1/2 Main St, Los Angeles 90002",
        "5257 3/4 Main St, Los Angeles 90002",
    ):
        for number in ("5257", "5257 1/2", "5257 3/4", "5257 1/8"):
            candidate = {**raw, "address_components": [
                {**part, "long_name": number} if "street_number" in part["types"] else part
                for part in raw["address_components"]
            ]}
            assert _google_result_matches_address(address, candidate)
        wrong_number = {**raw, "address_components": [
            {**part, "long_name": "5258 1/2"} if "street_number" in part["types"] else part
            for part in raw["address_components"]
        ]}
        assert not _google_result_matches_address(address, wrong_number)


def test_google_normalizes_decimal_street_number_before_lookup() -> None:
    """Use the actual street and ZIP digits from spreadsheet numeric fields.

    The provider query must drop decimal suffixes while still identifying the same building and ZIP.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.side_effect = lambda query, **kwargs: FakeLocation(query)

    coordinates = return_coordinates(
        "800.0 Main St #1008, Los Angeles 90002.0",
        row_index=0,
        geolocator=geolocator,
        total_rows=1,
    )

    assert coordinates == (34.05, -118.25)
    geolocator.geocode.assert_called_once_with(
        "800 Main St #1008, Los Angeles 90002",
        timeout=10,
        components={"administrative_area": "CA", "country": "US", "postal_code": "90002"},
    )


def test_google_retries_building_address_when_unit_query_has_no_result() -> None:
    """Try the unit first, then the building after constrained queries fail.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, None, FakeLocation("2500 Main St, Los Angeles 90002")]

    coordinates = return_coordinates(
        "2500.0 Main St #1008, Los Angeles 90002",
        row_index=0,
        geolocator=geolocator,
        total_rows=1,
    )

    assert coordinates == (34.05, -118.25)
    assert [call.args[0] for call in geolocator.geocode.call_args_list] == [
        "2500 Main St #1008, Los Angeles 90002",
        "2500 Main St #1008, Los Angeles 90002",
        "2500 Main St, Los Angeles 90002",
    ]


def test_google_retries_without_direction_for_verified_rooftop() -> None:
    """Recover a condo whose Google route omits the listed south direction.

    The alternative query is used only after the normal unit and building
    queries fail, and the returned rooftop still has to match the source.

    Returns:
        None.
    """
    address = "1230 S Barranca Ave #F, Glendora 91740"
    location = FakeLocation("1230 Main St, Los Angeles 91740")
    location.raw["formatted_address"] = "1230 Barranca Ave Apt F, Glendora, CA 91740, USA"
    location.raw["address_components"][1]["long_name"] = "Barranca Avenue"
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, None, location]

    coordinates = return_coordinates(address, 0, geolocator, 1)

    assert coordinates == (34.05, -118.25)
    assert geolocator.geocode.call_count == 3
    assert geolocator.geocode.call_args_list[-1].args[0] == (
        "1230 Barranca Ave #F, Glendora 91740"
    )
    assert geolocator.geocode.call_args_list[-1].kwargs["components"] == {
        "administrative_area": "CA", "country": "US"
    }


def test_google_directionless_retry_rejects_different_number() -> None:
    """A shorter query cannot move the pin to another Barranca building.

    Returns:
        None.
    """
    location = FakeLocation("1231 Main St, Los Angeles 91740")
    location.raw["formatted_address"] = "1231 Barranca Ave, Glendora, CA 91740, USA"
    location.raw["address_components"][1]["long_name"] = "Barranca Avenue"
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, None, location, None, None]

    coordinates = return_coordinates(
        "1230 S Barranca Ave #F, Glendora 91740", 0, geolocator, 1
    )

    assert coordinates == (None, None)


def test_google_logs_failed_check_and_both_unit_lookup_attempts() -> None:
    """Show each failed request and the mismatched house number in logs.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.side_effect = [
        None,
        None,
        FakeLocation("2501 Main St, Los Angeles 90002"),
        FakeLocation("2501 Main St, Los Angeles 90002"),
    ]
    messages = StringIO()
    sink = logger.add(messages, format="{message}", level="WARNING")
    try:
        coordinates = return_coordinates(
            "2500 Main St #1008, Los Angeles 90002",
            row_index=9,
            geolocator=geolocator,
            total_rows=419,
        )
    finally:
        logger.remove(sink)

    assert coordinates == (None, None)
    assert "'2500 Main St #1008, Los Angeles 90002' [ZIP constrained]: no result" in messages.getvalue()
    assert "'2500 Main St, Los Angeles 90002' [ZIP constrained]: street_number mismatch (expected base '2500', got '2501')" in messages.getvalue()



@pytest.mark.parametrize(
    ("address", "google_route"),
    [
        ("702 S St Andrews, Los Angeles 90005", "South Saint Andrews Place"),
        ("1319 E 59th, Los Angeles 90001", "East 59th Place"),
        ("441 S Doheny, Beverly Hills 90211", "South Doheny Drive"),
    ],
)
def test_google_accepts_expanded_street_names(address: str, google_route: str) -> None:
    """Accept Google's expanded direction and suffix for the same street.

    Args:
        address: Listing address containing abbreviated street words.
        google_route: Equivalent route spelling returned by Google.

    Returns:
        None.
    """
    raw = FakeLocation("200 Main St, Los Angeles 90002").raw
    number = address.split()[0]
    zip_code = address[-5:]
    raw["address_components"] = [
        {"long_name": number, "types": ["street_number"]},
        {"long_name": google_route, "types": ["route"]},
        {"long_name": zip_code, "types": ["postal_code"]},
    ]

    assert _google_result_matches_address(address, raw)




@pytest.mark.parametrize(
    ("address", "google_route"),
    [
        ("37862 11th, Palmdale 93550", "11th Street East"),
        ("43663 6th, Lancaster 93535", "6th Street East"),
        ("38625 159th St, Lake Los Angeles 93591", "159th Street East"),
        ("1247 Geraldine, Lancaster 93535", "Geraldine Avenue East"),
        ("36458 50th, Palmdale 93552", "50th Street East"),
        ("48321 91st, Lancaster 93536", "91st Street West"),
        ("42502 W 52nd Street, Quartz Hill 93536", "52nd Street West"),
        ("1548 2nd ST, Duarte 91010", "Second Street"),
        ("5651 Sumner #109, Culver City 90230", "North Sumner Way"),
    ],
)
def test_google_accepts_verified_antelope_valley_route_variants(
    address: str, google_route: str
) -> None:
    """Accept omitted or relocated directions only at a verified rooftop.

    Args:
        address: Listing address with a short or reordered street name.
        google_route: Equivalent Google route for the same building.

    Returns:
        None.
    """
    raw = FakeLocation("200 Main St, Los Angeles 90002").raw
    number = address.split()[0]
    zip_code = address[-5:]
    city = address.split(",", 1)[1].removesuffix(zip_code).strip()
    raw["formatted_address"] = f"{number} {google_route}, {city}, CA {zip_code}, USA"
    raw["address_components"] = [
        {"long_name": number, "types": ["street_number"]},
        {"long_name": google_route, "types": ["route"]},
        {"long_name": zip_code, "types": ["postal_code"]},
    ]

    assert _google_result_matches_address(address, raw)
    if not re.match(r"\d+\s+[NSEW]\b", address) and google_route.endswith(("East", "West")):
        raw["geometry"] = {"location_type": "GEOMETRIC_CENTER"}
        assert not _google_result_matches_address(address, raw)


def test_google_rejects_opposite_street_direction() -> None:
    """Keep East and West properties with the same number distinct.

    Returns:
        None.
    """
    address = "42502 W 52nd Street, Quartz Hill 93536"
    raw = FakeLocation("200 Main St, Los Angeles 90002").raw
    raw["formatted_address"] = "42502 52nd St E, Quartz Hill, CA 93536, USA"
    raw["address_components"] = [
        {"long_name": "42502", "types": ["street_number"]},
        {"long_name": "52nd Street East", "types": ["route"]},
        {"long_name": "93536", "types": ["postal_code"]},
    ]

    assert not _google_result_matches_address(address, raw)


def test_google_unrestricted_retry_accepts_verified_address() -> None:
    """Use the diagnostic candidate when its number, route, and ZIP all match.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.side_effect = [
        None,
        FakeLocation("200 Main St, Los Angeles 90002"),
    ]

    coordinates = return_coordinates(
        "200 Main St, Los Angeles 90002",
        row_index=0,
        geolocator=geolocator,
        total_rows=1,
    )

    assert coordinates == (34.05, -118.25)
    assert geolocator.geocode.call_args_list[1].kwargs["components"] == {
        "administrative_area": "CA", "country": "US"
    }


def test_google_unrestricted_retry_still_requires_matching_zip() -> None:
    """A diagnostic lookup cannot move a pin into Google's different ZIP.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.side_effect = [
        None,
        FakeLocation("200 Main St, Los Angeles 90003"),
    ]
    messages = StringIO()
    sink = logger.add(messages, format="{message}", level="WARNING")
    try:
        coordinates = return_coordinates(
            "200 Main St, Los Angeles 90002",
            row_index=0,
            geolocator=geolocator,
            total_rows=1,
        )
    finally:
        logger.remove(sink)

    assert coordinates == (None, None)
    assert "postal_code mismatch (expected '90002', got '90003')" in messages.getvalue()
    assert geolocator.geocode.call_args_list[1].kwargs["components"] == {
        "administrative_area": "CA", "country": "US"
    }





def test_google_zip_correction_requires_matching_street_and_number() -> None:
    """A ZIP override cannot use a partial or different-building candidate.

    Returns:
        None.
    """
    address = "200 Main St, Los Angeles 90002"
    candidate = FakeLocation("200 Main St, Los Angeles 90003").raw
    candidate["formatted_address"] = "200 Main St, Los Angeles, CA 90003, USA"
    assert _google_verified_zip_correction(
        address, candidate, _google_result_rejection_reason(address, candidate)
    ) == "90003"
    interpolated = {**candidate, "geometry": {"location_type": "RANGE_INTERPOLATED"}}
    assert _google_verified_zip_correction(
        address, interpolated, _google_result_rejection_reason(address, interpolated)
    ) == "90003"

    for change in ("route", "number", "city", "precision", "partial"):
        changed = {**candidate, "address_components": [part.copy() for part in candidate["address_components"]]}
        if change == "route":
            changed["address_components"][1]["long_name"] = "Oak Street"
        elif change == "number":
            changed["address_components"][0]["long_name"] = "201"
        elif change == "city":
            changed["formatted_address"] = "200 Main St, Beverly Hills, CA 90003, USA"
        elif change == "precision":
            changed["geometry"] = {"location_type": "APPROXIMATE"}
        else:
            changed["partial_match"] = True
        assert _google_verified_zip_correction(
            address, changed, _google_result_rejection_reason(address, changed)
        ) is None


def test_google_zip_correction_updates_address_and_checkpoint(tmp_path: Path) -> None:
    """Reuse a verified rooftop ZIP correction with its corrected address hash.

    Args:
        tmp_path: Temporary directory for an isolated checkpoint database.

    Returns:
        None.
    """
    original_address = "200 Main St, Los Angeles 90002"
    corrected_address = "200 Main St, Los Angeles 90003"
    candidate = FakeLocation(corrected_address)
    candidate.raw["formatted_address"] = "200 Main St, Los Angeles, CA 90003, USA"
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, candidate]
    store = ListingCheckpointStore(tmp_path / "zip-correction.sqlite", listing_type="lease")
    source = pd.DataFrame([{
        "mls_number": "MLS-ZIP", "street_number": "200", "street_name": "Main St",
        "city": "Los Angeles", "zip_code": "90002",
        "full_street_address": original_address,
    }])

    first = update_dataframe_with_geocoding(
        source.copy(), geolocator=geolocator, checkpoint_store=store
    )
    second = update_dataframe_with_geocoding(
        source.copy(), geolocator=geolocator, checkpoint_store=store
    )

    assert first.at[0, "geocode_status"] == "success"
    assert first.at[0, "zip_code"] == "90003"
    assert first.at[0, "full_street_address"] == corrected_address
    assert first.at[0, "geocode_address_hash"] == address_fingerprint(corrected_address)
    assert store.get("MLS-ZIP")["resolved_zip_code"] == "90003"
    assert second.at[0, "geocode_status"] == "cached"
    assert second.at[0, "zip_code"] == "90003"
    assert second.at[0, "full_street_address"] == corrected_address
    assert geolocator.geocode.call_count == 2


def test_census_batch_suggests_only_same_number_street_and_zip(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Census range match may complete a suffix but cannot replace the road.

    The nine logged addresses are sent in one batch, and only a compatible
    normalized address becomes a candidate for the paid Google retry.

    Args:
        monkeypatch: Replaces the Census HTTP call with a fixed CSV response.

    Returns:
        None.
    """
    response = Mock()
    response.text = (
        '"0","33300 Eastern, Agua Dulce, CA, 91390","Match","Non_Exact","33300 EASTERN AVE, AGUA DULCE, CA, 91390","","",""\n'
        '"1","23520 Western, Los Angeles, CA, 90710","Match","Non_Exact","23520 WESTERN AVE, HARBOR CITY, CA, 90710","","",""\n'
        '"2","403 Cypress Grove, Pomona, CA, 91767","Match","Non_Exact","403 S CYPRESS ST, POMONA, CA, 91767","","",""\n'
        '"3","9833 E Avenue S8, Littlerock, CA, 93543","Match","Non_Exact","9833 E AVE S-8, LITTLEROCK, CA, 93543","","",""\n'
    )
    calls = []

    def fake_post(url: str, **kwargs: object) -> Mock:
        """Capture one batch body and return Census formatted rows.

        Args:
            url: Census batch endpoint.
            **kwargs: Form payload and timeout.

        Returns:
            The fixed Census response.
        """
        calls.append((url, kwargs))
        return response

    monkeypatch.setattr("functions.geocoding_utils.requests.post", fake_post)
    candidates = _census_suffix_candidates({
        0: "33300 Eastern, Agua Dulce 91390",
        1: "23520 Western, Los Angeles 90710",
        2: "403 Cypress Grove, Pomona 91767",
        3: "9833 E Avenue S8, Littlerock 93543",
    })

    assert len(calls) == 1
    assert "33300 Eastern,Agua Dulce,CA,91390" in calls[0][1]["files"]["addressFile"][1]
    assert candidates == {
        0: "33300 EASTERN AVE, Agua Dulce 91390",
        1: "23520 WESTERN AVE, Los Angeles 90710",
        3: "9833 E AVE S-8, Littlerock 93543",
    }


def test_census_suffix_google_retry_is_one_call_and_checkpointed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spend one Google retry after Census, then reuse the completed address.

    Args:
        tmp_path: Temporary checkpoint directory.
        monkeypatch: Supplies a verified Census suffix without a network call.

    Returns:
        None.
    """
    source_address = "33300 Eastern, Agua Dulce 91390"
    completed = "33300 EASTERN AVE, Agua Dulce 91390"
    monkeypatch.setattr(
        "functions.geocoding_utils._census_suffix_candidates",
        lambda addresses: {0: completed} if addresses else {},
    )
    location = FakeLocation("33300 Main St, Los Angeles 91390")
    location.raw["formatted_address"] = "33300 Eastern Ave, Agua Dulce, CA 91390, USA"
    location.raw["address_components"][1]["long_name"] = "Eastern Avenue"
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, None, location]
    store = ListingCheckpointStore(tmp_path / "census.sqlite", listing_type="buy")
    source = pd.DataFrame([{
        "mls_number": "MLS-EASTERN", "street_address": "33300 Eastern",
        "full_street_address": source_address,
    }])

    messages = StringIO()
    sink = logger.add(messages, format="{message}", level="WARNING")
    try:
        first = update_dataframe_with_geocoding(source.copy(), geolocator=geolocator, checkpoint_store=store)
        second = update_dataframe_with_geocoding(source.copy(), geolocator=geolocator, checkpoint_store=store)
    finally:
        logger.remove(sink)

    assert "no usable result" not in messages.getvalue()
    assert geolocator.geocode.call_count == 3
    assert first.at[0, "full_street_address"] == completed
    assert first.at[0, "street_address"] == "33300 EASTERN AVE"
    assert first.at[0, "geocode_status"] == "success"
    assert second.at[0, "geocode_status"] == "cached"
    assert second.at[0, "geocode_provider"] == "google+census"
    assert second.at[0, "full_street_address"] == completed
    assert store.get("MLS-EASTERN")["census_source_address"] == source_address


def test_census_fallback_keeps_detailed_warning_for_final_failure() -> None:
    """Report Google's attempted queries when Census has no matching suffix.

    Returns:
        None.
    """
    geolocator = Mock()
    geolocator.geocode.return_value = None
    df = pd.DataFrame([{
        "mls_number": "MLS-MAIN",
        "full_street_address": "200 Main St, Los Angeles 90002",
    }])
    messages = StringIO()
    sink = logger.add(messages, format="{message}", level="WARNING")
    try:
        result = update_dataframe_with_geocoding(df, geolocator=geolocator)
    finally:
        logger.remove(sink)

    assert result.at[0, "geocode_status"] == "failed"
    assert messages.getvalue().count("no usable result") == 1
    assert "[ZIP constrained]: no result" in messages.getvalue()
    assert "Census: no compatible street completion" in messages.getvalue()


def test_census_retry_accepts_google_omitted_direction_at_rooftop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use Census's west direction when Google confirms the same rooftop.

    Args:
        monkeypatch: Supplies a fixed Census completion without a network call.

    Returns:
        None.
    """
    source = "14118 W Pine, Van Nuys 91405"
    completed = "14118 W PINE LN, Van Nuys 91405"
    monkeypatch.setattr(
        "functions.geocoding_utils._census_suffix_candidates",
        lambda addresses: {0: completed} if addresses else {},
    )
    location = FakeLocation("14118 Main St, Los Angeles 91405")
    location.raw["formatted_address"] = "14118 Pine Ln, Van Nuys, CA 91405, USA"
    location.raw["address_components"][1]["long_name"] = "Pine Lane"
    geolocator = Mock()
    geolocator.geocode.side_effect = [None, None, location]
    df = pd.DataFrame([{"mls_number": "MLS-PINE", "full_street_address": source}])

    result = update_dataframe_with_geocoding(df, geolocator=geolocator)

    assert result.at[0, "geocode_status"] == "success"
    assert result.at[0, "full_street_address"] == completed
    assert geolocator.geocode.call_count == 3


@pytest.mark.parametrize(
    ("street_address", "expected"),
    [
        ("7890 17 P E Spring ST #17P", "7890 E Spring ST #17P"),
        ("7890 17P E Spring ST #17P", "7890 E Spring ST #17P"),
        ("7890 17-P E Spring ST #17P", "7890 E Spring ST #17P"),
        ("7890 17 P E Spring ST #18P", "7890 17 P E Spring ST #18P"),
        ("7890 E Spring ST #17P", "7890 E Spring ST #17P"),
        ("7890 17 P E Spring ST", "7890 17 P E Spring ST"),
        ("1230 S Barranca AVE #F", "1230 S Barranca AVE #F"),
    ],
)
def test_normalize_repeated_unit_prefix_only_when_unit_matches(
    street_address: str, expected: str
) -> None:
    """Clean duplicate unit fragments without changing other numbered roads.

    Args:
        street_address: Raw source street line.
        expected: Street line after safe normalization.

    Returns:
        None.
    """
    assert normalize_repeated_unit_prefix(street_address) == expected


def test_reviewed_lease_address_corrections_for_google_failures() -> None:
    """Apply only the MLS-specific street and ZIP corrections found in the audit.

    Returns:
        None.
    """
    corrections = {
        "26990721": ("12th Ave #A", "90019"),
        "26990527": ("Original", "90064"),
        "26991535": ("1/2 W 23rd St", "90007"),
        "26990391": ("Cahuenga Blvd E #4121", "90068"),
        "PW26206410MR": ("Cherry Ave", "90755"),
        "CV26203174MR": ("College Ave #4", "90602"),
        "26990365": ("N Van Ness Ave", "90004"),
        "26990387": ("W Knoll Dr #301", "90069"),
    }
    source = pd.DataFrame(
        {"mls_number": list(corrections), "street_name": "Original",
         "zip_code": [
             "90405" if mls == "26990527" else "90011" if mls == "26991535"
             else expected_zip for mls, (_, expected_zip) in corrections.items()
         ],
         "street_number": "100", "city": "Los Angeles"}
    )

    corrected = apply_reviewed_location_overrides(source, "lease")

    for row in corrected.itertuples():
        assert (row.street_name, row.zip_code) == corrections[row.mls_number]


def test_geocode_is_reused_for_the_same_address(
    tmp_path: Path,
) -> None:
    """Verify that geocode is reused for the same address.

    Repeated runs should not spend another geocoding request on an unchanged address.

    Args:
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    store = ListingCheckpointStore(
        tmp_path / "lease.sqlite",
        listing_type="lease",
    )
    geolocator = FakeGeolocator()
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-2",
                "full_street_address": "200 Main St, Los Angeles 90002",
                "latitude": float("nan"),
                "longitude": float("nan"),
                "geocode_status": float("nan"),
                "geocode_provider": float("nan"),
                "geocode_address_hash": float("nan"),
            }
        ]
    )

    first = update_dataframe_with_geocoding(
        source.copy(),
        geolocator=geolocator,
        checkpoint_store=store,
    )
    second = update_dataframe_with_geocoding(
        source.copy(),
        geolocator=geolocator,
        checkpoint_store=store,
    )

    assert geolocator.calls == 1
    assert first.loc[0, "geocode_status"] == "success"
    assert second.loc[0, "geocode_status"] == "cached"
    assert second.loc[0, "latitude"] == pytest.approx(34.05)


def test_missing_location_fields_and_coordinates_share_one_lookup(
    tmp_path: Path,
) -> None:
    """Verify that missing location fields and coordinates share one lookup.

    One successful lookup should fill every missing location field and coordinates together.

    Args:
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    store = ListingCheckpointStore(
        tmp_path / "lease.sqlite",
        listing_type="lease",
    )
    geolocator = FakeGeolocator()
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-2",
                "street_address": "200 Main St",
                "city": None,
                "zip_code": None,
            }
        ]
    )

    first = fill_missing_location_fields_with_checkpoint(
        source.copy(),
        geolocator=geolocator,
        checkpoint_store=store,
        street_column="street_address",
    )
    first["full_street_address"] = (
        first["street_address"] + ", " + first["city"] + " " + first["zip_code"]
    )
    first = update_dataframe_with_geocoding(
        first,
        geolocator=geolocator,
        checkpoint_store=store,
    )

    second = fill_missing_location_fields_with_checkpoint(
        source.copy(),
        geolocator=geolocator,
        checkpoint_store=store,
        street_column="street_address",
    )
    second["full_street_address"] = (
        second["street_address"]
        + ", "
        + second["city"]
        + " "
        + second["zip_code"]
    )
    second = update_dataframe_with_geocoding(
        second,
        geolocator=geolocator,
        checkpoint_store=store,
    )

    assert geolocator.calls == 1
    assert first.loc[0, "location_status"] == "success"
    assert first.loc[0, "geocode_status"] == "success"
    assert second.loc[0, "location_status"] == "cached"
    assert second.loc[0, "geocode_status"] == "cached"


def test_missing_location_fields_accept_text_in_float_inferred_columns() -> None:
    """Verify that missing location fields accept text in float inferred columns.

    Legacy pandas inference can make text destinations float-typed, so assignment must still preserve the resolved strings.

    Returns:
        None.
    """
    geolocator = FakeGeolocator()
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "street_address": "100 Main St",
                "city": "Los Angeles",
                "zip_code": 90001.0,
                "location_status": float("nan"),
            },
            {
                "mls_number": "MLS-2",
                "street_address": "200 Main St",
                "city": None,
                "zip_code": None,
                "location_status": float("nan"),
            },
        ]
    )

    result = fill_missing_location_fields_with_checkpoint(
        source,
        geolocator=geolocator,
        checkpoint_store=None,
        street_column="street_address",
    )

    assert geolocator.calls == 1
    assert result.loc[0, "zip_code"] == 90001.0
    assert result.loc[1, "city"] == "Los Angeles"
    assert result.loc[1, "zip_code"] == "90002"
    assert result.loc[1, "location_status"] == "success"


def test_re_geocode_assigns_text_metadata_into_numeric_columns() -> None:
    """Verify that re geocode assigns text metadata into numeric columns.

    A changed address must refresh both coordinates and textual geocoder metadata safely.

    Returns:
        None.
    """
    source = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "full_street_address": "100 Main St, Los Angeles 90001",
                "latitude": 40.0,
                "longitude": -118.25,
                "geocode_status": float("nan"),
                "geocode_provider": float("nan"),
                "geocode_address_hash": float("nan"),
            }
        ]
    )

    result = re_geocode_above_lat_threshold(
        source,
        geolocator=FakeGeolocator(),
    )

    assert result.loc[0, "latitude"] == pytest.approx(34.05)
    assert result.loc[0, "geocode_status"] == "success"
    assert result.loc[0, "geocode_provider"] == "google"


def test_address_reconstruction_handles_empty_arrow_string_selection() -> None:
    """Verify that address reconstruction handles empty arrow string selection.

    Pandas nullable string comparisons can yield missing booleans that must not break row selection.

    Returns:
        None.
    """
    source = pd.DataFrame(
        {
            "street_address": pd.Series(["100 Main St"], dtype="string"),
            "full_street_address": pd.Series(
                ["100 Main St, Los Angeles 90001"],
                dtype="string",
            ),
            "city": pd.Series(["Los Angeles"], dtype="string"),
            "zip_code": [90001.0],
            "street_number": [100.0],
        }
    )

    result = reconstruct_missing_address_components(source)

    assert result.loc[0, "zip_code"] == 90001.0
    assert result.loc[0, "street_number"] == 100.0


def test_address_reconstruction_assigns_text_into_numeric_columns() -> None:
    """Verify that address reconstruction assigns text into numeric columns.

    Reconstructed addresses must remain assignable even when old database columns inferred numeric types.

    Returns:
        None.
    """
    source = pd.DataFrame(
        {
            "street_address": pd.Series(["100 Main St", pd.NA], dtype="string"),
            "full_street_address": pd.Series(
                [
                    "100 Main St, Los Angeles 90001",
                    "200 Oak Ave, Pasadena 91101",
                ],
                dtype="string",
            ),
            "city": pd.Series(["Los Angeles", pd.NA], dtype="string"),
            "zip_code": [90001.0, None],
            "street_number": [100.0, None],
        }
    )

    result = reconstruct_missing_address_components(source)

    assert result.loc[1, "street_address"] == "200 Oak Ave"
    assert result.loc[1, "city"] == "Pasadena"
    assert result.loc[1, "zip_code"] == "91101"
    assert result.loc[1, "street_number"] == "200"


def test_reported_inactive_flags_normalize_sqlite_and_string_values() -> None:
    """Verify that reported inactive flags normalize sqlite and string values.

    SQLite and scraped inputs encode booleans differently, but the pipeline must treat equivalent flags alike.

    Returns:
        None.
    """
    source = pd.Series(
        [0, 1, 0.0, 1.0, "0", "0.0", "False", "1", "1.0", "true", pd.NA]
    )

    result = normalize_reported_inactive_flags(source)

    assert str(result.dtype) == "boolean"
    assert result.tolist() == [
        False,
        True,
        False,
        True,
        False,
        False,
        False,
        True,
        True,
        True,
        False,
    ]


def test_remove_trailing_zero_handles_pandas_3_string_dtype() -> None:
    """Verify that remove trailing zero handles pandas 3 string dtype.

    Pandas 3 string columns should follow the same identifier cleanup path as older object columns.

    Returns:
        None.
    """
    source = pd.DataFrame(
        {
            "default_string": pd.Series(["90001.0", None], dtype="str"),
            "nullable_string": pd.Series(["200.0", pd.NA], dtype="string"),
            "numeric": [3.0, None],
        }
    )

    result = remove_trailing_zero(source)

    assert result["default_string"].tolist()[0] == "90001"
    assert result["nullable_string"].tolist()[0] == "200"
    assert result["numeric"].tolist()[0] == "3"
    assert result.loc[1].isna().all()


def test_column_merge_preserves_old_enrichment_after_failed_refresh() -> None:
    """Verify that column merge preserves old enrichment after failed refresh.

    A failed refresh must not erase valid enrichment already stored for the listing.

    Returns:
        None.
    """
    address = "100 Main St, Los Angeles 90001"
    old_photo_hash = photo_fingerprint("https://images.example.test/old.jpg")
    old = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "list_price": 500_000,
                "full_street_address": address,
                "geocode_address_hash": address_fingerprint(address),
                "latitude": 34.05,
                "longitude": -118.25,
                "listing_url": "https://example.test/old",
                "mls_photo": "https://ik.example.test/old.jpg",
                "image_source_hash": old_photo_hash,
            }
        ]
    )
    new = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "list_price": 525_000,
                "full_street_address": address,
                "geocode_address_hash": address_fingerprint(address),
                "geocode_status": "failed",
                "latitude": None,
                "longitude": None,
                "scrape_status": "failed",
                "listing_url": None,
                "image_status": "failed",
                "mls_photo": None,
                "image_source_hash": old_photo_hash,
            }
        ]
    )

    merged = merge_listing_dataframes(new, old).set_index("mls_number")

    assert merged.at["MLS-1", "list_price"] == 525_000
    assert merged.at["MLS-1", "latitude"] == pytest.approx(34.05)
    assert merged.at["MLS-1", "listing_url"] == "https://example.test/old"
    assert merged.at["MLS-1", "mls_photo"] == "https://ik.example.test/old.jpg"
    assert merged.at["MLS-1", "geocode_status"] == "failed"


def test_merge_accepts_legacy_object_dtypes_and_pandas_3_strings() -> None:
    """Verify that merge accepts legacy object dtypes and pandas 3 strings.

    The merge path supports both historical object columns and current pandas string dtypes.

    Returns:
        None.
    """
    old = pd.DataFrame(
        {
            "mls_number": pd.Series(["MLS-1", "MLS-OLD"], dtype="object"),
            "zip_code": [90001.0, 91101.0],
            "street_number": [100.0, 200.0],
            "street_address": pd.Series(
                ["100 Main St", None],
                dtype="object",
            ),
            "city": pd.Series(["Los Angeles", None], dtype="object"),
            "full_street_address": pd.Series(
                [
                    "100 Main St, Los Angeles 90001",
                    "200 Oak Ave, Pasadena 91101",
                ],
                dtype="object",
            ),
            "listing_url": pd.Series(
                ["https://example.test/old", "https://example.test/legacy"],
                dtype="object",
            ),
            "latitude": [34.05, 34.15],
            "longitude": [-118.25, -118.15],
            "reported_as_inactive": pd.Series(["1", "0.0"], dtype="object"),
        }
    )
    new = pd.DataFrame(
        {
            "mls_number": pd.Series(["MLS-1"], dtype="str"),
            "zip_code": pd.Series(["90001"], dtype="str"),
            "street_number": pd.Series(["100"], dtype="str"),
            "street_address": pd.Series(["100 Main St"], dtype="str"),
            "city": pd.Series(["Los Angeles"], dtype="str"),
            "full_street_address": pd.Series(
                ["100 Main St, Los Angeles 90001"],
                dtype="str",
            ),
            "listing_url": pd.Series([None], dtype="str"),
            "scrape_status": pd.Series(["failed"], dtype="str"),
            "geocode_status": pd.Series(["failed"], dtype="str"),
            "image_status": pd.Series(["failed"], dtype="str"),
            "latitude": [None],
            "longitude": [None],
        }
    )

    merged = merge_listing_dataframes(new, old)
    merged = reconstruct_missing_address_components(merged)
    merged["reported_as_inactive"] = normalize_reported_inactive_flags(
        merged["reported_as_inactive"]
    )
    merged = merged.set_index("mls_number")

    assert merged.at["MLS-1", "listing_url"] == "https://example.test/old"
    assert merged.at["MLS-1", "latitude"] == pytest.approx(34.05)
    assert merged.at["MLS-1", "reported_as_inactive"]
    assert merged.at["MLS-OLD", "street_address"] == "200 Oak Ave"
    assert merged.at["MLS-OLD", "city"] == "Pasadena"
    assert merged.at["MLS-OLD", "zip_code"] == "91101"


def test_changed_address_and_photo_invalidate_failed_enrichment() -> None:
    """Verify that changed address and photo invalidate failed enrichment.

    Changed address or photo fingerprints must allow previously failed work to retry.

    Returns:
        None.
    """
    old_address = "100 Main St, Los Angeles 90001"
    new_address = "900 New St, Los Angeles 90002"
    old = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "full_street_address": old_address,
                # Legacy rows may have the new hash column but no populated value.
                "geocode_address_hash": None,
                "latitude": 34.05,
                "longitude": -118.25,
                "mls_photo": "https://ik.example.test/old.jpg",
                "image_source_hash": photo_fingerprint(
                    "https://images.example.test/old.jpg"
                ),
            }
        ]
    )
    new = pd.DataFrame(
        [
            {
                "mls_number": "MLS-1",
                "full_street_address": new_address,
                "geocode_address_hash": address_fingerprint(new_address),
                "geocode_status": "failed",
                "latitude": None,
                "longitude": None,
                "image_status": "failed",
                "mls_photo": None,
                "image_source_hash": photo_fingerprint(
                    "https://images.example.test/new.jpg"
                ),
            }
        ]
    )

    merged = merge_listing_dataframes(new, old).set_index("mls_number")

    assert pd.isna(merged.at["MLS-1", "latitude"])
    assert pd.isna(merged.at["MLS-1", "longitude"])
    assert pd.isna(merged.at["MLS-1", "mls_photo"])


@pytest.mark.parametrize("source_type, agency_type, bhhs_type, expected, bhhs_count", [
    (None, "SFR", None, "Single Family Residence", 0),
    ("Unknown", None, "Condominium", "Condominium", 1),
    ("", None, None, "", 1),
    ("Apartment", "SFR", None, "Apartment", 0),
    ("Loft", "Condominium", None, "Loft", 0),
    ("Stock Cooperative", "Condominium", None, "Stock Cooperative", 0),
    ("Own Your Own", "Single Family", None, "Own Your Own", 0),
])
def test_missing_subtype_enrichment_and_resume(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_type: str | None,
    agency_type: str | None,
    bhhs_type: str | None,
    expected: str,
    bhhs_count: int,
) -> None:
    """Fill missing types while retaining source types and cached provider attempts.

    Resume must restore a recovered subtype without repeating provider lookups,
    including when an earlier attempt found no explicit type.

    Args:
        monkeypatch: Fixture for substituting the service calls used by this test.
        tmp_path: Temporary directory for the listing and checkpoint databases.
        source_type: Subtype present in the incoming listing row.
        agency_type: Subtype returned by the primary provider.
        bhhs_type: Subtype returned by the fallback provider.
        expected: Subtype expected after enrichment.
        bhhs_count: Expected number of requests to the fallback provider.

    Returns:
        None.
    """
    agency_calls = []
    bhhs_calls = []

    def agency(*args: object, **kwargs: object) -> tuple[pd.Timestamp, str, str, str | None]:
        """Return a complete primary listing with a controlled type.

        Tracking calls detects repeated requests during checkpoint reuse.

        Args:
            *args: Positional arguments from the provider request.
            **kwargs: Keyword arguments from the provider request.

        Returns:
            Complete listing details with the configured primary subtype.
        """
        agency_calls.append(args)
        return pd.Timestamp("2026-07-20"), "https://example.test/listing", "https://example.test/photo", agency_type

    def bhhs(**kwargs: object) -> tuple[None, None, None, str | None]:
        """Supply only the fallback subtype.

        The primary provider already supplied all other listing fields.

        Args:
            **kwargs: Keyword arguments from the provider request.

        Returns:
            Fallback subtype without unrelated listing details.
        """
        bhhs_calls.append(kwargs)
        return None, None, None, bhhs_type

    monkeypatch.setattr("functions.dataframe_utils.fetch_the_agency_data", agency)
    monkeypatch.setattr("functions.dataframe_utils.webscrape_bhhs", bhhs)
    monkeypatch.setattr("functions.dataframe_utils.imagekit_transform", lambda *args, **kwargs: "https://example.test/uploaded")
    store = ListingCheckpointStore(tmp_path / "subtype.sqlite", listing_type="buy")
    source = pd.DataFrame([{"mls_number": "MLS-1", "subtype": source_type}])
    for _ in range(2):
        enriched = update_dataframe_with_listing_data(source.copy(), object(), listing_type="buy", checkpoint_store=store)
        assert enriched.loc[0, "subtype"] == expected
    assert len(agency_calls) == 1
    assert len(bhhs_calls) == bhhs_count
