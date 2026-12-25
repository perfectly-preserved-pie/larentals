from dash import dcc, html
import dash_mantine_components as dmc
import numpy as np

from .component_base import BaseClass, _build_cached_geojson_payload, _db_cache_token
from .component_factories import (
    build_amenity_filters,
    build_isp_speed_components,
    build_listed_date_filter,
    build_location_filter_components,
    build_location_suggestions,
    build_map,
    build_map_gesture_control,
    build_page_parts,
    build_range_filter,
    build_school_layer_filter_panel,
    build_school_layer_map_prompt,
    build_subtype_filter,
    build_year_built_filter,
    iqr_capped_range_bounds,
)
from .component_models import FilterSection, PageConfig, PageParts
from .filter_options import build_home_type_options
from .responsive_filter_ui import build_map_filter_toolbar, build_mobile_price_legend
from functions.distribution import attach_distribution


class BuyComponents(BaseClass):
    """Buy-specific component builder for the for-sale page."""

    OPTIONAL_LAYER_KEYS: tuple[str, ...] = (
        "parking_tickets_density",
        "lahd_property_heatmap",
        "breakfast_burritos",
        "farmers_markets",
        "supermarkets_grocery",
        "alpr_cameras",
        "schools",
        "oil_well",
    )

    BUY_COLUMNS: tuple[str, ...] = (
        "mls_number",
        "city",
        "latitude",
        "longitude",
        "zip_code",
        "subtype",
        "list_price",
        "bedrooms",
        "total_bathrooms",
        "sqft",
        "ppsqft",
        "has_ac",
        "has_dishwasher",
        "year_built",
        "lot_size",
        "garage_spaces",
        "hoa_fee",
        "hoa_fee_frequency",
        "school_district_name",
        "nearest_high_school_mi",
        "full_street_address",
        "listed_date",
        "listing_url",
        "mls_photo",
    )

    BUY_MAP_COLUMNS: tuple[str, ...] = (
        "mls_number",
        "latitude",
        "longitude",
        "subtype",
        "list_price",
        "bedrooms",
        "total_bathrooms",
        "sqft",
        "ppsqft",
        "has_ac",
        "has_dishwasher",
        "year_built",
        "lot_size",
        "garage_spaces",
        "hoa_fee",
        "hoa_fee_frequency",
        "school_district_name",
        "nearest_high_school_mi",
        "full_street_address",
        "listed_date",
        "listing_url",
    )

    CONFIG = PageConfig(
        table_name="buy",
        page_type="buy",
        select_columns=BUY_COLUMNS,
        map_columns=BUY_MAP_COLUMNS,
        geojson_id="buy_geojson",
        title="WhereToLive.LA",
        subtitle="An interactive map of available residential properties for sale in Los Angeles County. Updated weekly.",
        map_style={
            "width": "100%",
            "height": "100dvh",
            "margin": "0",
            "display": "block",
        },
        active_filter_items=(
            "location",
            "list_price",
            "subtypes",
            "bedrooms",
        ),
        accordion_class_name="options-accordion",
        map_card_class_name="d-block d-md-block sticky-top dbc border-0 rounded-0",
        map_body_class_name="p-0 g-0 dbc",
    )

    @classmethod
    def get_cached_geojson_payload(cls) -> dict:
        """Return the cached buy GeoJSON payload for the current database version.

        The cache key includes the database version so rebuilt listing data is not hidden behind an old payload.

        Returns:
            A GeoJSON feature collection for the buy map store.
        """
        return _build_cached_geojson_payload(
            table_name=cls.CONFIG.table_name,
            page_type=cls.CONFIG.page_type,
            select_columns=cls.CONFIG.map_columns,
            db_mtime_ns=_db_cache_token(),
        )

    def __init__(self) -> None:
        """Load buy data and assemble the top-level page cards.

        Building the page tree once keeps data loading and Dash component construction out of each request.

        Returns:
            None.
        """
        super().__init__(
            table_name=self.CONFIG.table_name,
            page_type=self.CONFIG.page_type,
            select_columns=self.CONFIG.select_columns,
        )

        self.parts = self._build_page_parts()
        self.title_card = self.parts.title_card
        self.user_options_card = self.parts.user_options_card
        self.map_card = self.parts.map_card

    def _build_page_parts(self) -> PageParts:
        """Build the title, sidebar, and map cards for the buy page.

        Keeping the title, sidebar, and map together preserves the shared page layout contract.

        Returns:
            The assembled ``PageParts`` bundle.
        """
        parts = build_page_parts(
            config=self.CONFIG,
            last_updated=self.last_updated,
            filter_items=self._build_filter_sections(),
            map_component=self._build_map_component(),
            map_overlay_children=[
                build_map_filter_toolbar(self.page_type),
                build_map_gesture_control(),
                build_school_layer_map_prompt(self.page_type),
                build_mobile_price_legend(),
            ],
        )
        return PageParts(
            title_card=parts.title_card,
            user_options_card=html.Div(
                [
                    parts.user_options_card,
                    build_school_layer_filter_panel(self.page_type),
                ]
            ),
            map_card=parts.map_card,
        )

    def _build_map_component(self) -> object:
        """Build the buy map component with shared overlays and styles.

        The shared map helpers keep page-specific markers aligned with common overlays and styles.

        Returns:
            The configured buy map component.
        """
        center_lat, center_lng = self.map_center()
        return build_map(
            page_type=self.page_type,
            geojson_id=self.CONFIG.geojson_id,
            center_lat=center_lat,
            center_lng=center_lng,
            layers_control=self.create_optional_layers_control(),
            map_style=dict(self.CONFIG.map_style),
        )

    def _build_filter_sections(self) -> list[FilterSection]:
        """Build the accordion sections shown on the buy sidebar.

        Location, price, and home type lead because buyers commonly narrow
        the search by those constraints before finer property details.

        Returns:
            Ordered filter-section tuples for the buy page.
        """
        return [
            (
                "Location",
                build_location_filter_components(
                    self.page_type,
                    build_location_suggestions(
                        self.df.get("city", []).tolist(),
                        self.df.get("zip_code", []).tolist(),
                    ),
                ),
                "location",
            ),
            ("List Price", self._build_list_price_filter(), "list_price"),
            ("Home Type", self.create_subtype_checklist(), "subtypes"),
            ("Bedrooms", self._build_bedrooms_filter(), "bedrooms"),
            ("Bathrooms", self._build_bathrooms_filter(), "bathrooms"),
            ("Amenities", build_amenity_filters(self.df), "amenities"),
            ("Listed Date", self.create_listed_date_components(), "listed_date"),
            ("HOA Fees", self.create_hoa_fee_components(), "hoa_fees"),
            (
                "HOA Fee Frequency",
                self.create_hoa_fee_frequency_checklist(),
                "hoa_fee_frequency",
            ),
            (
                "Internet Service Provider (ISP) Speed",
                build_isp_speed_components(
                    max_download=self._safe_speed_max("best_dn"),
                    max_upload=self._safe_speed_max("best_up"),
                    missing_count=self.df[["best_dn", "best_up"]].isna().any(axis=1).sum(),
                ),
                "isp_speed",
            ),
            ("Lot Size", self.create_lot_size_components(), "lot_size"),
            ("Price Per Sqft", self._build_ppsqft_filter(), "ppsqft"),
            ("Square Footage", self._build_square_footage_filter(), "square_footage"),
            ("Year Built", self.create_year_built_components(), "year_built"),
        ]

    def _build_list_price_filter(self) -> html.Div:
        """Build the list-price slider section.

        List price is the main purchase constraint, with exact bounds kept separately from the visual slider.

        Returns:
            A list-price filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["list_price"], minimum=0, step=1)
        return build_range_filter(
            distribution=attach_distribution(
                slider_id="list_price_slider",
                series=self.df["list_price"],
                minimum=bounds.minimum,
                maximum=bounds.display_maximum,
                prefix="$",
            ),
            slider_id="list_price_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="list_price_div_buy",
            dynamic_id=self.dynamic_output_id("list_price"),
            tooltip_transform="formatCurrency",
            marks=bounds.marks(
                currency=True,
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_prefix="$",
            container_style={"marginBottom": "10px"},
        )

    def _build_bedrooms_filter(self) -> html.Div:
        """Build the bedrooms slider section.

        The slider exposes a quick numeric range while its defaults retain the full source range.

        Returns:
            A bedrooms filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["bedrooms"], minimum=0, step=1)
        return build_range_filter(
            slider_id="bedrooms_slider",
            min_value=bounds.minimum,
            max_value=bounds.maximum,
            value=[bounds.minimum, bounds.maximum],
            component_id="bedrooms_div_buy",
            dynamic_id=self.dynamic_output_id("bedrooms"),
            step=1,
            marks=bounds.marks(),
        )

    def _build_bathrooms_filter(self) -> html.Div:
        """Build the bathrooms slider section.

        The slider uses the same range interaction as bedrooms for consistent page filtering.

        Returns:
            A bathrooms filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(
            self.df["total_bathrooms"], minimum=0, step=1
        )
        return build_range_filter(
            slider_id="bathrooms_slider",
            min_value=bounds.minimum,
            max_value=bounds.maximum,
            value=[bounds.minimum, bounds.maximum],
            component_id="bathrooms_div_buy",
            dynamic_id=self.dynamic_output_id("bathrooms"),
            step=1,
            marks=bounds.marks(),
        )

    def _build_ppsqft_filter(self) -> html.Div:
        """Build the price-per-square-foot slider section.

        A separate price-per-area range supports comparing value independently from total price.

        Returns:
            A price-per-square-foot filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["ppsqft"], minimum=0, step=1)
        return build_range_filter(
            slider_id="ppsqft_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="ppsqft_div",
            dynamic_id=self.dynamic_output_id("ppsqft"),
            tooltip_transform="formatCurrency",
            marks=bounds.marks(
                currency=True,
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_prefix="$",
            include_missing_switch_id="ppsqft_missing_switch",
            include_missing_switch_label=f"Include properties with an unknown price per square foot ({self.df['ppsqft'].isna().sum():,})",
            container_style={"marginBottom": "10px"},
        )

    def _build_square_footage_filter(self) -> html.Div:
        """Build the square-footage slider section.

        The missing-value switch lets users include listings whose source omits area.

        Returns:
            A square-footage filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["sqft"], minimum=0, step=1)
        return build_range_filter(
            distribution=attach_distribution(
                slider_id="sqft_slider",
                series=self.df["sqft"],
                minimum=bounds.minimum,
                maximum=bounds.display_maximum,
                suffix=" sq ft",
                distribution_id="sqft_buy",
            ),
            slider_id="sqft_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="square_footage_div",
            dynamic_id=self.dynamic_output_id("sqft"),
            tooltip_transform="formatSqFt",
            marks=bounds.marks(
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_suffix=" sq ft",
            include_missing_switch_id="sqft_missing_switch",
            include_missing_switch_label=f"Include properties with an unknown square footage ({self.df['sqft'].isna().sum():,})",
            container_style={"marginBottom": "10px"},
        )

    def create_subtype_checklist(self) -> html.Div:
        """Offer broad home types with exact MLS labels available through search.

        Counts describe the unfiltered buy inventory and expose sparse choices
        before they are combined with location or price.

        Returns:
            A grouped home-type dropdown.
        """
        return html.Div(
            [
                dmc.Text("Counts across all homes; the map count reflects your other filters.", size="sm", c="dimmed", mb="xs"),
                build_subtype_filter(
                    options=build_home_type_options(self.df["subtype"]),
                    dynamic_id=self.dynamic_output_id("subtype"),
                    placeholder="Any home type",
                    outer_id="subtypes_div_buy",
                    dropdown_style={"marginBottom": "10px"},
                ),
            ]
        )

    def create_lot_size_components(self) -> html.Div:
        """Build the lot-size slider section.

        Lot-size bounds let buyers narrow land area while the missing switch preserves listings without lot data.

        Returns:
            A lot-size filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["lot_size"], minimum=0, step=1)

        return build_range_filter(
            distribution=attach_distribution(
                slider_id="lot_size_slider",
                series=self.df["lot_size"],
                minimum=bounds.minimum,
                maximum=bounds.display_maximum,
                suffix=" sq ft",
            ),
            slider_id="lot_size_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="lot_size_div_buy",
            dynamic_id=self.dynamic_output_id("lot_size"),
            tooltip_transform="formatSqFt",
            marks=bounds.marks(
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_suffix=" sq ft",
            include_missing_switch_id="lot_size_missing_switch",
            include_missing_switch_label=f"Include properties with an unknown lot size ({self.df['lot_size'].isna().sum():,})",
            container_style={"marginBottom": "10px"},
        )

    def create_hoa_fee_components(self) -> html.Div:
        """Build the HOA-fee slider section.

        The HOA amount is useful only with missing values and fee frequency represented separately.

        Returns:
            An HOA-fee filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["hoa_fee"], minimum=0, step=1)
        num_steps = 5
        span = bounds.display_maximum - bounds.minimum
        if not np.isfinite(span) or span <= 0:
            step_value = 1
        else:
            rough_step = span / num_steps
            step_value = np.round(rough_step, -int(np.floor(np.log10(rough_step))))

        return build_range_filter(
            slider_id="hoa_fee_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="hoa_fee_div_buy",
            dynamic_id=self.dynamic_output_id("hoa_fee"),
            tooltip_transform="formatCurrency",
            marks=bounds.marks(
                currency=True,
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_prefix="$",
            include_missing_switch_id="hoa_fee_missing_switch",
            include_missing_switch_label=f"Include properties with an unknown HOA fee ({self.df['hoa_fee'].isna().sum():,})",
            container_style={"marginBottom": "10px"},
            step=step_value,
            header_children=[
                html.H6(
                    [html.Em("Applies only to SFR and CONDO/TWNHS.")],
                    style={"display": "inline-block", "marginRight": "10px"},
                )
            ],
        )

    def create_hoa_fee_frequency_checklist(self) -> html.Div:
        """Build the HOA-frequency filter.

        Count missing schedules under N/A to match the purchase map filter.

        Returns:
            An HOA-frequency filter ``Div``.
        """
        frequencies = self.df["hoa_fee_frequency"].fillna("N/A").replace({"": "N/A", "<NA>": "N/A"})
        counts = frequencies.value_counts()
        hoa_fee_frequency_options = ["N/A", "Monthly"]

        return html.Div(
            dmc.CheckboxGroup(
                id="hoa_fee_frequency_checklist",
                value=[],
                children=dmc.Group(
                    [
                        dmc.Checkbox(
                            label=f"{label} ({counts.get(label, 0):,})",
                            value=label,
                            size="sm",
                            color="teal",
                        )
                        for label in hoa_fee_frequency_options
                    ],
                    gap="sm",
                    mt=4,
                ),
            ),
            id=self.dynamic_output_id("hoa_fee_frequency"),
        )

    def create_listed_date_components(self) -> html.Div:
        """Build the listed-date filter section for the buy page.

        The date controls keep a range and missing-date option available together.

        Returns:
            A listed-date filter ``Div``.
        """
        return build_listed_date_filter(
            listed_dates=self.df["listed_date"],
            earliest_date=self.earliest_date,
            dynamic_id=self.dynamic_output_id("listed_date"),
            datepicker_id="listed_date_datepicker_buy",
            component_id="listed_date_div_buy",
        )

    def create_year_built_components(self) -> html.Div:
        """Build the year-built filter section for the buy page.

        A missing-value option prevents unknown construction years from disappearing by default.

        Returns:
            A year-built filter ``Div``.
        """
        return build_year_built_filter(
            missing_years=self.df["year_built"].isna().sum(),
            min_year=int(self.df["year_built"].min()),
            max_year=int(self.df["year_built"].max()),
            dynamic_id=self.dynamic_output_id("year_built"),
            component_id="yrbuilt_div_buy",
        )
