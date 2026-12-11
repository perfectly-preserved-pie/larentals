from functions.normalization_utils import normalize_subtype
from bs4 import BeautifulSoup
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from loguru import logger
from typing import Tuple, Optional
from collections.abc import Callable
import os
import json
import pandas as pd
import re
import requests
import time
import random
import threading
from urllib.parse import urlencode, urlparse


# Listing sites rate-limit aggressively.  Keep this state at module level so all
# pipeline calls in a process share both a request cadence and a server-directed
# cooldown.  These values can be adjusted by deployment configuration without
# changing call sites.
REQUEST_INTERVAL_SECONDS = 5.0
MAX_RETRY_ATTEMPTS = 5
MAX_RETRY_DELAY_SECONDS = 120.0
TRANSPORT_FAILURE_THRESHOLD = 3
HOST_CIRCUIT_OPEN_SECONDS = 15 * 60.0
AGENCY_SEARCH_HOST = "search-service.idcrealestate.com"
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_rate_limit_lock = threading.Lock()
_next_request_at: dict[str, float] = {}
_cooldown_until: dict[str, float] = {}
_transport_failures: dict[str, int] = {}
_circuit_open_until: dict[str, float] = {}


class HostCircuitOpen(requests.ConnectionError):
    """Raised when requests to a repeatedly failing host are temporarily paused."""


def _retry_after_seconds(response: requests.Response) -> Optional[float]:
    """Return a non-negative Retry-After value, if the server supplied one.

    Invalid or negative header values are ignored so cooldowns remain safe to schedule.

    Args:
        response: HTTP response being validated or summarized.

    Returns:
        The server-requested retry delay in seconds, or ``None`` when absent.
    """
    value = response.headers.get("Retry-After")
    if not value:
        return None

    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, IndexError, OverflowError):
            logger.warning(f"Ignoring invalid Retry-After header: {value!r}")
            return None


def _wait_for_request_slot(host: str) -> None:
    """Reserve the next request slot while honoring any shared cooldown.

    A shared slot prevents concurrent workers from exceeding the host request cadence.

    Args:
        host: Network host whose request or circuit-breaker state is being managed.

    Returns:
        None.
    """
    with _rate_limit_lock:
        now = time.monotonic()
        request_at = max(now, _next_request_at.get(host, now), _cooldown_until.get(host, now))
        _next_request_at[host] = request_at + REQUEST_INTERVAL_SECONDS

    delay = request_at - now
    if delay > 0:
        logger.debug(f"Pacing request to {host}; waiting {delay:.1f}s.")
        time.sleep(delay)


def _set_cooldown(host: str, delay: float) -> None:
    """Handle set cooldown.

    Persisting the host-wide delay prevents other rows from immediately repeating a throttled request.

    Args:
        host: Network host whose request or circuit-breaker state is being managed.
        delay: Cooldown duration in seconds.

    Returns:
        None.
    """
    with _rate_limit_lock:
        _cooldown_until[host] = max(
            _cooldown_until.get(host, 0.0), time.monotonic() + delay
        )


def agency_circuit_pause_remaining() -> float:
    """Return the remaining Agency cooldown in seconds, or zero if it can be probed.

    Bulk status checks use the deadline to retry an unresolved listing without
    sending traffic while the shared request circuit is open.

    Returns:
        Seconds until another Agency request may be attempted, clamped to zero.
    """
    with _rate_limit_lock:
        return max(0.0, _circuit_open_until.get(AGENCY_SEARCH_HOST, 0.0) - time.monotonic())


def _raise_if_circuit_open(host: str) -> None:
    """Handle raise if circuit open.

    Fail-fast behavior avoids repeated requests while the host circuit is known to be unavailable.

    Args:
        host: Network host whose request or circuit-breaker state is being managed.

    Returns:
        None.

    Raises:
        HostCircuitOpen: If the operation cannot be completed.
    """
    with _rate_limit_lock:
        remaining = _circuit_open_until.get(host, 0.0) - time.monotonic()

    if remaining > 0:
        raise HostCircuitOpen(
            f"Requests to {host} are paused for another {remaining:.0f}s "
            "after repeated host failures"
        )


def _record_transport_failure(host: str, error: requests.RequestException) -> int:
    """Track a transport failure, returning its consecutive host failure count.

    Consecutive failures are tracked per host to decide when its circuit should open.

    Args:
        host: Network host whose request or circuit-breaker state is being managed.
        error: Transport exception recorded for the host circuit breaker.

    Returns:
        The host's updated consecutive transport-failure count.

    Raises:
        HostCircuitOpen: If the operation cannot be completed.
    """
    with _rate_limit_lock:
        failures = _transport_failures.get(host, 0) + 1
        _transport_failures[host] = failures
        if failures < TRANSPORT_FAILURE_THRESHOLD:
            return failures

        _circuit_open_until[host] = time.monotonic() + HOST_CIRCUIT_OPEN_SECONDS

    logger.warning(
        f"Pausing requests to {host} for {HOST_CIRCUIT_OPEN_SECONDS:.0f}s after "
        f"{failures} consecutive connection failures; callers should use a fallback. "
        f"Last error: {error}"
    )
    raise HostCircuitOpen(
        f"Requests to {host} paused after {failures} consecutive connection failures"
    ) from error


def _record_request_success(host: str) -> None:
    """Handle record request success.

    A successful response resets host failure state for later requests.

    Args:
        host: Network host whose request or circuit-breaker state is being managed.

    Returns:
        None.
    """
    with _rate_limit_lock:
        _transport_failures.pop(host, None)
        _circuit_open_until.pop(host, None)


def get_with_backoff(url: str, *, headers: dict, timeout: float = 5.0) -> requests.Response:
    """Perform a safe GET with host pacing and bounded retries.

    A 429 honors ``Retry-After`` (seconds or an HTTP date). Otherwise retries
    use exponential backoff with jitter, avoiding synchronized retry bursts.
    Persistent rate limiting opens the host circuit so subsequent rows can use
    a fallback immediately. The final response is returned to preserve existing
    callers' ``raise_for_status`` behavior and error handling.

    Args:
        url: URL requested, validated, or downloaded by the function.
        headers: HTTP headers included with the request.
        timeout: HTTP request timeout in seconds.

    Returns:
        The final HTTP response received after any retries.
    """
    host = urlparse(url).netloc.lower()
    response: Optional[requests.Response] = None

    for attempt in range(MAX_RETRY_ATTEMPTS):
        _raise_if_circuit_open(host)
        _wait_for_request_slot(host)
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as error:
            failures = _record_transport_failure(host, error)
            if attempt == MAX_RETRY_ATTEMPTS - 1:
                raise
            delay = min(MAX_RETRY_DELAY_SECONDS, random.uniform(1.0, 2 ** (attempt + 1)))
            logger.warning(
                f"Request to {host} failed ({error}); retrying in {delay:.1f}s "
                f"(request attempt {attempt + 1}/{MAX_RETRY_ATTEMPTS}; "
                f"consecutive transport failure "
                f"{failures}/{TRANSPORT_FAILURE_THRESHOLD})."
            )
            _set_cooldown(host, delay)
            time.sleep(delay)
            continue

        _record_request_success(host)
        if response.status_code not in RETRYABLE_STATUS_CODES:
            return response

        if attempt == MAX_RETRY_ATTEMPTS - 1:
            if response.status_code == 429:
                with _rate_limit_lock:
                    _circuit_open_until[host] = (
                        time.monotonic() + HOST_CIRCUIT_OPEN_SECONDS
                    )
                logger.warning(
                    f"Pausing requests to {host} for "
                    f"{HOST_CIRCUIT_OPEN_SECONDS:.0f}s after persistent HTTP 429 "
                    "responses; callers should use a fallback."
                )
            return response

        retry_after = _retry_after_seconds(response)
        # Retry-After is an explicit server instruction and must not be shortened.
        # The cap applies only to client-selected exponential backoff.
        delay = (
            retry_after
            if retry_after is not None
            else min(MAX_RETRY_DELAY_SECONDS, random.uniform(1.0, 2 ** (attempt + 1)))
        )
        logger.warning(
            f"HTTP {response.status_code} from {host}; retrying in {delay:.1f}s "
            f"(attempt {attempt + 1}/{MAX_RETRY_ATTEMPTS})."
        )
        _set_cooldown(host, delay)
        response.close()
        time.sleep(delay)

    # The loop always returns a response or raises, but keeps type checkers and
    # future edits honest.
    assert response is not None
    return response

def check_expired_listing_bhhs(url: str, mls_number: str) -> bool | None:
    """Checks if a BHHS listing has expired by looking for a specific message on the page.

    Only the provider's explicit inactive message marks a listing expired. A
    timeout or blocked host returns an unknown result so the pipeline can retry
    later.

    Parameters:
    url (str): The URL of the listing to check.
    mls_number: The MLS number of the listing.

    Returns:
    bool | None: True for the provider's inactive notice, False when absent,
    or None when the provider could not be checked.
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate, br, zstd',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Pragma': 'no-cache',
        'Cache-Control': 'no-cache',
    }
    try:
        response = get_with_backoff(url, headers=headers)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, 'html.parser')

        # Look for the message indicating the listing is no longer active
        description_div = soup.find('div', class_='page-description')
        if description_div:
            description_text = " ".join(description_div.text.split())
            if "We're sorry, the listing you are looking for is no longer active." in description_text:
                return True
        return False

    except HostCircuitOpen:
        logger.debug(f"Skipping BHHS expiration check for MLS {mls_number}; host circuit is open.")
    except requests.Timeout:
        logger.warning(f"Timeout occurred while checking if the listing for {mls_number} has expired.")
    except requests.HTTPError as e:
        logger.error(f"HTTP error occurred for MLS {mls_number}: {e}")
    except Exception as e:
        logger.error(f"An unexpected error occurred for MLS {mls_number}: {e}")

    # Do not represent an unavailable provider as an active listing. Callers
    # leave this result uncached and retry it on a later pipeline run.
    return None

def _agency_board_code(listing_url: str, default: str) -> str:
    """Extract The Agency's board code from one of its public listing URLs.

    The board code is derived from supported URL paths rather than guessed from the listing identifier.

    Args:
        listing_url: Saved The Agency listing URL.
        default: Board code used when the URL does not include one.

    Returns:
        The extracted or default board code.
    """
    match = re.search(
        r"theagencyre\.com/[^/]+/(?P<board_code>[a-z0-9_]+)/",
        listing_url or "",
        flags=re.IGNORECASE,
    )
    return match.group("board_code") if match else default


def _agency_headers() -> dict[str, str]:
    """Return headers used by The Agency's public listing search client.

    Consistent headers let The Agency client share the same request behavior across endpoints.

    Returns:
        HTTP headers for an Agency listing request.
    """
    return {
        "User-Agent": "Mozilla/5.0",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.5",
        "Content-Type": "application/json",
        "Referer": "https://www.theagencyre.com/",
        "X-Tenant": "QUdZfFBST0R8Q09NUEFOWXwx",
        "Origin": "https://www.theagencyre.com",
        "Connection": "keep-alive",
    }


def _agency_result_is_inactive(data: object) -> bool | None:
    """Interpret active and off-market records returned by The Agency.

    Off-market statuses are filtered before provider results are merged into current listings.

    Args:
        data: Decoded Agency JSON response.

    Returns:
        True for an inactive record, False for an active record, or None when unknown.
    """
    if not isinstance(data, dict):
        return None

    if data.get("IsOffMarket") is True or data.get("IsSold") is True:
        return True

    status = str(data.get("Status") or data.get("ListingStatus") or "").strip().lower()
    if status in {
        "cancelled",
        "canceled",
        "closed",
        "expired",
        "leased",
        "off market",
        "rented",
        "sold",
        "withdrawn",
    }:
        return True
    if status:
        return False
    return None


def check_expired_listing_theagency(
    listing_url: str,
    mls_number: str,
    board_code: str = "clr",
    *,
    on_detail: Callable[[dict | None], None] | None = None,
) -> bool | None:
    """Check The Agency's active and off-market indexes for an MLS listing.

    The off-market endpoint contains expired, withdrawn, leased, and sold
    records; it does not consistently expose an ``IsSold`` key. An active
    lookup is therefore attempted first, followed by the off-market lookup.
    An optional consumer receives each decoded detail object so the inventory
    pass can recover subtypes from these same requests. A missing active record
    sends None, preventing a redundant detail lookup after an HTTP 404.

    Args:
        listing_url: Saved listing URL used to infer the board code.
        mls_number: MLS identifier whose status is being checked.
        board_code: Default board code when the URL does not contain one.
        on_detail: Consumer for decoded details, or None when the active record is absent.

    Returns:
        True if the listing is inactive, False if active, or None if unknown.

    Raises:
        HostCircuitOpen: The request circuit blocked the status lookup.
    """
    board_code = _agency_board_code(listing_url, board_code)
    base_url = f"https://{AGENCY_SEARCH_HOST}/api/property/en_US/d4"
    headers = _agency_headers()

    try:
        active_response = get_with_backoff(
            f"{base_url}/detail/{board_code}/{mls_number}",
            headers=headers,
        )
        if active_response.status_code != 404:
            active_response.raise_for_status()
            data = _decode_agency_detail(active_response.json())
            if on_detail is not None:
                on_detail(data)
            result = _agency_result_is_inactive(data)
            if result is not None:
                return result
        elif on_detail is not None:
            on_detail(None)

        off_market_response = get_with_backoff(
            f"{base_url}/sold-detail/{board_code}/{mls_number}",
            headers=headers,
        )
        if off_market_response.status_code == 404:
            logger.debug(
                f"The Agency has no active or off-market record for MLS {mls_number}."
            )
            return None
        off_market_response.raise_for_status()
        data = _decode_agency_detail(off_market_response.json())
        if on_detail is not None:
            on_detail(data)
        result = _agency_result_is_inactive(data)
        if result:
            logger.debug(f"The Agency reports MLS {mls_number} as inactive.")
        return result

    except HostCircuitOpen:
        raise
    except requests.HTTPError as error:
        code = error.response.status_code if error.response is not None else "Unknown"
        logger.error(f"HTTP {code} error for MLS {mls_number}: {error}")
    except requests.RequestException as error:
        logger.error(f"Network error checking MLS {mls_number}: {error}")
    except (TypeError, ValueError) as error:
        logger.error(f"Invalid Agency response checking MLS {mls_number}: {error}")

    return None


def _rentcast_address(full_street_address: str) -> str:
    """Add California to the project's ``street, city ZIP`` address format.

    California is added because the downstream address endpoint expects a state-qualified query.

    Args:
        full_street_address: Property address from the listing dataframe.

    Returns:
        Address formatted for RentCast's exact-address query.
    """
    address = " ".join(full_street_address.split())
    if re.search(r",\s*(?:CA|California)\s+\d{5}(?:-\d{4})?$", address, re.IGNORECASE):
        return address

    match = re.match(r"^(?P<prefix>.+,\s*[^,]+?)\s+(?P<zip>\d{5}(?:-\d{4})?)$", address)
    if not match:
        return address
    return f"{match.group('prefix')}, CA {match.group('zip')}"


def _rentcast_has_mls(records: object, mls_number: str) -> bool:
    """Return whether a RentCast response contains the exact MLS identifier.

    Exact MLS equality avoids treating a nearby or related response as the requested listing.

    Args:
        records: Decoded list of RentCast listing records.
        mls_number: Expected MLS identifier.

    Returns:
        Whether an exact normalized MLS identifier is present.
    """
    if not isinstance(records, list):
        return False
    expected = re.sub(r"\.0$", "", str(mls_number).strip()).casefold()
    return any(
        re.sub(r"\.0$", "", str(record.get("mlsNumber", "")).strip()).casefold()
        == expected
        for record in records
        if isinstance(record, dict)
    )


def check_expired_listing_rentcast(
    full_street_address: str,
    mls_number: str,
    listing_type: str,
    *,
    api_key: str | None = None,
) -> bool | None:
    """Use RentCast's public-source listing database as an optional fallback.

    Exact MLS matching prevents a new listing for the same address from being
    confused with the older MLS record. Missing results remain unknown because
    RentCast is broad-coverage public data, not the originating MLS.

    Args:
        full_street_address: Property address used for the exact-address query.
        mls_number: MLS identifier whose status is being checked.
        listing_type: Listing category, either ``buy`` or ``lease``.
        api_key: Optional RentCast key overriding ``RENTCAST_API_KEY``.

    Returns:
        True if inactive, False if active, or None when RentCast cannot confirm either.
    """
    api_key = api_key or os.getenv("RENTCAST_API_KEY")
    if (
        not api_key
        or not isinstance(full_street_address, str)
        or not full_street_address.strip()
    ):
        return None
    if listing_type not in {"buy", "lease"}:
        raise ValueError(f"Unsupported listing type for RentCast: {listing_type}")

    resource = "sale" if listing_type == "buy" else "rental/long-term"
    endpoint = f"https://api.rentcast.io/v1/listings/{resource}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "WhereToLive.LA listing-status checker",
        "X-Api-Key": api_key,
    }
    address = _rentcast_address(full_street_address)

    try:
        for status, inactive in (("Active", False), ("Inactive", True)):
            query = urlencode({"address": address, "status": status, "limit": 50})
            response = get_with_backoff(f"{endpoint}?{query}", headers=headers)
            response.raise_for_status()
            if _rentcast_has_mls(response.json(), mls_number):
                logger.debug(
                    f"RentCast reports MLS {mls_number} as {status.lower()}."
                )
                return inactive
    except HostCircuitOpen:
        logger.debug(
            f"Skipping RentCast expiration check for MLS {mls_number}; "
            "host circuit is open."
        )
    except requests.HTTPError as error:
        code = error.response.status_code if error.response is not None else "Unknown"
        logger.warning(f"RentCast returned HTTP {code} for MLS {mls_number}: {error}")
    except requests.RequestException as error:
        logger.warning(f"Network error checking RentCast for MLS {mls_number}: {error}")
    except (TypeError, ValueError) as error:
        logger.warning(f"Invalid RentCast response for MLS {mls_number}: {error}")

    return None

def listing_subtype(raw: object) -> Optional[str]:
    """Clean explicit provider types while rejecting missing and market categories.

    Residential identifies a market, not a home subtype, so accepting it would
    hide an unknown home type in the listing filters.

    Args:
        raw: Provider field that may contain an explicit home type.

    Returns:
        Canonical home subtype, or None if the provider did not supply one.
    """
    if not isinstance(raw, str) or raw.strip().lower() in {
        "", "unknown", "none", "null", "nan", "n/a", "residential",
        "residential lease", "residential income", "commercial", "land",
    }:
        return None
    return normalize_subtype(raw)


def extract_bhhs_subtype(soup: BeautifulSoup) -> Optional[str]:
    """Read an explicit property type label from the current BHHS response.

    Descriptions can mention other home types, so they are never used to guess
    a subtype. This lookup makes no additional detail-page request.

    Args:
        soup: Parsed BHHS listing details page.

    Returns:
        First usable subtype from an explicit property label, or None.
    """
    tokens = list(soup.stripped_strings)
    for index, token in enumerate(tokens):
        match = re.fullmatch(
            r"(?:property\s+sub\s*type|sub\s*type|property\s+type)(?:\s*:\s*(.*))?",
            token, re.IGNORECASE,
        )
        if match:
            raw = match.group(1) or (tokens[index + 1] if index + 1 < len(tokens) else "")
            subtype = listing_subtype(raw)
            if subtype:
                return subtype
    return None


def extract_listing_amenities(fields: list[dict]) -> dict[str, str | None]:
    """Read AC and dishwasher availability from explicit provider labels.

    Appliance lists are often incomplete, so omission of dishwasher stays
    unknown. Cooling must name an AC system; fans and heating alone do not
    establish AC. Descriptions are excluded because they can describe other units.

    Args:
        fields: Provider detail items with explicit Label and Value entries.

    Returns:
        Yes/No statuses for known amenities, with None for unreported features.
    """
    labeled: dict[str, list[str]] = {}
    for field in fields:
        label = str(field.get("Label", "")).strip().lower().rstrip(":")
        raw = field.get("Value")
        if raw is not None:
            labeled.setdefault(label, []).append(str(raw).strip())
    cooling = ", ".join(labeled.get("cooling", [])).lower()
    appliances = ", ".join(labeled.get("appliances", []) + labeled.get("equipment", [])).lower()
    ac = None
    if cooling.strip() in {"none", "no", "no cooling", "no air conditioning"}:
        ac = "No"
    elif not re.search(r"\b(no|without)\b", cooling) and re.search(r"\b(central|air conditioning|air conditioner|a/c|wall/window|window/wall|window unit|wall unit|mini.?split|ductless|heat pump)\b", cooling):
        ac = "Yes"
    dishwasher = None
    explicit = ", ".join(labeled.get("dishwasher", [])).lower()
    if explicit in {"no", "false", "0", "none"} or re.search(r"\bno dishwasher\b", appliances):
        dishwasher = "No"
    elif explicit in {"yes", "true", "1"} or (
        re.search(r"\bdishwasher\b", appliances)
        and not re.search(r"\bdishwasher\s+(hook.?up|ready|optional|not included|not available)\b", appliances)
    ):
        dishwasher = "Yes"
    elif appliances.strip() == "no appliances":
        dishwasher = "No"
    return {"has_ac": ac, "has_dishwasher": dishwasher}


def extract_bhhs_amenities(soup: BeautifulSoup) -> dict[str, str | None]:
    """Read labeled amenities from the BHHS response already fetched.

    Only dedicated labels qualify; free-form descriptions must not turn an
    omitted amenity into a confirmed feature. No extra page is fetched.

    Args:
        soup: Parsed fallback listing response.

    Returns:
        AC/dishwasher statuses inferred only from dedicated feature labels.
    """
    fields = []
    for label in soup.select("dt, th, .feature-label"):
        if label.get_text(strip=True).lower().rstrip(":") in {"cooling", "appliances", "equipment", "dishwasher"}:
            sibling = label.find_next_sibling()
            if sibling:
                fields.append({"Label": label.get_text(strip=True), "Value": sibling.get_text(" ", strip=True)})
    return extract_listing_amenities(fields)


def webscrape_bhhs(url: str, row_index: int, mls_number: str, total_rows: int) -> tuple[pd.Timestamp | None, str | None, str | None, str | None, dict[str, str | None]]:
    """Scrapes the BHHS website for listing details.

    The provider page is a fallback when the primary source lacks fields.
    Network failures and an open host circuit return empty values so one bad
    provider response does not stop the listing pipeline.

    Parameters:
    url (str): The URL of the listing to scrape.
    row_index (int): The current row index being processed.
    mls_number (str): The MLS number of the listing.
    total_rows (int): The total number of rows to process.

    Returns:
    tuple:
        - listed_date (pd.Timestamp): The listing date if found.
        - photo (str): The URL of the listing photo if found.
        - link (str): The detailed listing URL if found.
        - subtype (str): Normalized explicit property type if present.
        - amenities (dict): AC/dishwasher Yes/No statuses, or None when unknown.
        Returns empty fields and unknown amenities when the request fails.
    """
    logger.debug(
        f"Checking BHHS for MLS {mls_number} "
        f"({row_index + 1}/{total_rows})."
    )
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate, br, zstd',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Pragma': 'no-cache',
        'Cache-Control': 'no-cache',
    }
    try:
        response = get_with_backoff(url, headers=headers)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')

        # Initialize variables
        listed_date = None
        photo = None
        link = None

        # Extract the detailed listing URL
        link_tag = soup.find('a', class_='btn cab waves-effect waves-light btn-details show-listing-details')
        if link_tag and 'href' in link_tag.attrs:
            link = f"https://www.bhhscalifornia.com{link_tag['href']}"

        # Extract the photo URL
        photo_tag = soup.find('a', class_='show-listing-details')
        if photo_tag and photo_tag.find('img'):
            photo = photo_tag.find('img')['src']

        # Extract the listed date
        date_tag = soup.find('p', class_='summary-mlsnumber')
        if date_tag:
            listed_date_text = date_tag.text.split()[-1]
            listed_date = pd.Timestamp(listed_date_text)

        if listed_date is None and photo is None and link is None:
            logger.debug(f"BHHS returned no usable data for MLS {mls_number}.")

        return listed_date, photo, link, extract_bhhs_subtype(soup), extract_bhhs_amenities(soup)

    except HostCircuitOpen:
        logger.debug(f"Skipping BHHS scrape for MLS {mls_number}; host circuit is open.")
    except requests.HTTPError as e:
        logger.warning(f"HTTP error occurred while scraping BHHS page for {mls_number}: {e}")
    except Exception as e:
        logger.warning(f"Error scraping BHHS page for {mls_number}: {e}")

    return None, None, None, None, {"has_ac": None, "has_dishwasher": None}

def extract_street_name(full_street_address: str) -> Optional[str]:
    """Extracts the street name from a full street address.

    This function handles addresses with or without unit numbers and directional indicators.
    It splits the address to isolate the street name component.

    Args:
        full_street_address (str): The full street address (e.g., "118 S Cordova ST #B, ALHAMBRA 91801")

    Returns:
        Optional[str]: The extracted street name in lowercase if successful; otherwise, None.
    """
    # Split the address at the comma
    address_first_part = full_street_address.split(',')[0].strip()
    # Remove unit numbers (e.g., #A, #1/2)
    address_first_part = re.sub(r'#\S+', '', address_first_part)
    # Split the first part by spaces
    tokens = address_first_part.split()
    # Check if tokens are sufficient
    if len(tokens) >= 2:
        possible_direction = tokens[1].upper()
        if possible_direction in ['N', 'S', 'E', 'W', 'NE', 'NW', 'SE', 'SW']:
            # Direction present
            if len(tokens) >= 3:
                street_name = tokens[2]
            else:
                return None
        else:
            # No direction
            street_name = tokens[1]
        return street_name.lower()
    else:
        # Can't extract street name
        return None

def extract_zip_code(full_street_address: str) -> Optional[str]:
    """Extracts the ZIP code from a full street address.

    Uses regular expressions to find a 5-digit ZIP code, optionally handling ZIP+4 formats.

    Args:
        full_street_address (str): The full street address (e.g., "118 S Cordova ST #B, ALHAMBRA 91801")

    Returns:
        Optional[str]: The extracted ZIP code if successful; otherwise, None.
    """
    match = re.search(r'\b\d{5}(?:-\d{4})?\b', full_street_address)
    if match:
        return match.group()
    else:
        return None

def _decode_agency_detail(payload: object) -> dict:
    """Unwrap the Agency's optional JSON string around a listing object.

    Reject other JSON types so callers can retry invalid responses instead of
    recording them as successful lookups with no reported subtype or status.

    Args:
        payload: Decoded response object or an extra JSON string wrapper.

    Returns:
        Listing detail object. Invalid JSON and non-object payloads raise errors.
    """
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise ValueError("Agency returned a non-object listing payload")
    return payload


def fetch_agency_detail(mls_number: str, listing_url: str | None = None) -> dict:
    """Read an Agency detail object without converting failures to missing data.

    Backfills must distinguish a failed request from a successful response with
    no subtype so transient failures can be retried. Saved Agency URLs select
    the board; other URLs use CLR, the listing pipeline's default. The provider
    sometimes wraps its JSON object in a JSON string, so unwrap that once.

    Args:
        mls_number: MLS identifier to look up on the selected board.
        listing_url: Saved listing URL, when available, identifying its board.

    Returns:
        Decoded detail fields; HTTP, transport, and invalid JSON errors propagate.
    """
    board = _agency_board_code(listing_url or "", "clr")
    response = get_with_backoff(
        f"https://{AGENCY_SEARCH_HOST}/api/property/en_US/d4/detail/{board}/{mls_number}",
        headers=_agency_headers(),
    )
    response.raise_for_status()
    return _decode_agency_detail(response.json())


def _agency_detail_fields(payload: dict) -> list[dict]:
    """Read labeled detail items from either Agency container spelling.

    Empty and singleton containers occur alongside normal item lists. Ignore
    malformed items so they cannot discard usable subtype or amenity fields.

    Args:
        payload: Decoded Agency listing detail object.

    Returns:
        Dictionary items in the provider’s additional property information.
    """
    details = payload.get("AddtionalPropertyInfo", payload.get("AdditionalPropertyInfo")) or {}
    fields = (details.get("Item") or []) if isinstance(details, dict) else []
    if isinstance(fields, dict):
        fields = [fields]
    return [field for field in fields if isinstance(field, dict)] if isinstance(fields, list) else []


def extract_agency_subtype(payload: dict) -> str | None:
    """Prefer explicit subtypes over the Agency's broader property type.

    CLR responses commonly supply the home type in PropertyType or
    PropertyTypeLabel. Explicit subtype keys and labeled detail items win when
    present, preserving distinctions such as a townhouse within condominiums.
    Market categories, URL slugs, remarks, and architectural styles do not
    establish a subtype.

    Args:
        payload: Decoded Agency detail object from a successful request.

    Returns:
        Canonical home subtype, or None when no usable type is reported.
    """
    fields = _agency_detail_fields(payload)
    candidates = [payload.get(key) for key in (
        "PropertySubType", "PropertySubtype", "SubType", "Subtype",
    )]
    candidates.extend(
        field.get("Value") for field in fields
        if re.fullmatch(r"(?:property\s+)?sub\s*type", str(field.get("Label", "")).strip(), re.I)
    )
    candidates.extend(payload.get(key) for key in ("PropertyType", "PropertyTypeLabel"))
    return next((subtype for raw in candidates if (subtype := listing_subtype(raw))), None)


def fetch_the_agency_data(
    mls_number: str,
    row_index: int,
    total_rows: int,
) -> tuple[date | None, str | None, str | None, str | None, dict[str, str | None]]:
    """Fetches property data for a given MLS number from The Agency API.

    This is the primary detail source for the listing pipeline. Missing records
    or transport errors return empty fields so BHHS can fill what is available.
    Explicit subtype keys and labels take priority over PropertyType and its
    label; broad market categories are ignored. The shared detail reader handles
    both ordinary objects and the provider's double-encoded JSON responses.
    Amenity statuses use dedicated detail labels; omitted appliances stay unknown.

    Parameters:
    mls_number (str): The MLS number of the property to fetch.
    row_index (int): The row index for logging or debugging purposes.
    total_rows (int): Total rows being processed for progress indication.

    Returns:
    tuple:
        - The listing date (as a datetime.date object) if found; otherwise, None.
        - The detail URL of the property if found; otherwise, None.
        - The first property image URL if found; otherwise, None.
        - Normalized explicit property subtype if present; otherwise, None.
        - AC/dishwasher Yes/No statuses, or None when unknown.
    Returns empty fields and unknown amenities if the request fails.
    """
    logger.debug(f"Processing MLS {mls_number} ({row_index}/{total_rows})")

    try:
        data = fetch_agency_detail(mls_number)

        # Extract listing date
        list_date_str = data.get("ListDate", "")
        if list_date_str:
            try:
                list_date = datetime.fromisoformat(list_date_str).date()
            except ValueError as ve:
                logger.error(f"Date parsing error for MLS {mls_number}: {ve}")
                list_date = None
        else:
            list_date = None
        logger.debug(f"Listing Date for MLS {mls_number}: {list_date}")

        # Extract detail URL
        detail_url_path = data.get("DetailUrl", "")
        detail_url = f"https://www.theagencyre.com{detail_url_path}" if detail_url_path else None
        logger.debug(f"Detail URL for MLS {mls_number}: {detail_url}")

        # Extract image source from PhotosXml
        photos = data.get("PhotosXml", {}).get("Urls", {}).get("URL", [])
        # Ensure photos is always a list
        if isinstance(photos, str):
            photos = [photos]
        img_src = photos[0] if photos else None  # Get the first image URL
        if img_src:
            logger.debug(f"Image Source for MLS {mls_number}: {img_src}")
        else:
            logger.debug(f"No images found for MLS {mls_number}.")

        populated_fields = sum(
            value is not None for value in (list_date, detail_url, img_src)
        )
        logger.debug(
            f"The Agency returned {populated_fields}/3 fields for MLS "
            f"{mls_number}."
        )
        return list_date, detail_url, img_src, extract_agency_subtype(data), extract_listing_amenities(_agency_detail_fields(data))

    except HostCircuitOpen:
        logger.debug(f"Skipping Agency lookup for MLS {mls_number}; host circuit is open.")
    except requests.HTTPError as e:
        logger.error(f"HTTP error occurred while fetching MLS {mls_number}: {e}")
        #if e.response is not None:
            #logger.debug(f"Response content: {e.response.text}")
    except requests.RequestException as e:
        logger.error(f"Request error occurred while fetching MLS {mls_number}: {e}")
    except ValueError as e:
        logger.error(f"JSON decoding failed for MLS {mls_number}: {e}")
    except Exception as e:
        logger.error(f"An unexpected error occurred while fetching MLS {mls_number}: {e}")

    return None, None, None, None, {"has_ac": None, "has_dishwasher": None}

def update_hoa_fee(df: pd.DataFrame, mls_number: str) -> None:
    """Updates the HOA fee value for a given MLS number by scraping the HOA fee from the detailed listing webpage.
    Logs a message only when the HOA fee value changes.

    Parameters:
    df (pd.DataFrame): The DataFrame containing the listings.
    mls_number (str): The MLS number of the listing to update the HOA fee for.

    Returns:
        None.
    """
    # Define headers to mimic a browser request
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.3"
    }
    # Base URL for the main listing page
    main_url = f"https://www.bhhscalifornia.com/for-sale/{mls_number}-t_q;/"
    try:
        # Fetch the main listing page
        main_response = get_with_backoff(main_url, headers=headers)
        main_response.raise_for_status()
        main_soup = BeautifulSoup(main_response.text, 'html.parser')
        # Find the link to the details page
        link_tag = main_soup.find('a', attrs={'class': 'btn cab waves-effect waves-light btn-details show-listing-details'})
        if link_tag:
            # Construct the URL to the details page
            details_url = 'https://www.bhhscalifornia.com' + link_tag['href']
            # Fetch the details page
            details_response = get_with_backoff(details_url, headers=headers)
            details_response.raise_for_status()
            details_soup = BeautifulSoup(details_response.text, 'html.parser')
            # Look for the HOA fee within the details page
            hoa_fee_text = details_soup.find(string=re.compile(r'HOA Fee is \$[\d,]+\.?\d*'))
            if hoa_fee_text:
                # Extract and convert the HOA fee value
                hoa_fee_value = float(re.search(r'\$\s*([\d,]+\.?\d*)', hoa_fee_text).group(1).replace(',', ''))
                # Check if the 'hoa_fee' column exists and if the mls_number is in the DataFrame
                if 'hoa_fee' in df.columns and not df[df['mls_number'] == mls_number].empty:
                    old_hoa_fee = df.loc[df['mls_number'] == mls_number, 'hoa_fee'].iloc[0]
                    # Update the HOA fee in the DataFrame if the value has changed
                    if old_hoa_fee != hoa_fee_value:
                        df.loc[df['mls_number'] == mls_number, 'hoa_fee'] = hoa_fee_value
                        logger.success(f"HOA fee updated from {old_hoa_fee} to {hoa_fee_value} for MLS number {mls_number}.")
                    else:
                        logger.info(f"No update required. HOA fee for MLS number {mls_number} remains {old_hoa_fee}.")
                else:
                    # If the 'hoa_fee' column doesn't exist or the mls_number is not found, log the new value
                    df.loc[df['mls_number'] == mls_number, 'hoa_fee'] = hoa_fee_value
                    logger.success(f"HOA fee set to {hoa_fee_value} for MLS number {mls_number}.")
            else:
                logger.warning(f"HOA fee information not found in the details page for MLS number {mls_number}.")
        else:
            logger.warning(f"Details link not found on the main listing page for MLS number {mls_number}.")
    except requests.HTTPError as e:
        logger.error(f"HTTP error {e} occurred while trying to fetch data for MLS number {mls_number}.")
    except requests.ConnectionError as e:
        logger.error(f"Connection error {e} occurred while trying to fetch data for MLS number {mls_number}.")
    except requests.Timeout:
        logger.error(f"Timeout occurred while trying to fetch data for MLS number {mls_number}.")
    except requests.RequestException as e:
        logger.error(f"Request exception {e} occurred while trying to fetch data for MLS number {mls_number}.")
    except Exception as e:
        logger.error(f"An error occurred while trying to update HOA fee for MLS number {mls_number}: {e}.")

# Iterate over each MLS number in the DataFrame
#for mls_number in df['mls_number'].unique():
#    update_hoa_fee(df, mls_number)
