import unittest
from collections.abc import Iterator
from unittest.mock import patch

import pandas as pd

import dash_mantine_components as dmc
from dash import dcc, html

from pages.component_factories import (
    CappedRangeBounds,
    build_isp_speed_components,
    build_location_filter_components,
    build_location_filter_status,
    build_location_input_feedback,
    build_location_suggestions,
    build_range_filter,
    build_subtype_filter,
    build_title_card,
    iqr_capped_range_bounds,
)
from pages.components import BuyComponents, LeaseComponents
from functions.distribution import attach_distribution


def _collect_components(component: object) -> Iterator[object]:
    """Handle collect components.

    Recursive collection lets smoke checks inspect controls nested inside cards and accordions.

    Args:
        component: Dash component or nested component collection to traverse.

    Yields:
        Values produced by the iterator.
    """
    if isinstance(component, (list, tuple)):
        for child in component:
            yield from _collect_components(child)
        return

    yield component
    children = getattr(component, "children", None)
    if children is not None:
        yield from _collect_components(children)


class ComponentsSmokeTest(unittest.TestCase):
    def test_currency_marks_keep_irregular_endpoints_clear(self) -> None:
        """Keep nearby regular ticks from crowding purchase and lease endpoints.

        Both price filters use the shared mark generator; preserve the exact
        endpoint while dropping only the interior tick that would overlap it.

        Returns:
            None.
        """
        for maximum, step, endpoint in (
            (1_050_000, 500_000, "$1.05M"),
            (10_500, 5_000, "$10.5k"),
        ):
            for capped in (False, True):
                with self.subTest(maximum=maximum, capped=capped):
                    bounds = CappedRangeBounds(
                        0, maximum + step if capped else maximum, capped,
                        maximum if capped else None,
                    )
                    self.assertEqual(
                        bounds.marks(currency=True, include_open_end=False, target_intervals=3),
                        {0: "$0", step: "$500k" if step == 500_000 else "$5k", maximum: endpoint},
                    )

    def test_distribution_callbacks_can_share_slider_id_with_unique_outputs(self) -> None:
        """Keep page-specific histogram outputs unique for shared slider IDs.

        Shared input IDs are valid when each page callback writes to separate outputs.

        Returns:
            None.
        """
        with patch("functions.distribution.clientside_callback") as register_callback:
            buy_strip = attach_distribution(
                slider_id="sqft_slider",
                series=pd.Series([500, 1000, 1500]),
                minimum=0,
                maximum=2000,
                suffix=" sq ft",
                distribution_id="sqft_buy",
            )
            lease_strip = attach_distribution(
                slider_id="sqft_slider",
                series=pd.Series([600, 1100, 1600]),
                minimum=0,
                maximum=2000,
                suffix=" sq ft",
                distribution_id="sqft_lease",
            )

        self.assertEqual(buy_strip.children[1].id, "sqft_buy_dist_lo")
        self.assertEqual(buy_strip.children[2].id, "sqft_buy_dist_hi")
        self.assertEqual(lease_strip.children[1].id, "sqft_lease_dist_lo")
        self.assertEqual(lease_strip.children[2].id, "sqft_lease_dist_hi")
        outputs = [
            call.args[index].component_id
            for call in register_callback.call_args_list
            for index in (1, 2)
        ]
        self.assertEqual(
            outputs,
            [
                "sqft_buy_dist_lo",
                "sqft_buy_dist_hi",
                "sqft_lease_dist_lo",
                "sqft_lease_dist_hi",
            ],
        )

    def test_location_feedback_keeps_partial_matches_in_error_state(self) -> None:
        """Keep unresolved chips visible as errors even when another chip matched.

        A usable boundary must not turn the whole input green when part of the
        requested location filter could not be applied.

        Returns:
            None.
        """
        warning = "Could not find Atlantis."
        error, success, state = build_location_input_feedback(
            {"zip_codes": ["90012"], "warnings": [warning]}, "Matched one ZIP."
        )
        self.assertEqual(error, warning)
        self.assertEqual(success, "")
        self.assertTrue(state.endswith("--error"))
        error, success, state = build_location_input_feedback(
            {"zip_codes": ["90012"]}, "Matched one ZIP."
        )
        self.assertEqual(error, "")
        self.assertEqual(success, "Location matched.")
        self.assertTrue(state.endswith("--success"))
        self.assertEqual(
            build_location_input_feedback({}, ""),
            ("", "", "location-filter-status location-filter-status--idle"),
        )

    def test_location_inputs_use_associated_labels(self) -> None:
        """Verify that location inputs use associated labels.

        Visible location fields need programmatic labels for screen-reader and browser autofill support.

        Returns:
            None.
        """
        for page_type in ("lease", "buy"):
            with self.subTest(page_type=page_type):
                component = build_location_filter_components(page_type)
                label, entry_row, help_text = component.children[:3]
                location_input, add_button = entry_row.children

                self.assertIsInstance(label, html.Label)
                self.assertEqual(label.htmlFor, f"{page_type}-location-input")
                self.assertIsInstance(location_input, dmc.TagsInput)
                props = location_input.to_plotly_json()["props"]
                self.assertEqual(props["value"], [])
                self.assertEqual(props["searchValue"], "")
                self.assertEqual(props["splitChars"], [";"])
                self.assertEqual(props["maxTags"], 5)
                self.assertEqual(
                    props["placeholder"],
                    "Search neighborhoods, cities, or ZIPs",
                )
                self.assertFalse(props["acceptValueOnBlur"])
                self.assertEqual(props["renderPill"], {"function": "renderLocationPill"})
                self.assertFalse(props["withPillsReorder"])
                self.assertIn("Los Feliz, CA", props["data"])
                self.assertIn("Silver Lake, CA", props["data"])
                self.assertIsInstance(add_button, html.Button)
                self.assertEqual(add_button.id, f"{page_type}-location-add-button")
                desktop_help, touch_help = help_text.children
                self.assertIn("press Enter", desktop_help.children)
                self.assertIn("tap Add", touch_help.children)
                self.assertNotIn("inputProps", props)
                self.assertNotIn("aria-label", props)

                feedback = component.children[3]
                status, resolving = feedback.children
                resolving_props = resolving.to_plotly_json()["props"]
                self.assertEqual(resolving_props["id"], f"{page_type}-location-resolving-status")
                self.assertEqual(resolving_props["style"], {"display": "none"})
                self.assertIn(
                    "Resolving locations",
                    "".join(
                        str(child)
                        for child in resolving.children
                    ),
                )
                status_props = status.to_plotly_json()["props"]
                self.assertEqual(status_props["role"], "status")
                self.assertEqual(status_props["aria-live"], "polite")
                self.assertEqual(status_props["aria-atomic"], "true")

    def test_location_suggestions_include_listing_places_and_zip_codes(self) -> None:
        """Build canonical suggestions from local listing values.

        Suggestions should reflect actual listing cities and ZIP codes, with
        duplicates and formatting differences normalized for the filter UI.

        Returns:
            None.
        """
        suggestions = build_location_suggestions(
            ["SILVER LAKE", "Pasadena", "#302, LONG BEACH", "BDPK", None],
            ["90026", "91030-1234", None],
        )

        self.assertIn("Silver Lake, CA", suggestions)
        self.assertIn("Pasadena, CA", suggestions)
        self.assertIn("Los Feliz, CA", suggestions)
        self.assertNotIn("#302, Long Beach, CA", suggestions)
        self.assertNotIn("Bdpk, CA", suggestions)
        self.assertEqual(suggestions[-2:], ["90026", "91030"])

    def test_short_location_status_stays_plain_text(self) -> None:
        """Verify that short location status stays plain text.

        Short status text should not create a popover that adds unnecessary interaction.

        Returns:
            None.
        """
        status = "Filtering by ZIP codes: 90027, 90039."

        rendered = build_location_filter_status(
            {"zip_codes": ["90027", "90039"]},
            status,
        )

        self.assertEqual(rendered, status)

    def test_long_location_status_puts_additional_zips_in_popover(self) -> None:
        """Verify that long location status puts additional zips in popover.

        Long ZIP lists are moved into a popover to keep the map toolbar compact.

        Returns:
            None.
        """
        zip_codes = ["90027", "90039", "90041", "90065", "91011", "91020"]
        status = (
            "Filtering by ZIP codes: 90027, 90039, 90041, 90065, 91011 "
            "+1 more. Could not find a California location matching 'Atlantis'."
        )

        rendered = build_location_filter_status(
            {"zip_codes": zip_codes},
            status,
        )

        self.assertIsInstance(rendered, list)
        popover = rendered[1]
        self.assertIsInstance(popover, dmc.Popover)
        target, dropdown = popover.children
        button = target.children
        self.assertEqual(button.children, "+1 more")
        self.assertEqual(
            button.to_plotly_json()["props"]["aria-label"],
            "Show 1 additional ZIP code",
        )
        zip_list = dropdown.children[1]
        self.assertEqual(
            [item.children for item in zip_list.children],
            ["91020"],
        )
        self.assertEqual(
            rendered[-1],
            " Could not find a California location matching 'Atlantis'.",
        )

    def test_buy_components_build_core_cards(self) -> None:
        """Verify that buy components build core cards.

        The buy layout must include the main listing, filter, map, and results components.

        Returns:
            None.
        """
        components = BuyComponents()

        self.assertIsNotNone(components.parts)
        self.assertIsNotNone(components.title_card)
        self.assertIsNotNone(components.user_options_card)
        self.assertIsNotNone(components.map_card)

    def test_filter_counts_follow_listing_categories(self) -> None:
        """Count a repeated term once and map combined furnishing to the visible option.

        Options keep their original filter keys even when the displayed labels
        use a longer name or group multiple representations of missing data.
        """
        lease = LeaseComponents.__new__(LeaseComponents)
        lease.page_type = "lease"
        lease.df = pd.DataFrame({"terms": ["12M, 12M, MO", "12M", None], "furnished": ["Both", "Both", "Unknown"]})
        terms = lease.create_rental_terms_checklist().children[0].children
        self.assertEqual(terms.options[0], {"label": "12 Months (2)", "value": "12M"})
        self.assertEqual(terms.options[1], {"label": "Month-to-Month (1)", "value": "MO"})
        furnished = lease.create_furnished_checklist().children[0]
        self.assertEqual(furnished.options[0]["label"], "Furnished Or Unfurnished (2)")

        buy = BuyComponents.__new__(BuyComponents)
        buy.page_type = "buy"
        buy.df = pd.DataFrame({"hoa_fee_frequency": ["Monthly", None, "<NA>", ""]})
        group = buy.create_hoa_fee_frequency_checklist().children
        self.assertEqual([box.label for box in group.children.children], ["N/A (3)", "Monthly (1)"])

    def test_lease_components_build_core_cards(self) -> None:
        """Verify that lease components build core cards.

        The lease layout must preserve its core cards after responsive-shell integration.

        Returns:
            None.
        """
        components = LeaseComponents()

        self.assertIsNotNone(components.parts)
        self.assertIsNotNone(components.title_card)
        self.assertIsNotNone(components.user_options_card)
        self.assertIsNotNone(components.map_card)

    def test_subtype_filter_defaults_to_include_all_state(self) -> None:
        """Verify that subtype filter defaults to include all state.

        The default checklist state should not narrow listings before user input.

        Returns:
            None.
        """
        component = build_subtype_filter(
            values=["Apartment", "Townhouse", "Unknown"],
            dynamic_id="subtype-wrapper",
            placeholder="Type of home",
        )

        self.assertIsInstance(component, html.Div)
        dropdown_wrapper = component.children[1]
        self.assertIsInstance(dropdown_wrapper, html.Div)
        dropdown = dropdown_wrapper.children[0]
        self.assertIsInstance(dropdown, dcc.Dropdown)
        self.assertEqual(dropdown.value, [])

    def test_range_filter_reserves_tooltip_space_before_switch(self) -> None:
        """Verify that range filter reserves tooltip space before switch.

        The tooltip area must not overlap the missing-value control at narrow widths.

        Returns:
            None.
        """
        component = build_range_filter(
            slider_id="test-slider",
            min_value=0,
            max_value=100,
            value=[0, 100],
            component_id="test-range-filter",
            dynamic_id="test-range-filter-controls",
            include_missing_switch_id="test-missing-switch",
            include_missing_switch_label="Include unknown values",
        )

        controls = component.children[1]
        slider_wrapper, missing_switch = controls.children

        self.assertEqual(controls.className, "range-filter__controls")
        self.assertEqual(
            slider_wrapper.className,
            "range-filter__slider-with-switch",
        )
        self.assertIsInstance(slider_wrapper.children, dcc.RangeSlider)
        self.assertEqual(missing_switch.id, "test-missing-switch")

    def test_hybrid_range_filter_has_exact_fields_and_finite_slider(self) -> None:
        """Verify that hybrid range filter has exact fields and finite slider.

        The exact bounds must coexist with a finite slider suitable for visual interaction.

        Returns:
            None.
        """
        component = build_range_filter(
            slider_id="test_price_slider",
            min_value=0,
            max_value=10_000,
            value=[0, 10_000],
            component_id="test-price-filter",
            dynamic_id="test-price-filter-controls",
            tooltip_transform="formatCurrency",
            marks={0: "$0", 5_000: "$5k", 10_000: "$10k"},
            show_exact_inputs=True,
            input_prefix="$",
        )

        controls = component.children[1]
        exact_inputs, slider_wrapper = controls.children
        minimum_input, maximum_input = exact_inputs.children
        slider = slider_wrapper.children

        self.assertEqual(exact_inputs.className, "range-filter__exact-inputs")
        self.assertIsInstance(minimum_input, dmc.NumberInput)
        self.assertEqual(minimum_input.id, "test_price_minimum_input")
        self.assertEqual(minimum_input.label, "Minimum")
        self.assertEqual(minimum_input.value, 0)
        self.assertTrue(minimum_input.selectAllOnFocus)
        self.assertTrue(maximum_input.selectAllOnFocus)
        minimum_clear_button = minimum_input.rightSection
        self.assertIsInstance(minimum_clear_button, dmc.ActionIcon)
        self.assertEqual(minimum_clear_button.id, "test_price_minimum_clear")
        self.assertEqual(minimum_clear_button.style, {"visibility": "hidden"})
        self.assertEqual(
            minimum_clear_button.buttonProps["aria-label"],
            "Reset minimum to zero",
        )
        self.assertEqual(maximum_input.id, "test_price_maximum_input")
        self.assertEqual(maximum_input.label, "Maximum")
        self.assertIsNone(maximum_input.value)
        self.assertEqual(maximum_input.placeholder, "Unlimited")
        unlimited_button = maximum_input.rightSection
        self.assertIsInstance(unlimited_button, dmc.ActionIcon)
        self.assertEqual(unlimited_button.id, "test_price_maximum_clear")
        self.assertEqual(unlimited_button.style, {"visibility": "hidden"})
        self.assertEqual(
            unlimited_button.buttonProps["aria-label"],
            "Set maximum to unlimited",
        )
        self.assertEqual(slider_wrapper.className, "range-filter__hybrid-slider-wrap")
        self.assertEqual(slider.className, "range-filter__hybrid-slider")
        self.assertEqual(slider.max, 10_000)
        self.assertEqual(slider.updatemode, "drag")
        self.assertNotIn("tooltip", slider.to_plotly_json()["props"])

    def test_iqr_slider_cap_buckets_outliers_without_discarding_them(self) -> None:
        """Verify that iqr slider cap buckets outliers without discarding them.

        Visual caps should group extreme values while leaving those listings in the filtered result.

        Returns:
            None.
        """
        bounds = iqr_capped_range_bounds(
            [1, 2, 2, 3] * 25 + [15],
            minimum=0,
            step=1,
        )

        self.assertTrue(bounds.is_capped)
        self.assertEqual(bounds.capped_at, 5)
        self.assertEqual(bounds.maximum, 6)
        self.assertEqual(bounds.display_maximum, 5)
        self.assertEqual(
            bounds.marks(),
            {0: "0", 1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "Unlimited"},
        )
        self.assertEqual(
            bounds.marks(include_open_end=False, target_intervals=3),
            {0: "0", 2: "2", 4: "4", 5: "5"},
        )

    def test_iqr_slider_cap_rounds_currency_to_a_readable_endpoint(self) -> None:
        """Verify that iqr slider cap rounds currency to a readable endpoint.

        Currency slider endpoints should remain easy to scan and set.

        Returns:
            None.
        """
        bounds = iqr_capped_range_bounds(
            [2_250, 2_500, 3_000, 3_646] * 25 + [675_000],
            minimum=0,
            step=1,
        )

        self.assertTrue(bounds.is_capped)
        self.assertEqual(bounds.capped_at, 10_000)
        self.assertEqual(bounds.maximum, 12_000)
        self.assertEqual(bounds.display_maximum, 10_000)
        self.assertEqual(bounds.marks(currency=True)[10_000], "$10k")
        self.assertEqual(bounds.marks(currency=True)[12_000], "Unlimited")
        self.assertEqual(
            bounds.marks(
                currency=True,
                include_open_end=False,
                target_intervals=3,
            ),
            {0: "$0", 5_000: "$5k", 10_000: "$10k"},
        )

    def test_iqr_slider_uses_observed_max_when_data_has_no_high_outlier(self) -> None:
        """Verify that iqr slider uses observed max when data has no high outlier.

        Without an outlier, users should retain access to the observed maximum.

        Returns:
            None.
        """
        bounds = iqr_capped_range_bounds([1, 2, 3, 3], minimum=0, step=1)

        self.assertFalse(bounds.is_capped)
        self.assertIsNone(bounds.capped_at)
        self.assertEqual(bounds.maximum, 3)
        self.assertEqual(bounds.display_maximum, 3)
        self.assertIsNone(bounds.marks())
        self.assertEqual(
            bounds.marks(include_open_end=False, target_intervals=3),
            {0: "0", 1: "1", 2: "2", 3: "3"},
        )

    def test_isp_speed_filter_reserves_space_below_both_sliders(self) -> None:
        """Verify that isp speed filter reserves space below both sliders.

        Helper text and missing-value controls must fit below both speed sliders.

        Returns:
            None.
        """
        component = build_isp_speed_components(10_000, 10_000)

        download_range, upload_range, missing_switch = component.children

        self.assertEqual(component.className, "isp-speed-filter")
        self.assertEqual(download_range.className, "isp-speed-filter__range")
        self.assertEqual(upload_range.className, "isp-speed-filter__range")
        self.assertEqual(missing_switch.id, "isp_speed_missing_switch")

    def test_title_card_links_to_mcp_setup_page(self) -> None:
        """Verify that title card links to mcp setup page.

        The title card is the discoverable path to configure the app’s listing tool.

        Returns:
            None.
        """
        title_card = build_title_card(
            title="WhereToLive.LA",
            subtitle="Interactive housing map",
            last_updated=None,
        )

        links = [
            component
            for component in _collect_components(title_card)
            if isinstance(component, html.A)
        ]
        self.assertIn("/mcp", [link.href for link in links])


if __name__ == "__main__":
    unittest.main()
