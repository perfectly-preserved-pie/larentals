from pathlib import Path


ANALYTICS_SOURCE = Path(
    "assets/js/clientside_callbacks/plausible_events.js"
).read_text(encoding="utf-8")
POPUP_SOURCE = Path("assets/js/popup.js").read_text(encoding="utf-8")
REPORT_SOURCE = Path("assets/js/report_listing.js").read_text(encoding="utf-8")
RESPONSIVE_FILTERS_SOURCE = Path(
    "assets/js/clientside_callbacks/responsive_filters.js"
).read_text(encoding="utf-8")


def test_product_events_are_instrumented() -> None:
    """Verify that the tracked product events still have emitters.

    The responsive filter panel emits its versioned section event directly.

    Returns:
        None.
    """
    expected_events = {
        "Filter Changed",
        "Layer Toggled",
        "Basemap Changed",
        "Listing Opened",
        "Listing Link Clicked",
        "School Filter Changed",
        "Report Listing Opened",
        "Report Listing Submitted",
    }

    for event_name in expected_events:
        assert f'"{event_name}"' in ANALYTICS_SOURCE
    assert 'trackFilterEvent("Filter Section Opened", page,' in RESPONSIVE_FILTERS_SOURCE


def test_listing_links_use_delegated_analytics_class() -> None:
    """Verify that both provider links use the popup's delegated click handler.

    The handler also recognizes property-records links and dispatches provider
    activations through their own analytics method.

    Returns:
        None.
    """
    assert POPUP_SOURCE.count('class="plausible-listing-link"') == 2
    assert 'closest(".plausible-listing-link, .listing-popup__property-records")' in POPUP_SOURCE
    assert 'addEventListener("click", trackListingLinkClick)' in POPUP_SOURCE
    assert 'addEventListener("auxclick", trackListingLinkClick)' in POPUP_SOURCE
    assert 'trackListingLinkClicked(activation)' in POPUP_SOURCE


def test_report_submission_tracks_only_after_success() -> None:
    """Verify that report submission tracks only after success.

    Failed submissions must not inflate completed-report analytics.

    Returns:
        None.
    """
    success_branch = REPORT_SOURCE.index("if (response.ok)")
    tracking_call = REPORT_SOURCE.index("trackReportListingSubmitted")
    success_message = REPORT_SOURCE.index("Your report has been submitted")

    assert success_branch < tracking_call < success_message


def test_analytics_payloads_do_not_reference_sensitive_listing_fields() -> None:
    """Verify that analytics payloads do not reference sensitive listing fields.

    Analytics should describe behavior without transmitting private listing data.

    Returns:
        None.
    """
    forbidden_property_names = {
        "address",
        "coordinates",
        "latitude",
        "longitude",
        "mls_number",
        "listing_url",
        "search_text",
    }

    for property_name in forbidden_property_names:
        assert property_name not in ANALYTICS_SOURCE


def test_filter_maps_use_only_semantic_categories() -> None:
    """Verify that filter maps use only semantic categories.

    Filter event values should be stable categories rather than user-entered data.

    Returns:
        None.
    """
    assert 'rental_price_slider: "monthly_rent"' in ANALYTICS_SOURCE
    assert 'list_price_slider: "list_price"' in ANALYTICS_SOURCE
    assert '"lease-zip-boundary-store": "location"' in ANALYTICS_SOURCE
    assert '"buy-zip-boundary-store": "location"' in ANALYTICS_SOURCE
    assert 'trackEvent("Filter Changed", { category: category })' in ANALYTICS_SOURCE
    assert 'trackFilterEvent("Location Added", page, { method })' in RESPONSIVE_FILTERS_SOURCE
    assert 'trackLocationAttempt(currentPage(), "suggestion_pointer")' in RESPONSIVE_FILTERS_SOURCE
    assert '"suggestion_keyboard"' in RESPONSIVE_FILTERS_SOURCE
    assert '"free_form_keyboard"' in RESPONSIVE_FILTERS_SOURCE
    assert 'trackLocationAttempt(page, "add_button")' in RESPONSIVE_FILTERS_SOURCE
    assert 'trackEvent?.("Location Removed"' in RESPONSIVE_FILTERS_SOURCE
    assert 'trackFilterEvent("Location Resolution Failed", page,' in RESPONSIVE_FILTERS_SOURCE
