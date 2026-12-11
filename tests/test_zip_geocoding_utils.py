from pathlib import Path

import pandas as pd
import pytest

from functions import zip_geocoding_utils as geocoding


class FakeNominatimResponse:
    def __init__(self, payload: list[dict]) -> None:
        """Initialize the instance.

        The fake response starts with isolated request state for each test.

        Args:
            payload: Structured request, listing, or artifact payload to validate or summarize.

        Returns:
            None.
        """
        self._payload = payload

    def raise_for_status(self) -> None:
        """Handle raise for status.

        The stub matches requests behavior so production retry code sees the expected exception path.

        Returns:
            None.
        """
        return None

    def json(self) -> list[dict]:
        """Handle json.

        The configured payload lets tests vary geocoder and crosswalk response shapes.

        Returns:
            The stored JSON payload.
        """
        return self._payload


def _zip_feature(
    zip_code: str,
    *,
    west: float,
    south: float,
    east: float,
    north: float,
) -> dict:
    """Build a rectangular ZIP polygon fixture.

    The fixture keeps polygon containment tests independent from external ZIP boundary files.

    Args:
        zip_code: Five-digit ZIP code identifying the service area.
        west: Western longitude of the rectangular test feature.
        south: Southern latitude of the rectangular test feature.
        east: Eastern longitude of the rectangular test feature.
        north: Northern latitude of the rectangular test feature.

    Returns:
        A rectangular GeoJSON feature for the requested ZIP code.
    """
    return {
        "type": "Feature",
        "properties": {"ZIPCODE": zip_code},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[
                [west, south],
                [east, south],
                [east, north],
                [west, north],
                [west, south],
            ]],
        },
    }


def test_normalize_place_query_defaults_unqualified_places_to_california() -> None:
    """Verify that normalize place query defaults unqualified places to california.

    The app serves one region, so unqualified place names should not resolve across the country.

    Returns:
        None.
    """
    assert geocoding._normalize_place_query("Chinatown") == "Chinatown, CA"
    assert geocoding._normalize_place_query("Canoga Park") == "Canoga Park, CA"
    assert (
        geocoding._normalize_place_query("1910 S Union St #1073, Anaheim 92805")
        == "1910 S Union St #1073, Anaheim 92805, CA"
    )
    assert geocoding._normalize_place_query("Chinatown, CA") == "Chinatown, CA"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("111 S Grand Ave, Los Angeles, CA", "los angeles"),
        ("1910 S Union St #1073, Anaheim 92805", "anaheim"),
        ("100 Main St, Apt 4, Pasadena, CA", "pasadena"),
        ("100 Main St, # 4, Pasadena, CA", "pasadena"),
        ("100 Main St, CA 90210", None),
        ("100 Main St, Los Angeles County, CA", None),
        ("Venice, CA", None),
    ],
)
def test_query_requested_locality_extracts_address_qualifier(
    query: str,
    expected: str | None,
) -> None:
    """Verify that query requested locality extracts address qualifier.

    Address locality must be retained to prevent a nearby city from winning a place match.

    Args:
        query: User-entered place query being parsed or resolved.
        expected: Expected normalized output for the parametrized test case.

    Returns:
        None.
    """
    assert geocoding._query_requested_locality(query) == expected


def test_service_area_priority_includes_direct_la_neighboring_counties() -> None:
    """Verify that service area priority includes direct la neighboring counties.

    Neighboring counties are valid service areas even when a query names Los Angeles broadly.

    Returns:
        None.
    """
    assert geocoding._service_area_priority({"address": {"county": "Los Angeles County"}}) == 0
    assert geocoding._service_area_priority({"address": {"county": "Orange County"}}) == 1
    assert geocoding._service_area_priority({"address": {"county": "Ventura County"}}) == 2
    assert geocoding._service_area_priority({"address": {"county": "San Bernardino County"}}) == 3
    assert geocoding._service_area_priority({"address": {"county": "Kern County"}}) == 4
    assert (
        geocoding._service_area_priority({"address": {"county": "Riverside County"}})
        == len(geocoding._SERVICE_AREA_COUNTY_PRIORITIES)
    )


def test_get_zip_codes_for_place_returns_crosswalk_zips_without_polygons() -> None:
    """Verify that get zip codes for place returns crosswalk zips without polygons.

    A missing polygon should not erase a valid city-to-ZIP crosswalk result.

    Returns:
        None.
    """
    crosswalk = {
        "ANAHEIM": {"92805"},
        "SAN CLEMENTE": {"92672", "92673", "92674"},
    }

    assert geocoding.get_zip_codes_for_place("Anaheim", crosswalk) == {"92805"}
    assert geocoding.get_zip_codes_for_place("San Clemente, CA", crosswalk) == {
        "92672",
        "92673",
        "92674",
    }
    assert geocoding.get_zip_features_for_place("Anaheim", crosswalk, []) == []


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("90210", "90210"),
        ("90210-1234", "90210"),
        ("90210, CA", "90210"),
        ("90210 California", "90210"),
        ("Beverly Hills 90210", None),
        ("100 Main St, 90210", None),
    ],
)
def test_explicit_zip_code_accepts_only_standalone_zip_queries(
    location: str,
    expected: str | None,
) -> None:
    """Verify that explicit zip code accepts only standalone zip queries.

    ZIP extraction must not reinterpret a street address containing digits as a ZIP search.

    Args:
        location: Place, address, or geocoder result being resolved.
        expected: Expected normalized output for the parametrized test case.

    Returns:
        None.
    """
    assert geocoding._explicit_zip_code(location) == expected


def test_resolve_locations_combines_tags_without_splitting_commas() -> None:
    """Verify that resolve locations combines tags without splitting commas.

    Tag boundaries are preserved because commas may belong inside a qualified place or address.

    Returns:
        None.
    """
    crosswalk = {
        "PASADENA": {"91101"},
        "GLENDALE": {"91201"},
    }
    polygons = [
        _zip_feature(
            "91101",
            west=-118.16,
            south=34.13,
            east=-118.14,
            north=34.16,
        ),
        _zip_feature(
            "91201",
            west=-118.28,
            south=34.15,
            east=-118.25,
            north=34.19,
        ),
    ]
    geocode_calls: list[str] = []

    def fake_geocode(location: str) -> None:
        """Handle fake geocode.

        Call recording verifies candidate ordering without making real geocoder requests.

        Args:
            location: Place, address, or geocoder result being resolved.

        Returns:
            None.
        """
        geocode_calls.append(location)
        return None

    payload, status = geocoding.resolve_locations_to_zip_boundaries(
        [" Pasadena, CA ", "<b>Glendale</b>", "pasadena, ca"],
        crosswalk,
        polygons,
        geocode=fake_geocode,
    )

    assert payload["zip_codes"] == ["91101", "91201"]
    assert [
        feature["properties"]["ZIPCODE"] for feature in payload["features"]
    ] == ["91101", "91201"]
    assert payload["error"] is None
    assert status == "Filtering by ZIP codes: 91101, 91201."
    assert geocode_calls == []


def test_resolve_locations_expands_obvious_comma_separated_list() -> None:
    """Treat three unqualified comma-separated places as separate locations.

    This preserves the user-facing shorthand for entering several places in
    one field when none of the commas belongs to a qualified address.

    Returns:
        None.
    """
    crosswalk = {
        "SILVER LAKE": {"90026"},
        "LOS FELIZ": {"90027"},
        "SOUTH PASADENA": {"91030"},
    }
    polygons = [
        _zip_feature("90026", west=0, south=0, east=1, north=1),
        _zip_feature("90027", west=1, south=0, east=2, north=1),
        _zip_feature("91030", west=2, south=0, east=3, north=1),
    ]

    payload, status = geocoding.resolve_locations_to_zip_boundaries(
        ["Silver Lake, Los Feliz, South Pasadena"],
        crosswalk,
        polygons,
        geocode=lambda location: pytest.fail(
            f"Comma-separated place should not be geocoded as one query: {location}"
        ),
    )

    assert payload["zip_codes"] == ["90026", "90027", "91030"]
    assert status == "Filtering by ZIP codes: 90026, 90027, 91030."


def test_resolve_locations_preserves_qualified_place_and_address_commas() -> None:
    """Do not reinterpret state-qualified places or addresses as lists.

    Their commas are part of a single location, so splitting them would send
    geocoding requests for incomplete fragments.

    Returns:
        None.
    """
    geocode_calls: list[str] = []

    def fake_geocode(location: str) -> None:
        """Capture unresolved queries without consulting the geocoder.

        Returning None lets the test focus on whether commas were preserved.

        Args:
            location: Location string forwarded to the geocoding fallback.

        Returns:
            None.
        """
        geocode_calls.append(location)
        return None

    geocoding.resolve_locations_to_zip_boundaries(
        ["Pasadena, CA", "100 Main St, Pasadena, CA"],
        {},
        [],
        geocode=fake_geocode,
    )

    assert geocode_calls == ["Pasadena, CA", "100 Main St, Pasadena, CA"]


def test_resolve_locations_reports_partial_failures_without_dropping_matches() -> None:
    """Verify that resolve locations reports partial failures without dropping matches.

    A usable boundary has no fatal error, so structured warnings are needed to
    stop the input from showing all-clear while another selected tag failed.

    Returns:
        None.
    """
    polygon = _zip_feature(
        "91101",
        west=-118.16,
        south=34.13,
        east=-118.14,
        north=34.16,
    )

    payload, status = geocoding.resolve_locations_to_zip_boundaries(
        ["Pasadena", "Atlantis"],
        {"PASADENA": {"91101"}},
        [polygon],
        geocode=lambda _location: None,
    )

    assert payload == {
        "zip_codes": ["91101"],
        "features": [polygon],
        "error": None,
        "warnings": ["Could not find a California location matching 'Atlantis'."],
    }
    assert status == (
        "Filtering by ZIP codes: 91101. "
        "Could not find a California location matching 'Atlantis'."
    )


def test_resolve_locations_expands_nearby_zips_for_each_tag() -> None:
    """Verify that resolve locations expands nearby zips for each tag.

    Nearby expansion is applied per selected tag so each location contributes its adjacent areas.

    Returns:
        None.
    """
    polygons = [
        _zip_feature(
            "91101",
            west=-118.16,
            south=34.13,
            east=-118.14,
            north=34.16,
        ),
        _zip_feature(
            "91102",
            west=-118.14,
            south=34.13,
            east=-118.12,
            north=34.16,
        ),
        _zip_feature(
            "91201",
            west=-118.28,
            south=34.15,
            east=-118.25,
            north=34.19,
        ),
        _zip_feature(
            "91202",
            west=-118.25,
            south=34.15,
            east=-118.22,
            north=34.19,
        ),
    ]
    payload, _status = geocoding.resolve_locations_to_zip_boundaries(
        ["Pasadena", "Glendale"],
        {"PASADENA": {"91101"}, "GLENDALE": {"91201"}},
        polygons,
        include_nearby=True,
        geocode=lambda _location: pytest.fail(
            "Crosswalk places should not require geocoding for adjacency"
        ),
    )

    assert payload["zip_codes"] == ["91101", "91102", "91201", "91202"]
    assert len(payload["features"]) == 4
    assert payload["error"] is None


def test_get_adjacent_zip_features_returns_only_one_touching_ring() -> None:
    """Verify that get adjacent zip features returns only one touching ring.

    Only the immediately touching ZIP ring is added to avoid unbounded geographic expansion.

    Returns:
        None.
    """
    polygons = [
        _zip_feature("90001", west=0, south=0, east=1, north=1),
        _zip_feature("90002", west=1, south=0, east=2, north=1),
        _zip_feature("90003", west=2, south=0, east=3, north=1),
        _zip_feature("90004", west=4, south=0, east=5, north=1),
    ]

    adjacent = geocoding.get_adjacent_zip_features([polygons[0]], polygons)

    assert [feature["properties"]["ZIPCODE"] for feature in adjacent] == [
        "90002"
    ]


def test_nearby_zip_adjacency_is_consistent_across_location_types() -> None:
    """Verify that nearby zip adjacency is consistent across location types.

    Place polygons and direct ZIP selections should use the same adjacency rule.

    Returns:
        None.
    """
    polygons = [
        _zip_feature(
            "90001",
            west=-118.30,
            south=34.00,
            east=-118.20,
            north=34.10,
        ),
        _zip_feature(
            "90002",
            west=-118.20,
            south=34.00,
            east=-118.10,
            north=34.10,
        ),
        _zip_feature(
            "90003",
            west=-118.10,
            south=34.00,
            east=-118.00,
            north=34.10,
        ),
    ]
    geocoded = {
        "Example neighborhood": {
            "lat": 34.05,
            "lon": -118.25,
            "query": "Example neighborhood, CA",
            "bbox": [33.9, 34.2, -118.4, -117.9],
            "display_name": "Example neighborhood, California",
        },
        "100 Example Ave": {
            "lat": 34.05,
            "lon": -118.25,
            "query": "100 Example Ave, CA",
            "bbox": [34.049, 34.051, -118.251, -118.249],
            "display_name": "100 Example Avenue, California",
        },
    }

    cases = [
        ("Example City", {"EXAMPLE CITY": {"90001"}}),
        ("90001", {}),
        ("Example neighborhood", {}),
        ("100 Example Ave", {}),
    ]
    for location, crosswalk in cases:
        payload, _status = geocoding.resolve_locations_to_zip_boundaries(
            [location],
            crosswalk,
            polygons,
            include_nearby=True,
            geocode=geocoded.get,
        )

        assert payload["zip_codes"] == ["90001", "90002"]
        assert [
            feature["properties"]["ZIPCODE"]
            for feature in payload["features"]
        ] == ["90001", "90002"]


def test_load_zip_place_crosswalk_skips_pandas_string_missing_values(
    tmp_path: Path,
) -> None:
    """Verify that load zip place crosswalk skips pandas string missing values.

    Pandas nullable strings can produce missing sentinels that must not become place keys.

    Args:
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    csv_path = tmp_path / "crosswalk.csv"
    pd.DataFrame(
        [
            {
                "USPS_ZIP_PREF_STATE": "CA",
                "USPS_ZIP_PREF_CITY": "Los Angeles",
                "ZIP": "90001",
            },
            {
                "USPS_ZIP_PREF_STATE": "CA",
                "USPS_ZIP_PREF_CITY": None,
                "ZIP": "90002",
            },
            {
                "USPS_ZIP_PREF_STATE": "CA",
                "USPS_ZIP_PREF_CITY": "Pasadena",
                "ZIP": None,
            },
        ]
    ).to_csv(csv_path, index=False)

    result = geocoding.load_zip_place_crosswalk(csv_path)

    assert result == {"LOS ANGELES": {"90001"}}


def test_geocode_place_cached_prefers_la_county_for_ambiguous_california_place(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that geocode place cached prefers la county for ambiguous california place.

    Ambiguous names should favor the app’s primary county when the address has no stronger locality.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    payload = [
        {
            "lat": "37.7943011",
            "lon": "-122.4063757",
            "class": "boundary",
            "type": "administrative",
            "addresstype": "neighbourhood",
            "importance": 0.48710517537975206,
            "display_name": "Chinatown, South of Market, San Francisco, California, United States",
            "address": {
                "neighbourhood": "Chinatown",
                "suburb": "South of Market",
                "city": "San Francisco",
                "state": "California",
                "ISO3166-2-lvl4": "US-CA",
                "country": "United States",
                "country_code": "us",
            },
            "boundingbox": ["37.7901561", "37.7980200", "-122.4102750", "-122.4040590"],
        },
        {
            "lat": "34.0638402",
            "lon": "-118.2358676",
            "class": "place",
            "type": "suburb",
            "addresstype": "suburb",
            "importance": 0.45602303152811446,
            "display_name": "Chinatown, Los Angeles, Los Angeles County, California, 90086, United States",
            "address": {
                "suburb": "Chinatown",
                "city": "Los Angeles",
                "county": "Los Angeles County",
                "state": "California",
                "ISO3166-2-lvl4": "US-CA",
                "postcode": "90086",
                "country": "United States",
                "country_code": "us",
            },
            "boundingbox": ["34.0438402", "34.0838402", "-118.2558676", "-118.2158676"],
        },
    ]
    calls = []

    def fake_get(url: str, params: dict, timeout: int, headers: dict) -> FakeNominatimResponse:
        """Handle fake get.

        The stub makes network inputs deterministic for cache and ZIP resolution tests.

        Args:
            url: URL requested, validated, or downloaded by the function.
            params: Query parameters included with the HTTP request.
            timeout: HTTP request timeout in seconds.
            headers: HTTP headers included with the request.

        Returns:
            An HTTP response containing the fake get.
        """
        calls.append({"url": url, "params": params.copy(), "timeout": timeout, "headers": headers})
        return FakeNominatimResponse(payload)

    monkeypatch.setattr(geocoding.requests, "get", fake_get)

    result = geocoding.geocode_place_cached("chinatown", cache_path=tmp_path / "place_cache.json")

    assert result is not None
    assert result["display_name"] == "Chinatown, Los Angeles, Los Angeles County, California, 90086, United States"
    assert result["lat"] == 34.0638402
    assert result["lon"] == -118.2358676
    assert calls[0]["params"]["q"] == "chinatown, CA"


def test_geocode_place_cached_keeps_exact_orange_county_address_ahead_of_la_county(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that geocode place cached keeps exact orange county address ahead of la county.

    An explicit exact Orange County address outranks the default Los Angeles preference.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    payload = [
        {
            "lat": "34.0505360",
            "lon": "-118.2478610",
            "class": "highway",
            "type": "residential",
            "addresstype": "road",
            "importance": 0.75,
            "display_name": "Union Street, Los Angeles, Los Angeles County, California, United States",
            "address": {
                "road": "Union Street",
                "city": "Los Angeles",
                "county": "Los Angeles County",
                "state": "California",
                "ISO3166-2-lvl4": "US-CA",
                "country": "United States",
                "country_code": "us",
            },
            "boundingbox": ["34.0455360", "34.0555360", "-118.2528610", "-118.2428610"],
        },
        {
            "lat": "33.8061200",
            "lon": "-117.9095340",
            "class": "building",
            "type": "apartments",
            "addresstype": "house",
            "importance": 0.2,
            "display_name": "1910, South Union Street, Platinum Triangle, Anaheim, Orange County, California, 92805, United States",
            "address": {
                "house_number": "1910",
                "road": "South Union Street",
                "city": "Anaheim",
                "county": "Orange County",
                "state": "California",
                "ISO3166-2-lvl4": "US-CA",
                "postcode": "92805",
                "country": "United States",
                "country_code": "us",
            },
            "boundingbox": ["33.8056200", "33.8066200", "-117.9100340", "-117.9090340"],
        },
    ]
    calls = []

    def fake_get(url: str, params: dict, timeout: int, headers: dict) -> FakeNominatimResponse:
        """Handle fake get.

        The stub makes network inputs deterministic for cache and ZIP resolution tests.

        Args:
            url: URL requested, validated, or downloaded by the function.
            params: Query parameters included with the HTTP request.
            timeout: HTTP request timeout in seconds.
            headers: HTTP headers included with the request.

        Returns:
            An HTTP response containing the fake get.
        """
        calls.append({"url": url, "params": params.copy(), "timeout": timeout, "headers": headers})
        return FakeNominatimResponse(payload)

    monkeypatch.setattr(geocoding.requests, "get", fake_get)

    result = geocoding.geocode_place_cached(
        "1910 S Union St #1073, Anaheim 92805",
        cache_path=tmp_path / "place_cache.json",
    )

    assert result is not None
    assert result["display_name"] == (
        "1910, South Union Street, Platinum Triangle, Anaheim, "
        "Orange County, California, 92805, United States"
    )
    assert result["lat"] == 33.80612
    assert result["lon"] == -117.909534
    assert calls[0]["params"]["q"] == "1910 S Union St #1073, Anaheim 92805, CA"


def test_geocode_place_cached_enforces_requested_city_for_la_county_address(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that geocode place cached enforces requested city for la county address.

    The requested city must agree with an address candidate before it is accepted.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    payload = [
        {
            "lat": "34.0858458",
            "lon": "-117.8723354",
            "class": "place",
            "type": "house",
            "addresstype": "house",
            "importance": 0.9,
            "display_name": (
                "111, South Grand Avenue, Covina, Los Angeles County, "
                "California, 91724, United States"
            ),
            "address": {
                "house_number": "111",
                "road": "South Grand Avenue",
                "town": "Covina",
                "county": "Los Angeles County",
                "state": "California",
                "postcode": "91724",
                "country_code": "us",
            },
            "boundingbox": [
                "34.0857958",
                "34.0858958",
                "-117.8723854",
                "-117.8722854",
            ],
        },
        {
            "lat": "34.0553450",
            "lon": "-118.2498450",
            "class": "place",
            "type": "house",
            "addresstype": "house",
            "importance": 0.1,
            "display_name": (
                "111, South Grand Avenue, Los Angeles, Los Angeles County, "
                "California, 90012, United States"
            ),
            "address": {
                "house_number": "111",
                "road": "South Grand Avenue",
                "city": "Los Angeles",
                "county": "Los Angeles County",
                "state": "California",
                "postcode": "90012",
                "country_code": "us",
            },
            "boundingbox": [
                "34.0552950",
                "34.0553950",
                "-118.2498950",
                "-118.2497950",
            ],
        },
    ]

    monkeypatch.setattr(
        geocoding.requests,
        "get",
        lambda *_args, **_kwargs: FakeNominatimResponse(payload),
    )

    result = geocoding.geocode_place_cached(
        "111 S Grand Ave, Los Angeles, CA",
        cache_path=tmp_path / "place_cache.json",
    )

    assert result is not None
    assert result["display_name"].startswith(
        "111, South Grand Avenue, Los Angeles,"
    )
    assert result["lat"] == 34.055345
    assert result["lon"] == -118.249845


def test_geocode_place_cached_rejects_candidates_from_wrong_requested_city(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify that geocode place cached rejects candidates from wrong requested city.

    A geographically close result is still wrong when it belongs to another requested city.

    Args:
        monkeypatch: Pytest fixture used to replace dependencies during the test.
        tmp_path: Temporary directory supplied by pytest.

    Returns:
        None.
    """
    payload = [
        {
            "lat": "34.0858458",
            "lon": "-117.8723354",
            "class": "place",
            "type": "house",
            "addresstype": "house",
            "importance": 0.9,
            "display_name": (
                "111, South Grand Avenue, Covina, Los Angeles County, "
                "California, 91724, United States"
            ),
            "address": {
                "house_number": "111",
                "road": "South Grand Avenue",
                "town": "Covina",
                "county": "Los Angeles County",
                "state": "California",
                "postcode": "91724",
                "country_code": "us",
            },
            "boundingbox": [
                "34.0857958",
                "34.0858958",
                "-117.8723854",
                "-117.8722854",
            ],
        }
    ]

    monkeypatch.setattr(
        geocoding.requests,
        "get",
        lambda *_args, **_kwargs: FakeNominatimResponse(payload),
    )

    assert (
        geocoding.geocode_place_cached(
            "111 S Grand Ave, Los Angeles, CA",
            cache_path=tmp_path / "place_cache.json",
        )
        is None
    )


@pytest.mark.parametrize(
    ("district", "matches"),
    [("North Hollywood", True), ("West Hollywood", False)],
)
def test_geocode_place_cached_matches_neighborhood_council_district(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, district: str, matches: bool
) -> None:
    """Accept the district label only when its neighborhood matches the query.

    Nominatim uses the council district label for some street-level results.

    Args:
        monkeypatch: Fixture that supplies a stubbed Nominatim response.
        tmp_path: Directory for an isolated place cache.
        district: Neighborhood name in the result's council district label.
        matches: Whether the result should satisfy the North Hollywood query.

    Returns:
        None.
    """
    payload = [
        {
            "lat": "34.158",
            "lon": "-118.366",
            "display_name": (
                f"4824, Craner Avenue, {district} Neighborhood Council District, "
                "Los Angeles, California, 91601, United States"
            ),
        }
    ]
    monkeypatch.setattr(
        geocoding.requests,
        "get",
        lambda *_args, **_kwargs: FakeNominatimResponse(payload),
    )

    result = geocoding.geocode_place_cached(
        "4824 Craner Ave, North Hollywood, CA 91601",
        cache_path=tmp_path / "place_cache.json",
    )

    assert (result is not None) is matches
