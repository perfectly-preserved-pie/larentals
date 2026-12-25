from collections import Counter

from dash import dcc, html
import dash_mantine_components as dmc
import numpy as np
import pandas as pd

from .component_base import (
    BaseClass,
    _build_cached_geojson_payload,
    _db_cache_token,
    categorize_laundry_features,
)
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
from .filter_options import build_home_type_options, build_pet_policy_options
from .responsive_filter_ui import build_map_filter_toolbar, build_mobile_price_legend
from functions.distribution import attach_distribution
from functions.rso import add_rso_status_to_listing_geojson, listing_rso_statuses


class LeaseComponents(BaseClass):
    """Lease-specific component builder for the rentals page."""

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

    LEASE_COLUMNS: tuple[str, ...] = (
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
        "year_built",
        "parking_spaces",
        "laundry",
        "laundry_category",
        "has_ac",
        "has_dishwasher",
        "pet_policy",
        "terms",
        "furnished",
        "phone_number",
        "security_deposit",
        "pet_deposit",
        "key_deposit",
        "other_deposit",
        "full_street_address",
        "listed_date",
        "listing_url",
        "mls_photo",
        "lot_size",
        "senior_community",
        "school_district_name",
        "nearest_high_school_mi",
    )

    LEASE_MAP_COLUMNS: tuple[str, ...] = (
        "mls_number",
        "latitude",
        "longitude",
        "subtype",
        "list_price",
        "bedrooms",
        "total_bathrooms",
        "sqft",
        "ppsqft",
        "year_built",
        "parking_spaces",
        "laundry_category",
        "has_ac",
        "has_dishwasher",
        "pet_policy",
        "terms",
        "furnished",
        "security_deposit",
        "pet_deposit",
        "key_deposit",
        "other_deposit",
        "full_street_address",
        "listed_date",
        "school_district_name",
        "nearest_high_school_mi",
    )

    CONFIG = PageConfig(
        table_name="lease",
        page_type="lease",
        select_columns=LEASE_COLUMNS,
        map_columns=LEASE_MAP_COLUMNS,
        geojson_id="lease_geojson",
        title="WhereToLive.LA",
        subtitle="An interactive map of available rentals in Los Angeles County. Updated weekly.",
        map_style={
            "width": "100%",
            "height": "100dvh",
            "margin": "0",
            "display": "block",
        },
        active_filter_items=(
            "location",
            "monthly_rent",
            "subtypes",
            "bedrooms",
            "pet_policy",
        ),
        accordion_class_name="options-accordion dmc",
        map_card_class_name="d-block d-md-block sticky-top dbc border-0 rounded-0",
        map_body_class_name="p-0 g-0 dbc",
    )

    @classmethod
    def get_cached_geojson_payload(cls) -> dict:
        """Return the cached lease GeoJSON payload for the current database version.

        The cache key includes the database version so rebuilt listing data is not hidden behind an old payload.

        Returns:
            A GeoJSON feature collection for the lease map store.
        """
        payload = _build_cached_geojson_payload(
            table_name=cls.CONFIG.table_name,
            page_type=cls.CONFIG.page_type,
            select_columns=cls.CONFIG.map_columns,
            db_mtime_ns=_db_cache_token(),
            categorize_lease_laundry=True,
        )
        return add_rso_status_to_listing_geojson(payload)

    def __init__(self) -> None:
        """Load lease data and assemble the top-level page cards.

        Building the page tree once keeps data loading and Dash component construction out of each request.

        Returns:
            None.
        """
        super().__init__(
            table_name=self.CONFIG.table_name,
            page_type=self.CONFIG.page_type,
            select_columns=self.CONFIG.select_columns,
        )

        if "laundry" in self.df.columns:
            self.df["laundry"] = self.df["laundry"].apply(categorize_laundry_features)

        self.parts = self._build_page_parts()
        self.title_card = self.parts.title_card
        self.user_options_card = self.parts.user_options_card
        self.map_card = self.parts.map_card

    def _build_page_parts(self) -> PageParts:
        """Build the title, sidebar, and map cards for the lease page.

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
        """Build the lease map component with shared overlays and styles.

        The shared map helpers keep page-specific markers aligned with common overlays and styles.

        Returns:
            The configured lease map component.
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
        """Build the accordion sections shown on the lease sidebar.

        Location, rent, and home type lead because they define the first
        housing decision. The desktop sidebar and responsive drawer share this
        order so quick links reach the same groups on either layout.

        Returns:
            Ordered filter-section tuples for the lease page.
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
            ("Monthly Rent", self._build_rental_price_filter(), "monthly_rent"),
            ("Home Type", self.create_subtype_checklist(), "subtypes"),
            ("Bedrooms", self._build_bedrooms_filter(), "bedrooms"),
            ("Pet Policy", self.create_pet_policy_checklist(), "pet_policy"),
            ("Bathrooms", self._build_bathrooms_filter(), "bathrooms"),
            (
                "Amenities",
                dmc.Stack([
                    build_amenity_filters(self.df),
                    dmc.Divider(label="Laundry", labelPosition="left"),
                    self.create_laundry_checklist(),
                ], gap="md"),
                "amenities",
            ),
            ("Listed Date", self.create_listed_date_components(), "listed_date"),
            ("Rent Control", self.create_rent_control_filter(), "rent_control"),
            (
                "Deposits",
                [
                    self._create_deposit_filter(
                        title="Key Deposit",
                        column="key_deposit",
                        slider_id="key_deposit_slider",
                        switch_id="key_deposit_missing_switch",
                        switch_label="Include listings with no key deposit reported (different from $0)",
                        dynamic_index="key_deposit",
                        component_id="key_deposit_div",
                    ),
                    self._create_deposit_filter(
                        title="Other Deposit",
                        column="other_deposit",
                        slider_id="other_deposit_slider",
                        switch_id="other_deposit_missing_switch",
                        switch_label="Include listings with no other deposit reported (different from $0)",
                        dynamic_index="other_deposit",
                        component_id="other_deposit_div",
                    ),
                    self._create_deposit_filter(
                        title="Pet Deposit",
                        column="pet_deposit",
                        slider_id="pet_deposit_slider",
                        switch_id="pet_deposit_missing_switch",
                        switch_label="Include listings with no pet deposit reported (different from $0)",
                        dynamic_index="pet_deposit",
                        component_id="pet_deposit_div",
                    ),
                    self._create_deposit_filter(
                        title="Security Deposit",
                        column="security_deposit",
                        slider_id="security_deposit_slider",
                        switch_id="security_deposit_missing_switch",
                        switch_label="Include listings with no security deposit reported (different from $0)",
                        dynamic_index="security_deposit",
                        component_id="security_deposit_div",
                    ),
                ],
                "deposits",
            ),
            ("Furnished", self.create_furnished_checklist(), "furnished"),
            ("Parking Spaces", self._build_parking_spaces_filter(), "parking_spaces"),
            (
                "Internet Service Provider (ISP) Speed",
                build_isp_speed_components(
                    max_download=self._safe_speed_max("best_dn"),
                    max_upload=self._safe_speed_max("best_up"),
                    missing_count=self.df[["best_dn", "best_up"]].isna().any(axis=1).sum(),
                ),
                "isp_speed",
            ),
            ("Price Per Sqft", self._build_ppsqft_filter(), "ppsqft"),
            ("Rental Terms", self.create_rental_terms_checklist(), "rental_terms"),
            ("Square Footage", self._build_square_footage_filter(), "square_footage"),
            ("Year Built", self.create_year_built_components(), "year_built"),
        ]

    def create_rent_control_filter(self) -> html.Div:
        """Let renters combine property coverage statuses in one search.

        Count the same property statuses as the map, including unmatched addresses and listings outside LA.

        Returns:
            A checkbox group with guidance for properties with mixed coverage.
        """
        counts = Counter(listing_rso_statuses(self.df["full_street_address"]))
        return html.Div(
            [
                dmc.CheckboxGroup(
                    id="rent_control_status",
                    value=[],
                    description="City of Los Angeles only. Leave all unchecked to show all listings.",
                    children=dmc.Stack(
                        [
                            dmc.Checkbox(label=f"{label} ({counts[key]:,})", value=key, size="md")
                            for key, label in (
                                ("all", "All units covered"),
                                ("some", "Some units covered"),
                                ("unknown", "Coverage unknown or outside LA city limits"),
                            )
                        ],
                        gap="sm",
                        my="sm",
                    ),
                ),
                dmc.Text(
                    "If only some units are covered, check whether the listed unit qualifies.",
                    size="sm",
                    c="dimmed",
                ),
            ]
        )

    def _build_rental_price_filter(self) -> html.Div:
        """Build the monthly-rent slider section.

        Monthly rent is the primary lease comparison, and bounds are captured separately from the display slider.

        Returns:
            A rent filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df["list_price"], minimum=0, step=1)
        return build_range_filter(
            distribution=attach_distribution(
                slider_id="rental_price_slider",
                series=self.df["list_price"],
                minimum=bounds.minimum,
                maximum=bounds.display_maximum,
                prefix="$",
            ),
            slider_id="rental_price_slider",
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id="rental_price_div",
            dynamic_id=self.dynamic_output_id("rental_price"),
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
            component_id="bedrooms_div",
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
            component_id="bathrooms_div",
            dynamic_id=self.dynamic_output_id("bathrooms"),
            step=1,
            marks=bounds.marks(),
        )

    def _build_parking_spaces_filter(self) -> html.Div:
        """Build the parking-spaces slider section.

        Separate range and missing-value controls let renters include listings with unspecified parking.

        Returns:
            A parking filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(
            self.df["parking_spaces"], minimum=0, step=1
        )
        return build_range_filter(
            slider_id="garage_spaces_slider",
            min_value=bounds.minimum,
            max_value=bounds.maximum,
            value=[bounds.minimum, bounds.maximum],
            component_id="garage_spaces_div",
            dynamic_id=self.dynamic_output_id("garage_spaces"),
            step=1,
            marks=bounds.marks(),
            include_missing_switch_id="garage_missing_switch",
            include_missing_switch_label=f"Include listings with no parking count reported (different from 0 spaces) ({self.df['parking_spaces'].isna().sum():,})",
            container_style={"marginBottom": "10px"},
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
                distribution_id="sqft_lease",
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
            switch_style={"marginTop": "15px"},
            container_style={"marginBottom": "10px"},
        )

    def _create_deposit_filter(
        self,
        *,
        title: str,
        column: str,
        slider_id: str,
        switch_id: str,
        switch_label: str,
        dynamic_index: str,
        component_id: str,
    ) -> html.Div:
        """Build a deposit slider section for one lease deposit field.

        The shared range builder keeps deposit filters consistent while the
        field name and heading select which deposit a section controls.

        Args:
            title: Visible section title.
            column: Dataframe column to inspect.
            slider_id: Dash id for the slider.
            switch_id: Dash id for the missing-values switch.
            switch_label: Label for the missing-values switch.
            dynamic_index: Pattern-matching id suffix for the content block.
            component_id: Outer container id.

        Returns:
            A deposit filter ``Div``.
        """
        bounds = iqr_capped_range_bounds(self.df[column], minimum=0, step=1)
        return build_range_filter(
            slider_id=slider_id,
            min_value=bounds.minimum,
            max_value=bounds.display_maximum,
            value=[bounds.minimum, bounds.display_maximum],
            component_id=component_id,
            dynamic_id=self.dynamic_output_id(dynamic_index),
            tooltip_transform="formatCurrency",
            marks=bounds.marks(
                currency=True,
                include_open_end=False,
                target_intervals=3,
            ),
            show_exact_inputs=True,
            input_prefix="$",
            include_missing_switch_id=switch_id,
            include_missing_switch_label=f"{switch_label} ({self.df[column].isna().sum():,})",
            container_style={"marginBottom": "10px"},
            header_children=[
                html.H5(title, style={"display": "inline-block", "marginRight": "10px"}),
                dmc.Text(
                    f"Reported on {self.df[column].notna().sum():,} of {len(self.df):,} rentals. "
                    "A reported $0 may need confirmation.",
                    size="sm",
                    c="dimmed",
                    mb="xs",
                ),
            ],
        )

    def create_subtype_checklist(self) -> html.Div:
        """Offer broad home types first while retaining every exact MLS subtype.

        Source-wide counts identify rare categories. The exact labels remain
        searchable for people with a specific housing requirement.

        Returns:
            A grouped home-type dropdown.
        """
        return html.Div(
            [
                dmc.Text("Counts across all rentals; the map count reflects your other filters.", size="sm", c="dimmed", mb="xs"),
                build_subtype_filter(
                    options=build_home_type_options(self.df["subtype"]),
                    dynamic_id=self.dynamic_output_id("subtype"),
                    placeholder="Any home type",
                ),
            ]
        )

    def create_pet_policy_checklist(self) -> html.Div:
        """Start with all listings and let renters include any combination of policies.

        A listing that omits pets or says ``Call`` can appear in the inclusive
        search without being presented as confirmed permission.

        Returns:
            A pet-policy filter ``Div``.
        """
        return html.Div(
            [
                html.Div(
                    [
                        dmc.CheckboxGroup(
                            id="pets_radio",
                            value=[],
                            description="Select any that apply. Leave all unchecked to show all listings.",
                            children=dmc.Stack(
                                [
                                    dmc.Checkbox(**option, size="md")
                                    for option in build_pet_policy_options(self.df["pet_policy"])
                                ],
                                gap="sm",
                                my="sm",
                            ),
                        ),
                        dmc.Text(
                            "For missing or unclear policies, check with the listing office.",
                            size="sm",
                            c="dimmed",
                        ),
                    ],
                    id=self.dynamic_output_id("pets"),
                ),
            ],
            id="pet_policy_div",
        )

    def create_rental_terms_checklist(self) -> html.Div:
        """Build the rental-terms chip selector and unknown switch.

        Count each term once per listing. A listing offering multiple terms
        contributes to each applicable option.

        Returns:
            A rental-terms filter ``Div``.
        """
        terms = self.df["terms"].fillna("").str.strip()
        counts = Counter(
            term
            for raw in terms
            for term in {part.strip() for part in raw.split(",")} - {"", "Unknown"}
        )

        term_abbreviations = {
            "12M": "12 Months",
            "24M": "24 Months",
            "6M": "6 Months",
            "DL": "Day-to-Day",
            "DR": "Deposit Required",
            "MO": "Month-to-Month",
            "NG": "Negotiable",
            "Other": "Other",
            "RO": "Renewal Options",
            "SN": "Seasonal",
            "STL": "Short Term Lease",
            "Unknown": "Unknown",
            "VR": "Vacation Rental",
            "WK": "Week-to-Week",
        }

        rental_terms_checklist = html.Div(
            dcc.Dropdown(
                id="terms_checklist",
                multi=True,
                options=[
                    {"label": f"{term_abbreviations.get(term, term)} ({count:,})", "value": term}
                    for term, count in sorted(counts.items())
                ],
                value=[],
                placeholder="Any rental term",
                searchable=True,
                clearable=True,
                closeOnSelect=False,
                maxHeight=360,
                labels={
                    "selected_count": "{num_selected} terms selected",
                    "select_all": "Select all",
                    "deselect_all": "Clear all",
                    "search": "Search terms",
                    "clear_selection": "Clear selected terms",
                    "no_options_found": "No terms found",
                },
            ),
            id=self.dynamic_output_id("rental_terms"),
        )

        return html.Div(
            [
                rental_terms_checklist,
                dmc.Switch(
                    id="terms_missing_switch",
                    label=f"Include properties with an unknown rental term ({terms.eq('').sum():,})",
                    checked=True,
                    size="sm",
                    color="teal",
                    style={"marginTop": "10px"},
                ),
            ],
            id="rental_terms_wrapper",
            style={"marginBottom": "10px"},
        )

    def create_furnished_checklist(self) -> html.Div:
        """Build the furnished-status filter.

        Count Both under the same combined label used by the client filter.

        Returns:
            A furnished filter ``Div``.
        """
        furnished = self.df["furnished"].replace({"Both": "Furnished Or Unfurnished"})
        counts = furnished.value_counts()
        missing = furnished.isna() | furnished.isin(["", "Unknown"])
        furnished_options = [
            "Furnished Or Unfurnished",
            "Furnished",
            "Negotiable",
            "Partially",
            "Unfurnished",
        ]

        return html.Div(
            [
                dcc.Dropdown(
                    id="furnished_checklist",
                    multi=True,
                    options=[
                        {"label": f"{label} ({counts.get(label, 0):,})", "value": label}
                        for label in furnished_options
                    ],
                    value=[],
                    placeholder="Any furnished status",
                    searchable=True,
                    clearable=True,
                    closeOnSelect=False,
                    maxHeight=300,
                    labels={
                        "selected_count": "{num_selected} furnished statuses selected",
                        "select_all": "Select all",
                        "deselect_all": "Clear all",
                        "search": "Search furnished status",
                        "clear_selection": "Clear selected furnished statuses",
                        "no_options_found": "No furnished statuses found",
                    },
                ),
                dmc.Switch(
                    id="furnished_missing_switch",
                    label=f"Include properties with an unknown furnished status ({missing.sum():,})",
                    checked=True,
                    size="sm",
                    color="teal",
                    style={"marginTop": "10px"},
                ),
            ],
            id="furnished_div",
        )

    def create_laundry_checklist(self) -> html.Div:
        """Build the laundry-category filter.

        Count the normalized laundry categories so the UI does not expose
        inconsistent provider wording. These controls live under Amenities;
        their existing IDs keep client filtering and reset behavior intact.

        Returns:
            A laundry filter ``Div``.
        """
        counts = self.df["laundry"].fillna("Unknown").value_counts()

        return html.Div(
            [
                dcc.Dropdown(
                    id="laundry_checklist",
                    multi=True,
                    options=[
                        {"label": f"{category} ({count:,})", "value": category}
                        for category, count in sorted(counts.items())
                        if category != "Unknown" and count
                    ],
                    value=[],
                    placeholder="Any laundry setup",
                    searchable=True,
                    clearable=True,
                    closeOnSelect=False,
                    maxHeight=320,
                    labels={
                        "selected_count": "{num_selected} laundry types selected",
                        "select_all": "Select all",
                        "deselect_all": "Clear all",
                        "search": "Search laundry",
                        "clear_selection": "Clear selected laundry types",
                        "no_options_found": "No laundry types found",
                    },
                ),
                dmc.Switch(
                    id="laundry_missing_switch",
                    label=f"Include properties with unknown laundry information ({counts.get('Unknown', 0):,})",
                    checked=True,
                    size="sm",
                    color="teal",
                    style={"marginTop": "10px"},
                ),
            ],
            id=self.dynamic_output_id("laundry"),
        )

    def create_listed_date_components(self) -> html.Div:
        """Build the listed-date filter section for the lease page.

        The date controls keep a range and missing-date option available together.

        Returns:
            A listed-date filter ``Div``.
        """
        return build_listed_date_filter(
            listed_dates=self.df["listed_date"],
            earliest_date=self.earliest_date,
            dynamic_id=self.dynamic_output_id("listed_date"),
            datepicker_id="listed_date_datepicker_lease",
            component_id="listed_date_div_lease",
        )

    def create_year_built_components(self) -> html.Div:
        """Build the year-built filter section for the lease page.

        A missing-value option prevents unknown construction years from disappearing by default.

        Returns:
            A year-built filter ``Div``.
        """
        return build_year_built_filter(
            missing_years=self.df["year_built"].isna().sum(),
            min_year=int(self.df["year_built"].min()),
            max_year=int(self.df["year_built"].max()),
            dynamic_id=self.dynamic_output_id("year_built"),
            component_id="year_built_div",
        )
