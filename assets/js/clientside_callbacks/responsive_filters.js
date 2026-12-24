(function () {
  "use strict";

  /** @typedef {"lease" | "buy"} ListingPage */
  /** @typedef {Object<string, *>} FilterState */
  /** @typedef {{type: string, features: Array<Object>}} FeatureCollection */

  const DESKTOP_BREAKPOINT = 1100;
  const root = window.larentals = window.larentals || {};
  const filtersApi = root.filters = root.filters || {};
  const ui = root.responsiveFilters = root.responsiveFilters || {};

  ui.defaults = ui.defaults || {};
  ui.drafts = ui.drafts || {};
  ui.applied = ui.applied || {};
  ui.previewCounts = ui.previewCounts || {};
  ui.appliedCounts = ui.appliedCounts || {};
  ui.forceApplyUntil = ui.forceApplyUntil || {};
  ui.pendingApplyAnalytics = ui.pendingApplyAnalytics || {};
  ui.pendingLocationApply = ui.pendingLocationApply || {};
  ui.locationMapUpdates = ui.locationMapUpdates || {};
  const pendingSearches = {};
  const locationAttempts = {};
  const viewedPanels = new WeakMap();
  ui.restoring = ui.restoring || {};
  ui.openedAt = ui.openedAt || {};
  ui.pageStartedAt = ui.pageStartedAt || {};

  /**
   * Describe the pair of exact-value controls backing one hybrid range.
   * The slider stays visual while exact fields can represent an unbounded maximum.
   * @param {string} stem Component id prefix shared by both fields.
   * @returns {{minimum: string[], maximum: string[]}} Control mapping.
   */
  function exactRangeControl(stem) {
    return Object.freeze({
      minimum: [`${stem}_minimum_input`, "value"],
      maximum: [`${stem}_maximum_input`, "value"],
    });
  }

  const CONTROL_MAP = Object.freeze({
    lease: Object.freeze({
      priceRange: exactRangeControl("rental_price"),
      bedroomsRange: ["bedrooms_slider", "value"],
      bathroomsRange: ["bathrooms_slider", "value"],
      pets: ["pets_radio", "value"],
      requiredAmenities: ["required_amenities", "value"],
      sqftRange: exactRangeControl("sqft"),
      sqftMissing: ["sqft_missing_switch", "checked"],
      ppsqftRange: exactRangeControl("ppsqft"),
      ppsqftMissing: ["ppsqft_missing_switch", "checked"],
      parkingRange: ["garage_spaces_slider", "value"],
      parkingMissing: ["garage_missing_switch", "checked"],
      yearRange: ["yrbuilt_slider", "value"],
      yearMissing: ["yrbuilt_missing_switch", "checked"],
      terms: ["terms_checklist", "value"],
      termsMissing: ["terms_missing_switch", "checked"],
      furnished: ["furnished_checklist", "value"],
      furnishedMissing: ["furnished_missing_switch", "checked"],
      securityRange: exactRangeControl("security_deposit"),
      securityMissing: ["security_deposit_missing_switch", "checked"],
      petDepositRange: exactRangeControl("pet_deposit"),
      petDepositMissing: ["pet_deposit_missing_switch", "checked"],
      keyDepositRange: exactRangeControl("key_deposit"),
      keyDepositMissing: ["key_deposit_missing_switch", "checked"],
      otherDepositRange: exactRangeControl("other_deposit"),
      otherDepositMissing: ["other_deposit_missing_switch", "checked"],
      laundry: ["laundry_checklist", "value"],
      laundryMissing: ["laundry_missing_switch", "checked"],
      subtypes: ["subtype_checklist", "value"],
      listedRange: ["listed_time_range_radio", "value"],
      dateStart: ["listed_date_datepicker_lease", "start_date"],
      dateEnd: ["listed_date_datepicker_lease", "end_date"],
      dateMissing: ["listed_date_missing_switch", "checked"],
      downloadRange: ["isp_download_speed_slider", "value"],
      uploadRange: ["isp_upload_speed_slider", "value"],
      ispMissing: ["isp_speed_missing_switch", "checked"],
      rentControl: ["rent_control_status", "value"],
      locationText: ["lease-location-input", "value"],
      nearbyZip: ["lease-nearby-zip-switch", "checked"],
      zipBoundary: ["lease-zip-boundary-store", "data"],
    }),
    buy: Object.freeze({
      priceRange: exactRangeControl("list_price"),
      bedroomsRange: ["bedrooms_slider", "value"],
      requiredAmenities: ["required_amenities", "value"],
      bathroomsRange: ["bathrooms_slider", "value"],
      sqftRange: exactRangeControl("sqft"),
      sqftMissing: ["sqft_missing_switch", "checked"],
      ppsqftRange: exactRangeControl("ppsqft"),
      ppsqftMissing: ["ppsqft_missing_switch", "checked"],
      lotSizeRange: exactRangeControl("lot_size"),
      lotSizeMissing: ["lot_size_missing_switch", "checked"],
      yearRange: ["yrbuilt_slider", "value"],
      yearMissing: ["yrbuilt_missing_switch", "checked"],
      subtypes: ["subtype_checklist", "value"],
      listedRange: ["listed_time_range_radio", "value"],
      dateStart: ["listed_date_datepicker_buy", "start_date"],
      dateEnd: ["listed_date_datepicker_buy", "end_date"],
      dateMissing: ["listed_date_missing_switch", "checked"],
      hoaRange: exactRangeControl("hoa_fee"),
      hoaMissing: ["hoa_fee_missing_switch", "checked"],
      hoaFrequency: ["hoa_fee_frequency_checklist", "value"],
      downloadRange: ["isp_download_speed_slider", "value"],
      uploadRange: ["isp_upload_speed_slider", "value"],
      ispMissing: ["isp_speed_missing_switch", "checked"],
      locationText: ["buy-location-input", "value"],
      nearbyZip: ["buy-nearby-zip-switch", "checked"],
      zipBoundary: ["buy-zip-boundary-store", "data"],
    }),
  });

  const GROUPS = Object.freeze({
    lease: Object.freeze({
      location: ["locationText", "nearbyZip"],
      price: ["priceRange"],
      bedrooms: ["bedroomsRange"],
      bathrooms: ["bathroomsRange"],
      pets: ["pets"],
      amenities: ["requiredAmenities", "laundry", "laundryMissing"],
      sqft: ["sqftRange", "sqftMissing"],
      ppsqft: ["ppsqftRange", "ppsqftMissing"],
      parking: ["parkingRange", "parkingMissing"],
      year: ["yearRange", "yearMissing"],
      terms: ["terms", "termsMissing"],
      furnished: ["furnished", "furnishedMissing"],
      deposits: [
        "securityRange", "securityMissing", "petDepositRange",
        "petDepositMissing", "keyDepositRange", "keyDepositMissing",
        "otherDepositRange", "otherDepositMissing",
      ],
      subtypes: ["subtypes"],
      listedDate: ["listedRange", "dateStart", "dateEnd", "dateMissing"],
      isp: ["downloadRange", "uploadRange", "ispMissing"],
      rentControl: ["rentControl"],
    }),
    buy: Object.freeze({
      location: ["locationText", "nearbyZip"],
      price: ["priceRange"],
      bedrooms: ["bedroomsRange"],
      amenities: ["requiredAmenities"],
      bathrooms: ["bathroomsRange"],
      sqft: ["sqftRange", "sqftMissing"],
      ppsqft: ["ppsqftRange", "ppsqftMissing"],
      lotSize: ["lotSizeRange", "lotSizeMissing"],
      year: ["yearRange", "yearMissing"],
      subtypes: ["subtypes"],
      listedDate: ["listedRange", "dateStart", "dateEnd", "dateMissing"],
      hoa: ["hoaRange", "hoaMissing"],
      hoaFrequency: ["hoaFrequency"],
      isp: ["downloadRange", "uploadRange", "ispMissing"],
    }),
  });

  /**
   * Copy a JSON-compatible value without retaining mutable references.
   * Filter drafts and committed state can then change independently.
   * @template T
   * @param {T} value Value to copy.
   * @returns {T} Independent copy of the value.
   */
  function clone(value) {
    if (value === undefined) return undefined;
    return JSON.parse(JSON.stringify(value));
  }

  /**
   * Compare two JSON-compatible values by content.
   * This detects filter edits even when Dash supplies new object references.
   * @param {*} left First value.
   * @param {*} right Second value.
   * @returns {boolean} Whether both values serialize identically.
   */
  function equal(left, right) {
    return JSON.stringify(left) === JSON.stringify(right);
  }

  /**
   * Convert a formatted numeric field value to a finite number.
   * Commas are removed before parsing, while blank and invalid entries stay unset.
   * @param {*} value Candidate field value.
   * @returns {number | null} Parsed number, or null for a blank/invalid value.
   */
  function finiteFieldNumber(value) {
    if (value === null || value === undefined || String(value).trim() === "") return null;
    const number = Number(String(value).replaceAll(",", ""));
    return Number.isFinite(number) ? number : null;
  }

  /**
   * Build the filter range represented by exact minimum/maximum fields.
   * A null upper value means that the range is unlimited above.
   * @param {*} minimum Minimum field value.
   * @param {*} maximum Maximum field value.
   * @returns {[number, number | null]} Normalized exact range.
   */
  function exactRange(minimum, maximum) {
    const normalizedMinimum = finiteFieldNumber(minimum);
    return [Math.max(0, normalizedMinimum === null ? 0 : normalizedMinimum), finiteFieldNumber(maximum)];
  }

  /**
   * Format the location control's string or tag-array value consistently.
   * Tags are joined for display; comparison keys preserve their original boundaries.
   * @param {*} value Current location control value.
   * @returns {string} Human-readable location list.
   */
  function locationText(value) {
    if (Array.isArray(value)) {
      return value.map(function (item) { return String(item || "").trim(); })
        .filter(Boolean)
        .join(", ");
    }
    return String(value || "").trim();
  }

  /**
   * Serialize a location value without collapsing tag boundaries.
   * Distinct tag arrays must remain distinct while an asynchronous ZIP lookup is pending.
   * @param {*} value Current location control value.
   * @returns {string} Stable comparison key for pending location updates.
   */
  function locationValueKey(value) {
    return JSON.stringify(Array.isArray(value) ? value : String(value || ""));
  }

  /**
   * Identify the listing mode represented by the current URL.
   * Buy routes map to `buy`; supported lease routes use `lease`.
   * @returns {ListingPage} Current Rent or Buy page key.
   */
  function currentPage() {
    const path = String(window.location && window.location.pathname || "").toLowerCase();
    return path === "/buy" || path.startsWith("/buy/") ? "buy" : "lease";
  }

  /**
   * Read the component IDs that triggered the active Dash callback.
   * Removing the property suffix makes trigger checks independent of which prop changed.
   * @returns {string[]} Triggering component IDs without property suffixes.
   */
  function triggeredIds() {
    const context = window.dash_clientside && window.dash_clientside.callback_context;
    if (!context || !Array.isArray(context.triggered)) return [];
    return context.triggered.map(function (item) {
      return String(item && item.prop_id || "").split(".")[0];
    }).filter(Boolean);
  }

  /**
   * Compare filter groups using the captured control values.
   * A group's range and missing-value controls count as one edit when they change together.
   * @param {ListingPage} page Listing mode to inspect.
   * @param {FilterState} state Captured filter values.
   * @param {FilterState} previous Baseline used for comparison.
   * @returns {string[]} Keys of changed groups.
   */
  function changedGroups(page, state, previous) {
    return Object.keys(GROUPS[page]).filter(function (group) {
      return GROUPS[page][group].some(function (key) {
        return !equal(state[key], previous[key]);
      });
    });
  }

  /**
   * Map captured groups to their reporting category and accordion section.
   * Keep established category names so draft edits and commits can be compared.
   * @param {ListingPage} page Listing mode that defines the price filter.
   * @param {string} group Key from the captured filter state groups.
   * @returns {{category: string, section_id: string}} Reporting dimensions.
   */
  function filterGroupProperties(page, group) {
    const categories = {
      price: page === "lease" ? "monthly_rent" : "list_price",
      pets: "pet_policy", year: "year_built", terms: "rental_terms",
      ppsqft: "price_per_sqft", listedDate: "listed_date", isp: "isp_speed",
      rentControl: "rent_control", lotSize: "lot_size", hoa: "hoa_fees",
      hoaFrequency: "hoa_fee_frequency",
    };
    const category = categories[group] || group;
    const sections = { sqft: "square_footage", parking: "parking_spaces", price_per_sqft: "ppsqft" };
    return { category, section_id: sections[category] || category };
  }

  /**
   * Find groups that narrow the search relative to the page defaults.
   * The defaults are captured on mount, so counts reflect the available listing data.
   * @param {ListingPage} page Listing mode to inspect.
   * @param {FilterState} state Captured filter values.
   * @returns {string[]} Keys of active groups.
   */
  function activeGroups(page, state) {
    return state && ui.defaults[page] ? changedGroups(page, state, ui.defaults[page]) : [];
  }

  /**
   * Identify the sidebar presentation that controls whether edits need Apply.
   * Device type alone cannot distinguish a compact browser window from a full sidebar.
   * @returns {string} Layout used for analytics breakdowns.
   */
  function filterLayout() {
    return window.innerWidth >= DESKTOP_BREAKPOINT ? "sidebar"
      : window.innerWidth < 768 ? "bottom-sheet" : "side-drawer";
  }

  /**
   * Attach consistent dimensions to revised filter events.
   * A version distinguishes state-based events from the earlier callback-based counts.
   * @param {string} name Analytics event name.
   * @param {ListingPage} page Listing mode that produced the event.
   * @param {object} [properties] Event-specific, low-cardinality dimensions.
   */
  function trackFilterEvent(name, page, properties) {
    return root.analytics?.trackEvent?.(name, {
      page, layout: filterLayout(), schema_version: 2, ...properties,
    });
  }

  /**
   * Check that a location response belongs to the current controls.
   * A response from the previous edit can still be in the store when Apply runs.
   * @param {FilterState} state Captured filter values.
   * @returns {boolean} Whether the current ZIP lookup is complete.
   */
  function locationSettled(state) {
    const request = state.zipBoundary?.request;
    if (!locationText(state.locationText)) {
      return !state.zipBoundary?.zip_codes?.length && !state.zipBoundary?.error;
    }
    return Boolean(request &&
      locationValueKey(request.locations) === locationValueKey(state.locationText) &&
      request.nearby === Boolean(state.nearbyZip));
  }

  /**
   * Report the resolver outcome for an accepted addition once its lookup returns.
   * Keep the entry method for attribution and exclude location text and ZIP codes from events.
   * @param {ListingPage} page Listing mode that owns the lookup.
   * @param {FilterState} state Captured filter values.
   */
  function trackLocationOutcome(page, state) {
    const attempt = locationAttempts[page];
    if (!attempt || !locationSettled(state) || !Array.isArray(state.locationText) ||
      !state.locationText.some((tag) => !attempt.previous.includes(tag))) return;
    delete locationAttempts[page];

    const boundary = state.zipBoundary;
    if (boundary?.zip_codes?.length) {
      trackFilterEvent("Location Resolved", page, {
        method: attempt.method,
        outcome: boundary.warnings?.length ? "partial" : "resolved",
      });
    } else {
      const reason = ["place_outside", "place_not_found"].includes(boundary?.error)
        ? boundary.error : "unknown";
      trackFilterEvent("Location Resolution Failed", page, { method: attempt.method, error: reason });
    }
  }

  /**
   * Decide whether captured controls remain a draft or update the map.
   * Mobile edits wait for Apply except initial state and a completed location lookup.
   * @param {ListingPage} page Listing mode being updated.
   * @param {FilterState} state Newly captured control values.
   * @param {FilterState | null} currentApplied Last committed filter values.
   * @returns {Array<*>} Draft and applied values expected by Dash outputs.
   */
  function finalizeCapture(page, state, currentApplied) {
    const ids = triggeredIds();
    const applyId = `${page}-filter-apply-button`;
    const zipStoreId = `${page}-zip-boundary-store`;
    const viewportOnly = ids.length === 1 && ids[0] === "viewport-listener";
    const isInitial = !currentApplied;
    const previousDraft = ui.drafts[page];
    if (isInitial) {
      delete pendingSearches[page];
      delete locationAttempts[page];
    }
    const forced = Number(ui.forceApplyUntil[page] || 0) >= Date.now();
    const pendingLocation = ui.pendingLocationApply[page];
    const restoring = ui.restoring[page];
    if (restoring && restoring.expires >= Date.now()) {
      ui.drafts[page] = clone(restoring.state);
      if (ids.includes(zipStoreId)) {
        delete ui.locationMapUpdates[page];
        window.dash_clientside.set_props(`${page}-location-input`, { loading: false });
      }
      scheduleRender(page);
      return [restoring.state, window.dash_clientside.no_update];
    }
    if (restoring) delete ui.restoring[page];

    const completesPendingLocation = Boolean(
      ids.includes(zipStoreId) &&
      pendingLocation &&
      pendingLocation.expires >= Date.now() &&
      pendingLocation.valueKey === locationValueKey(state.locationText)
    );
    const shouldApply = isInitial || window.innerWidth >= DESKTOP_BREAKPOINT ||
      ids.includes(applyId) || forced || completesPendingLocation;

    if (ids.includes(zipStoreId)) {
      if (shouldApply) {
        ui.locationMapUpdates[page] = {
          locationKey: locationValueKey(state.locationText),
          boundaryKey: locationBoundaryKey(state.zipBoundary),
        };
      } else {
        // Phone edits stay staged until Apply; lookup is complete and no map update is pending.
        delete ui.locationMapUpdates[page];
        window.dash_clientside.set_props(`${page}-location-input`, { loading: false });
      }
    }

    if (!ui.defaults[page] || isInitial) {
      ui.defaults[page] = clone(state);
    }
    ui.drafts[page] = clone(state);

    if (currentApplied && !ui.applied[page]) {
      ui.applied[page] = clone(currentApplied);
    }

    if (!isInitial && !viewportOnly && previousDraft && !forced) {
      changedGroups(page, state, previousDraft).forEach(function (group) {
        trackFilterEvent("Filter Changed", page, filterGroupProperties(page, group));
      });
    }

    if (ids.includes(zipStoreId)) trackLocationOutcome(page, state);

    if (shouldApply) {
      if (!isInitial && !viewportOnly && changedGroups(page, state, currentApplied).length) {
        const pending = pendingSearches[page];
        const explicit = ids.includes(applyId) || pending?.mode === "explicit";
        pendingSearches[page] = {
          mode: explicit ? "explicit" : "automatic",
          state,
          previous: pending?.previous || currentApplied,
        };
      }
      ui.applied[page] = clone(state);
      if (ids.includes(applyId)) {
        ui.pendingApplyAnalytics[page] = true;
        const pendingLocationText = locationText(state.locationText);
        if (pendingLocationText) {
          ui.pendingLocationApply[page] = {
            valueKey: locationValueKey(state.locationText),
            expires: Date.now() + 15_000,
          };
        } else {
          delete ui.pendingLocationApply[page];
        }
      }
      if (completesPendingLocation) {
        delete ui.pendingLocationApply[page];
      }
      scheduleRender(page);
      return [state, state];
    }

    scheduleRender(page);
    return [state, window.dash_clientside.no_update];
  }

  /**
   * Run the page-specific filter engine against the source listings.
   * Engines run quietly because capture already records user edits. Incomplete
   * inputs return `null` so callers can wait for the listing data.
   * @param {ListingPage} page Listing mode being filtered.
   * @param {FilterState} state Filter values to apply.
   * @param {FeatureCollection} fullGeojson Unfiltered listing features.
   * @returns {FeatureCollection | null} Filtered features when inputs are ready.
   */
  function filterState(page, state, fullGeojson) {
    if (!state || !fullGeojson || !Array.isArray(fullGeojson.features)) {
      return null;
    }
    if (page === "lease" && typeof filtersApi.filterLeaseState === "function") {
      return filtersApi.filterLeaseState(state, fullGeojson, true);
    }
    if (page === "buy" && typeof filtersApi.filterBuyState === "function") {
      return filtersApi.filterBuyState(state, fullGeojson, true);
    }
    return null;
  }

  /**
   * Compare only the resolver fields that determine location filtering.
   * GeoJSON polygons are large and stable, so matching their ZIP/error summary is enough.
   * @param {object | null} boundary Resolved boundary stored with filter state.
   * @returns {string} Stable key for the applied ZIP selection and its validation state.
   */
  function locationBoundaryKey(boundary) {
    return JSON.stringify([
      boundary?.zip_codes || [],
      boundary?.error || null,
      boundary?.warnings || [],
    ]);
  }

  /**
   * Calculate and store the result count for uncommitted filter values.
   * Previewing updates the drawer count and histograms without changing applied map results.
   * @param {ListingPage} page Listing mode being previewed.
   * @param {FilterState} state Draft filter values.
   * @param {FeatureCollection} fullGeojson Unfiltered listing features.
   * @returns {{count: number | null, updatedAt?: number}} Preview metadata.
   */
  function preview(page, state, fullGeojson) {
    const result = filterState(page, state, fullGeojson);
    if (!result) return { count: null };
    root.distributions?.update(page, state, fullGeojson);
    const count = result.features.length;
    ui.previewCounts[page] = count;
    scheduleRender(page);
    return { count, updatedAt: Date.now() };
  }

  /**
   * Apply committed filter values and update result-count analytics.
   * Preserve the explicit Apply metric and report effective desktop or mobile commits
   * once the results include the current location response. Group events compare
   * against the applied state from before the pending search, even during a lookup.
   * @param {ListingPage} page Listing mode being filtered.
   * @param {FilterState} state Committed filter values.
   * @param {FeatureCollection} fullGeojson Unfiltered listing features.
   * @returns {FeatureCollection | *} Filtered features or Dash's no-update value.
   */
  function apply(page, state, fullGeojson) {
    const result = filterState(page, state, fullGeojson);
    if (!result) return window.dash_clientside.no_update;

    const count = result.features.length;
    ui.applied[page] = clone(state);
    ui.appliedCounts[page] = count;

    if (ui.pendingApplyAnalytics[page]) {
      ui.pendingApplyAnalytics[page] = false;
      root.analytics?.trackEvent?.("Filters Applied", {
        page,
        ui: "adaptive-sheet-v1",
        active_filters: activeGroups(page, state).length,
        results: resultBucket(count),
      });
    }

    const pendingSearch = pendingSearches[page];
    if (pendingSearch && locationSettled(state) && !changedGroups(page, state, pendingSearch.state).length) {
      delete pendingSearches[page];
      const active = new Set(activeGroups(page, state).filter((group) =>
        group !== "location" || state.zipBoundary?.zip_codes?.length
      ));
      const activeFilterCount = active.size;
      trackFilterEvent("Filter Search Committed", page, {
        commit_mode: pendingSearch.mode,
        result_bucket: resultBucket(count),
        has_results: count > 0,
        active_filter_count: activeFilterCount,
        has_active_filters: activeFilterCount > 0,
      });
      changedGroups(page, state, pendingSearch.previous).forEach(function (group) {
        trackFilterEvent("Filter Group Committed", page, {
          ...filterGroupProperties(page, group),
          commit_mode: pendingSearch.mode,
          is_active: active.has(group),
        });
      });
    }

    scheduleRender(page);
    const pendingLocation = ui.locationMapUpdates[page];
    if (pendingLocation &&
      pendingLocation.locationKey === locationValueKey(state.locationText) &&
      pendingLocation.boundaryKey === locationBoundaryKey(state.zipBoundary)) {
      delete ui.locationMapUpdates[page];
      requestAnimationFrame(() => requestAnimationFrame(() => {
        window.dash_clientside.set_props(`${page}-location-input`, { loading: false });
      }));
    }
    return result;
  }

  /**
   * Reduce an exact result count to a low-cardinality analytics label.
   * Stable ranges avoid sending exact listing counts as analytics dimensions.
   * @param {number} count Number of matching listings.
   * @returns {string} Analytics bucket for the count.
   */
  function resultBucket(count) {
    if (count === 0) return "0";
    if (count < 10) return "1-9";
    if (count < 50) return "10-49";
    if (count < 200) return "50-199";
    return "200+";
  }

  /**
   * Format a numeric value for compact interface copy.
   * Counts use US separators consistently across the toolbar and drawer.
   * @param {*} value Value that can be converted to a number.
   * @returns {string} Locale-formatted number.
   */
  function formatNumber(value) {
    return new Intl.NumberFormat("en-US").format(Number(value || 0));
  }

  /**
   * Format a price using compact US-dollar notation when appropriate.
   * Smaller values stay exact while larger values use compact notation to fit the chip.
   * @param {*} value Value that can be converted to a number.
   * @returns {string} Human-readable dollar amount.
   */
  function compactCurrency(value) {
    const amount = Number(value);
    if (!Number.isFinite(amount)) return "$0";
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: "USD",
      notation: Math.abs(amount) >= 1000 ? "compact" : "standard",
      maximumFractionDigits: 1,
    }).format(amount);
  }

  /**
   * Describe an active numeric range in a quick-filter chip.
   * Open-ended and single-sided ranges get labels that match the applied filter rule.
   * @param {string} label Short filter name.
   * @param {number[]} value Current lower and upper bounds.
   * @param {number[]} defaults Default lower and upper bounds.
   * @param {boolean} currency Whether bounds represent currency.
   * @returns {string} Concise range label.
   */
  function rangeLabel(label, value, defaults, currency) {
    if (!Array.isArray(value) || !Array.isArray(defaults)) return label;
    const formatter = currency ? compactCurrency : function (number) { return String(number); };
    if (equal(value, defaults)) return label;
    const upperIsOpen = value[1] === null || value[1] === undefined || value[1] === "";
    if (value[0] === defaults[0] && !upperIsOpen) return `${label} ≤ ${formatter(value[1])} \u00D7`;
    if (upperIsOpen) return `${label} ≥ ${formatter(value[0])} \u00D7`;
    return `${label} ${formatter(value[0])}–${formatter(value[1])} \u00D7`;
  }

  /**
   * Update one quick-filter chip to reflect its applied value.
   * Labels and accessibility text use committed state so draft edits are not shown as active.
   * @param {ListingPage} page Listing mode being rendered.
   * @param {string} group Filter group represented by the chip.
   * @param {FilterState} state Applied filter values.
   * @param {FilterState} defaults Default filter values.
   * @returns {void}
   */
  function renderChip(page, group, state, defaults) {
    const button = document.getElementById(`${page}-quick-${group}`);
    if (!button) return;

    const active = activeGroups(page, state).includes(group);
    let text = button.dataset.defaultLabel || button.textContent || group;
    if (!button.dataset.defaultLabel) button.dataset.defaultLabel = text;

    if (active) {
      if (group === "location") {
        const location = locationText(state.locationText) || "Selected area";
        text = `${location.length > 22 ? `${location.slice(0, 21)}…` : location} \u00D7`;
      } else if (group === "price") {
        text = rangeLabel(page === "lease" ? "Rent" : "Price", state.priceRange, defaults.priceRange, true);
      } else if (group === "bedrooms") {
        text = rangeLabel("Beds", state.bedroomsRange, defaults.bedroomsRange, false);
      } else if (group === "bathrooms") {
        text = rangeLabel("Baths", state.bathroomsRange, defaults.bathroomsRange, false);
      } else if (group === "pets") {
        const petLabels = {
          allowed: "Pets allowed",
          possible: "Pets possible",
          unknown: "Pet policy unknown",
          prohibited: "No pets",
        };
        const policies = state.pets;
        const label = Array.isArray(policies) && policies.length > 1
          ? `${policies.length} pet policies`
          : petLabels[policies] || "Pet policy";
        text = `${label} \u00D7`;
      }
    }

    button.textContent = text;
    button.classList.toggle("map-filter-chip--active", active);
    button.setAttribute(
      "aria-label",
      active ? `Remove ${button.dataset.defaultLabel} filter` : `Open ${button.dataset.defaultLabel} filters`
    );
  }

  /**
   * Keep location-entry instructions aligned with the device and tag state.
   * Removal buttons receive location-specific names after rendering. Custom
   * pills already name their buttons without including the decorative kind badge.
   * @param {ListingPage} page Listing mode to update.
   * @returns {void}
   */
  function setLocationInputCues(page) {
    const input = document.getElementById(`${page}-location-input`);
    if (input instanceof HTMLInputElement) {
      input.setAttribute("enterkeyhint", "done");
      input.setAttribute("placeholder", "Search neighborhoods, cities, or ZIPs");
    }
    window.requestAnimationFrame(function () {
      const rootElement = input?.closest(".location-tags-input");
      if (!rootElement) return;
      rootElement.querySelectorAll(".mantine-TagsInput-pill").forEach(function (pill) {
        const removeButton = pill.querySelector("button");
        if (!removeButton) return;
        if (pill.hasAttribute("data-location-kind")) return;
        const copy = pill.cloneNode(true);
        copy.querySelectorAll("button").forEach(function (button) { button.remove(); });
        const label = String(copy.textContent || "").trim();
        if (label) removeButton.setAttribute("aria-label", `Remove ${label}`);
      });
    });
  }

  /**
   * Synchronize toolbar labels, counts, and chips with filter state.
   * Desktop exposure is recorded here because the sidebar does not need a drawer click.
   * @param {ListingPage} page Listing mode to render.
   * @returns {void}
   */
  function render(page) {
    setLocationInputCues(page);

    if (window.innerWidth >= DESKTOP_BREAKPOINT) trackPanelView(page);

    const appliedState = ui.applied[page];
    const defaults = ui.defaults[page];
    if (!appliedState || !defaults) return;

    const active = activeGroups(page, appliedState);
    ["location", "price", "bedrooms", "bathrooms"].forEach(function (group) {
      renderChip(page, group, appliedState, defaults);
    });
    if (page === "lease") renderChip(page, "pets", appliedState, defaults);

    const more = document.getElementById(`${page}-quick-more`);
    const visibleGroups = page === "lease"
      ? new Set(["location", "price", "bedrooms", "bathrooms", "pets"])
      : new Set(["location", "price", "bedrooms", "bathrooms"]);
    const advancedCount = active.filter(function (name) { return !visibleGroups.has(name); }).length;
    if (more) {
      more.textContent = advancedCount ? `More · ${advancedCount}` : "More";
      more.classList.toggle("map-filter-chip--active", advancedCount > 0);
      more.setAttribute("aria-label", advancedCount ? `Open filters; ${advancedCount} more active` : "Open more filters");
    }

    const badge = document.getElementById(`${page}-filter-count-badge`);
    if (badge) {
      badge.textContent = String(active.length);
      badge.hidden = active.length === 0;
    }

    const noun = page === "lease" ? "rentals" : "homes";
    const appliedCount = ui.appliedCounts[page];
    const previewCount = ui.previewCounts[page];
    const mapCount = document.getElementById(`${page}-map-result-count`);
    if (mapCount && Number.isFinite(appliedCount)) {
      mapCount.textContent = `${formatNumber(appliedCount)} ${noun}`;
    }

    const panelCount = document.getElementById(`${page}-filter-panel-count`);
    if (panelCount && Number.isFinite(previewCount)) {
      panelCount.textContent = previewCount === 0
        ? `No ${noun} match. Try widening your filters or choose Clear all.`
        : `${formatNumber(previewCount)} matching ${noun}`;
    }

    const applyButton = document.getElementById(`${page}-filter-apply-button`);
    if (applyButton && Number.isFinite(previewCount)) {
      // Keep the draft open when applying it would leave the visitor on an empty map.
      applyButton.disabled = previewCount === 0;
      applyButton.textContent = previewCount === 0
        ? "No matches"
        : `Show ${formatNumber(previewCount)} ${noun}`;
      applyButton.setAttribute("aria-label", previewCount === 0
        ? `No matching ${noun}`
        : `Apply filters and show ${formatNumber(previewCount)} matching ${noun}`);
    }
  }

  /**
   * Schedule a toolbar refresh on the browser's next paint.
   * Deferring DOM work lets related state updates settle before labels are recomputed.
   * @param {ListingPage} page Listing mode to render.
   * @returns {void}
   */
  function scheduleRender(page) {
    window.requestAnimationFrame(function () { render(page); });
  }

  /**
   * Write selected filter-state fields back to their Dash controls.
   * Hybrid ranges update both exact-value inputs, while unrelated controls can be left untouched.
   * @param {ListingPage} page Listing mode whose controls should change.
   * @param {FilterState} state Values to restore.
   * @param {string[]} [keys] State fields to write; defaults to every field.
   * @returns {void}
   */
  function setStateProps(page, state, keys) {
    if (!state || !window.dash_clientside || typeof window.dash_clientside.set_props !== "function") {
      return;
    }
    const mapping = CONTROL_MAP[page];
    (keys || Object.keys(mapping)).forEach(function (key) {
      const target = mapping[key];
      if (!target || !(key in state)) return;
      if (!Array.isArray(target) && target.minimum && target.maximum) {
        const range = Array.isArray(state[key]) ? state[key] : [0, null];
        const minimumProps = {};
        const maximumProps = {};
        minimumProps[target.minimum[1]] = range[0];
        maximumProps[target.maximum[1]] = range[1] ?? "";
        window.dash_clientside.set_props(target.minimum[0], minimumProps);
        window.dash_clientside.set_props(target.maximum[0], maximumProps);
        return;
      }
      const props = {};
      props[target[1]] = clone(state[key]);
      window.dash_clientside.set_props(target[0], props);
    });
  }

  /**
   * Reset one active filter group and immediately update the map.
   * A short forced-apply window keeps mobile chip actions from becoming uncommitted drafts.
   * @param {ListingPage} page Listing mode being changed.
   * @param {string} group Filter group to reset.
   * @returns {void}
   */
  function removeGroup(page, group) {
    const defaults = ui.defaults[page];
    const keys = GROUPS[page] && GROUPS[page][group];
    if (!defaults || !keys) return;
    delete ui.restoring[page];
    ui.forceApplyUntil[page] = Date.now() + 750;
    setStateProps(page, defaults, keys.concat(group === "location" ? ["zipBoundary"] : []));
    root.analytics?.trackEvent?.("Applied Filter Removed", { page, filter: group, ui: "adaptive-sheet-v1" });
  }

  /**
   * Restore every changed filter control to its page default.
   * Only changed fields are written so clearing filters does not trigger needless callbacks.
   * @param {ListingPage} page Listing mode being cleared.
   * @returns {void}
   */
  function clearFilters(page) {
    const defaults = ui.defaults[page];
    if (!defaults) return;
    delete locationAttempts[page];
    delete ui.restoring[page];
    const current = ui.drafts[page] || ui.applied[page] || {};
    const changedKeys = Object.keys(CONTROL_MAP[page]).filter(function (key) {
      return !equal(current[key], defaults[key]);
    });
    setStateProps(page, defaults, changedKeys);
    root.analytics?.trackEvent?.("Filters Cleared", { page, ui: "adaptive-sheet-v1" });
  }

  /**
   * Find the responsive filter panel for a listing page.
   * Panels are page-scoped so buy and lease controls can coexist without ambiguous lookups.
   * @param {ListingPage} page Listing mode to locate.
   * @returns {HTMLElement | null} Matching panel, when mounted.
   */
  function panelFor(page) {
    return document.querySelector(`[data-filter-panel='${page}']`);
  }

  /**
   * Find every control that can open a page's filter panel.
   * This includes toolbar chips and other entry points such as prompts.
   * @param {ListingPage} page Listing mode to locate.
   * @returns {NodeListOf<HTMLElement>} Matching toolbar and prompt controls.
   */
  function toolbarTriggers(page) {
    return document.querySelectorAll(`[data-filter-open='${page}']`);
  }

  /**
   * Count exposure once for each mounted panel and presentation.
   * A new page mount gets its own exposure while repeated drawer opens use the same denominator.
   * @param {ListingPage} page Listing mode that owns the visible controls.
   */
  function trackPanelView(page) {
    const panel = panelFor(page);
    if (!panel || typeof root.analytics?.trackEvent !== "function") return;
    const layout = filterLayout();
    if (!viewedPanels.has(panel)) viewedPanels.set(panel, new Set());
    const layouts = viewedPanels.get(panel);
    if (layouts.has(layout)) return;
    layouts.add(layout);
    trackFilterEvent("Filter Panel Viewed", page);
  }

  /**
   * Remember how a location was submitted until the resolver confirms it.
   * Keep the earlier input key in memory so duplicate or rejected entries do not count as resolved.
   * @param {ListingPage} page Listing mode that owns the input.
   * @param {string} method Submission method.
   */
  function trackLocationAttempt(page, method) {
    const previous = ui.drafts[page]?.locationText;
    const attempt = { previous: Array.isArray(previous) ? previous : [previous], method };
    locationAttempts[page] = attempt;
    window.setTimeout(function () {
      if (locationAttempts[page] === attempt) delete locationAttempts[page];
    }, 15_000);
    trackFilterEvent("Location Added", page, { method });
  }

  /**
   * Record a user-requested expansion with a stable section key.
   * The label remains available for charts that group earlier events by heading.
   * @param {ListingPage} page Listing mode that owns the section.
   * @param {string} section Section key shared with the quick-filter buttons.
   * @param {string} source Header or shortcut that requested the expansion.
   */
  function trackSectionOpen(page, section, source) {
    trackFilterEvent("Filter Section Opened", page, {
      section: SECTION_LABELS[section], section_id: section, source,
    });
  }

  /**
   * Open the responsive panel and optionally focus a filter section.
   * Mobile mode makes the map inert and moves keyboard focus into the modal drawer.
   * @param {ListingPage} page Listing mode to open.
   * @param {HTMLElement | null} trigger Control that requested the panel.
   * @param {string} [section] Accordion section to reveal.
   * @returns {void}
   */
  function openPanel(page, trigger, section) {
    if (window.innerWidth >= DESKTOP_BREAKPOINT) {
      focusSection(page, section);
      return;
    }
    const panel = panelFor(page);
    const backdrop = document.getElementById(`${page}-filter-backdrop`);
    const main = document.getElementById(`${page}-map-main`);
    if (!panel || !backdrop) return;

    ui.lastTrigger = trigger || document.activeElement;
    ui.openedAt[page] = Date.now();
    panel.classList.add("is-open");
    trackPanelView(page);
    backdrop.classList.add("is-open");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    document.body.classList.add("filter-panel-open");
    if (main) main.inert = true;
    toolbarTriggers(page).forEach(function (item) { item.setAttribute("aria-expanded", "true"); });

    const title = document.getElementById(`${page}-filter-panel-title`);
    window.setTimeout(function () {
      if (!panel.classList.contains("is-open")) return;
      const activeElement = document.activeElement;
      // A touch user can reach a control before this delayed focus handoff.
      // Do not steal focus and dismiss an open combobox in that case.
      if (
        activeElement instanceof HTMLElement
        && panel.contains(activeElement)
        && activeElement !== title
        && activeElement !== panel
      ) return;
      (title || panel).focus({ preventScroll: true });
      focusSection(page, section, true);
    }, 180);

    root.analytics?.trackEvent?.("Filter Drawer Opened", {
      page,
      source: trigger && trigger.dataset.filterSource || "unknown",
      presentation: window.innerWidth < 768 ? "bottom-sheet" : "side-drawer",
      ui: "adaptive-sheet-v1",
    });
  }

  /**
   * Close the responsive panel and optionally discard draft edits.
   * Location controls are restored only when changed because they trigger geocoding callbacks.
   * @param {ListingPage} page Listing mode to close.
   * @param {string} source Interaction used to close the panel.
   * @param {boolean} restore Whether applied values should replace the draft.
   * @returns {void}
   */
  function closePanel(page, source, restore) {
    const panel = panelFor(page);
    const backdrop = document.getElementById(`${page}-filter-backdrop`);
    const main = document.getElementById(`${page}-map-main`);
    if (!panel || !panel.classList.contains("is-open")) return;

    if (restore) {
      delete locationAttempts[page];
      const applied = ui.applied[page] || {};
      const draft = ui.drafts[page] || {};
      const locationKeys = new Set(["locationText", "nearbyZip", "zipBoundary"]);
      const changedKeys = Object.keys(CONTROL_MAP[page]).filter(function (key) {
        // Local controls are cheap to restore and this closes the rapid-dismiss race.
        if (!locationKeys.has(key)) return true;
        // Location changes invoke geocoding callbacks, so only restore them when needed.
        return !equal(draft[key], applied[key]);
      });
      ui.restoring[page] = {
        state: clone(applied),
        expires: Date.now() + 350,
      };
      ui.drafts[page] = clone(applied);
      setStateProps(page, applied, changedKeys);
    }
    panel.classList.remove("is-open");
    backdrop?.classList.remove("is-open");
    panel.setAttribute("role", "complementary");
    panel.removeAttribute("aria-modal");
    document.body.classList.remove("filter-panel-open");
    if (main) main.inert = false;
    toolbarTriggers(page).forEach(function (item) { item.setAttribute("aria-expanded", "false"); });

    const duration = ui.openedAt[page] ? Math.round((Date.now() - ui.openedAt[page]) / 1000) : 0;
    root.analytics?.trackEvent?.("Filter Drawer Closed", {
      page,
      source,
      duration: duration < 10 ? "0-9s" : duration < 30 ? "10-29s" : "30s+",
      ui: "adaptive-sheet-v1",
    });

    const focusTarget = ui.lastTrigger;
    if (focusTarget && typeof focusTarget.focus === "function" && focusTarget.isConnected) {
      window.setTimeout(function () { focusTarget.focus(); }, 160);
    }
  }

  const SECTION_LABELS = Object.freeze({
      listed_date: "Listed Date",
      location: "Location",
      subtypes: "Home Type",
      monthly_rent: "Monthly Rent",
      rent_control: "Rent Control",
      bedrooms: "Bedrooms",
      bathrooms: "Bathrooms",
      pet_policy: "Pet Policy",
      amenities: "Amenities",
      deposits: "Deposits",
      furnished: "Furnished",
      parking_spaces: "Parking Spaces",
      isp_speed: "Internet Service Provider (ISP) Speed",
      laundry: "Laundry",
      ppsqft: "Price Per Sqft",
      rental_terms: "Rental Terms",
      square_footage: "Square Footage",
      year_built: "Year Built",
      list_price: "List Price",
      hoa_fees: "HOA Fees",
      hoa_fee_frequency: "HOA Fee Frequency",
      lot_size: "Lot Size",
  });

  const ACCORDION_DEFAULTS = Object.freeze({
    lease: Object.freeze({
      desktop: Object.freeze([
        "location", "monthly_rent", "subtypes", "bedrooms", "pet_policy",
      ]),
      compact: Object.freeze(["location", "monthly_rent", "subtypes"]),
    }),
    buy: Object.freeze({
      desktop: Object.freeze([
        "location", "list_price", "subtypes", "bedrooms",
      ]),
      compact: Object.freeze(["location", "list_price", "subtypes"]),
    }),
  });

  /**
   * Scroll to and focus a named filter accordion section.
   * Delayed focus allows the drawer animation to start without stealing a control the user reached.
   * @param {ListingPage} page Listing mode containing the accordion.
   * @param {string} [section] Section key to focus.
   * @param {boolean} [preserveUserFocus=false] Avoid overriding a control the
   * user reached while the drawer was opening.
   * @returns {void}
   */
  function focusSection(page, section, preserveUserFocus = false) {
    if (!section) return;
    const accordion = document.getElementById(`${page}-options-accordion`);
    const expected = SECTION_LABELS[section];
    if (!accordion || !expected) return;
    window.setTimeout(function () {
      const panel = panelFor(page);
      const title = document.getElementById(`${page}-filter-panel-title`);
      const activeElement = document.activeElement;
      if (
        preserveUserFocus
        && panel
        && activeElement instanceof HTMLElement
        && panel.contains(activeElement)
        && activeElement !== title
        && activeElement !== panel
      ) return;
      const button = Array.from(accordion.querySelectorAll(".accordion-button")).find(function (item) {
        return String(item.textContent || "").trim() === expected;
      });
      if (!button) return;
      button.scrollIntoView({ behavior: "smooth", block: "start" });
      button.focus({ preventScroll: true });
    }, 220);
  }

  /**
   * Commit the visible free-form location text with the TagsInput's native
   * Enter behavior. The adjacent button gives touch users the same action
   * without requiring a particular software-keyboard layout.
   * @param {ListingPage} page Listing mode whose location control is updated.
   * @returns {void}
   */
  function addTypedLocation(page) {
    const input = document.getElementById(`${page}-location-input`);
    if (!(input instanceof HTMLInputElement) || !input.value.trim()) return;
    input.focus({ preventScroll: true });
    input.dispatchEvent(new KeyboardEvent("keydown", {
      key: "Enter",
      code: "Enter",
      bubbles: true,
      cancelable: true,
    }));
  }

  /**
   * Route delegated clicks to open, close, apply, clear, or remove actions.
   * Delegation captures a collapsed header before Bootstrap changes aria-expanded
   * and captures location submissions before Dash starts the lookup.
   * @param {MouseEvent} event Captured document click.
   * @returns {void}
   */
  function clickHandler(event) {
    const heading = event.target.closest(".options-accordion button.accordion-button");
    if (heading?.getAttribute("aria-expanded") === "false") {
      const accordion = heading.closest(".options-accordion");
      const page = currentPage();
      if (accordion.id === `${page}-options-accordion`) {
        const label = heading.textContent.trim();
        const section = Object.keys(SECTION_LABELS).find((key) => SECTION_LABELS[key] === label);
        if (section) trackSectionOpen(page, section, "header");
      }
    }

    const locationRemoveTrigger = event.target.closest(
      ".location-tags-input .mantine-TagsInput-pill button"
    );
    if (locationRemoveTrigger) {
      root.analytics?.trackEvent?.("Location Removed", {
        page: currentPage(),
        method: "chip",
      });
    }

    const suggestionTrigger = event.target.closest("[role='option']");
    const activeInput = document.activeElement;
    if (
      suggestionTrigger
      && activeInput instanceof HTMLInputElement
      && /^(lease|buy)-location-input$/.test(activeInput.id)
    ) {
      trackLocationAttempt(currentPage(), "suggestion_pointer");
    }

    const locationAddTrigger = event.target.closest(".location-add-button");
    if (locationAddTrigger) {
      const page = locationAddTrigger.id.startsWith("buy-") ? "buy" : "lease";
      event.preventDefault();
      trackLocationAttempt(page, "add_button");
      addTypedLocation(page);
      return;
    }

    const openTrigger = event.target.closest("[data-filter-open]");
    if (openTrigger) {
      const page = openTrigger.dataset.filterOpen;
      const group = openTrigger.dataset.filterGroup;
      if (group && openTrigger.classList.contains("map-filter-chip--active")) {
        event.preventDefault();
        removeGroup(page, group);
        return;
      }
      openPanel(page, openTrigger, openTrigger.dataset.filterSection);
      return;
    }

    const clearTrigger = event.target.closest("[data-filter-clear]");
    if (clearTrigger) {
      clearFilters(clearTrigger.dataset.filterClear);
      return;
    }

    const applyTrigger = event.target.closest("[data-filter-apply]");
    if (applyTrigger) {
      const page = applyTrigger.dataset.filterApply;
      closePanel(page, "apply", false);
      return;
    }

    const closeTrigger = event.target.closest("[data-filter-close]");
    if (closeTrigger) {
      closePanel(
        closeTrigger.dataset.filterClose,
        closeTrigger.dataset.filterCloseSource || "dismiss",
        true
      );
    }
  }

  /**
   * Collect visible controls that participate in the panel's focus trap.
   * Hidden controls are excluded so Tab wrapping follows the visible drawer UI.
   * @param {HTMLElement} panel Open filter panel.
   * @returns {HTMLElement[]} Visible keyboard-focusable descendants.
   */
  function focusableElements(panel) {
    return Array.from(panel.querySelectorAll(
      "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), " +
      "textarea:not([disabled]), [tabindex]:not([tabindex='-1'])"
    )).filter(function (element) {
      return !element.hidden && element.getClientRects().length > 0;
    });
  }

  /**
   * Capture location submission before the tags input handles Enter.
   * The control can consume the key and clear its text before document bubbling.
   * @param {KeyboardEvent} event Captured keyboard event.
   */
  function trackLocationKey(event) {
    if (
      event.isTrusted
      && event.key === "Enter"
      && event.target instanceof HTMLInputElement
      && /^(lease|buy)-location-input$/.test(event.target.id)
      && event.target.value.trim()
    ) {
      trackLocationAttempt(currentPage(), event.target.getAttribute("aria-activedescendant")
        ? "suggestion_keyboard" : "free_form_keyboard");
    }
  }

  /**
   * Handle Escape dismissal and Tab wrapping inside an open panel.
   * Escape first belongs to an expanded location combobox, and otherwise closes the drawer.
   * @param {KeyboardEvent} event Document keyboard event.
   * @returns {void}
   */
  function keyHandler(event) {
    const page = currentPage();
    const panel = panelFor(page);
    if (!panel || !panel.classList.contains("is-open")) return;

    if (
      event.key === "Escape"
      && event.target instanceof HTMLInputElement
      && /^(lease|buy)-location-input$/.test(event.target.id)
      && event.target.getAttribute("aria-expanded") === "true"
    ) {
      // Let the combobox consume Escape before treating it as drawer dismissal.
      return;
    }

    if (event.key === "Escape") {
      event.preventDefault();
      closePanel(page, "escape", true);
      return;
    }

    if (event.key !== "Tab") return;
    const focusable = focusableElements(panel);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  /**
   * Reset modal-only state when the viewport enters desktop mode.
   * A resize clears the backdrop, dialog semantics, and map inert state left by mobile mode.
   * @returns {void}
   */
  function syncBreakpoint() {
    ["lease", "buy"].forEach(function (page) {
      const panel = panelFor(page);
      const main = document.getElementById(`${page}-map-main`);
      if (!panel) return;
      if (window.innerWidth >= DESKTOP_BREAKPOINT) {
        panel.classList.remove("is-open");
        document.getElementById(`${page}-filter-backdrop`)?.classList.remove("is-open");
        panel.setAttribute("role", "complementary");
        panel.removeAttribute("aria-modal");
        if (main) main.inert = false;
      }
    });
    if (window.innerWidth >= DESKTOP_BREAKPOINT) {
      document.body.classList.remove("filter-panel-open");
    }
  }

  /**
   * Attach one-time analytics after the Leaflet map becomes available.
   * Bounded polling handles late map mounting, and a map flag prevents duplicate event listeners.
   * @returns {void}
   */
  function attachFirstMapInteraction() {
    const page = currentPage();
    ui.pageStartedAt[page] = ui.pageStartedAt[page] || Date.now();
    let attempts = 0;
    const timer = window.setInterval(function () {
      attempts += 1;
      const map = root.mapGestureControls?.getMap?.();
      if (!map && attempts < 30) return;
      window.clearInterval(timer);
      if (!map || map.__adaptiveFilterAnalyticsBound) return;
      map.__adaptiveFilterAnalyticsBound = true;
      map.once("movestart zoomstart click", function () {
        const seconds = Math.round((Date.now() - ui.pageStartedAt[page]) / 1000);
        root.analytics?.trackEvent?.("First Map Interaction", {
          page,
          elapsed: seconds < 5 ? "0-4s" : seconds < 15 ? "5-14s" : seconds < 45 ? "15-44s" : "45s+",
          ui: "adaptive-sheet-v1",
        });
      });
    }, 300);
  }

  ui.render = render;
  ui.restore = setStateProps;

  window.dash_clientside = Object.assign({}, window.dash_clientside, {
    clientside: Object.assign({}, window.dash_clientside && window.dash_clientside.clientside, {
      /**
       * Synchronize a finite display slider with exact range fields.
       * Clearing Maximum intentionally keeps the slider at its visual cap while
       * representing an unbounded filter in the exact field.
       * @returns {Array<*>} Slider, minimum field, and maximum field updates.
       */
      syncHybridRangeFilter: function (
        sliderRange, minimumInput, maximumInput, _minimumClearClicks,
        _maximumClearClicks,
        sliderMinimum, sliderMaximum
      ) {
        const noUpdate = window.dash_clientside.no_update;
        const triggered = triggeredIds();
        const minimumTriggered = triggered.some(function (id) {
          return id.endsWith("_minimum_input");
        });
        const maximumTriggered = triggered.some(function (id) {
          return id.endsWith("_maximum_input");
        });
        const minimumClearTriggered = triggered.some(function (id) {
          return id.endsWith("_minimum_clear");
        });
        const maximumClearTriggered = triggered.some(function (id) {
          return id.endsWith("_maximum_clear");
        });
        const hiddenClear = { visibility: "hidden" };
        const visibleClear = { visibility: "visible" };
        const lowerLimit = Number(sliderMinimum);
        const upperLimit = Number(sliderMaximum);
        const clamp = function (value) {
          return Math.min(upperLimit, Math.max(lowerLimit, value));
        };
        const selected = Array.isArray(sliderRange)
          ? [Number(sliderRange[0]), Number(sliderRange[1])]
          : [lowerLimit, upperLimit];
        const clearVisibility = function (visible) {
          return visible ? visibleClear : hiddenClear;
        };

        if (minimumClearTriggered) {
          const currentMaximum = finiteFieldNumber(maximumInput);
          const visualMaximum = clamp(currentMaximum === null ? upperLimit : currentMaximum);
          return [
            [lowerLimit, visualMaximum],
            String(lowerLimit),
            noUpdate,
            hiddenClear,
            clearVisibility(currentMaximum !== null),
          ];
        }

        if (maximumClearTriggered) {
          const currentMinimum = finiteFieldNumber(minimumInput);
          const visualMinimum = clamp(currentMinimum === null ? lowerLimit : currentMinimum);
          return [
            [visualMinimum, upperLimit],
            noUpdate,
            "",
            clearVisibility(currentMinimum !== null && currentMinimum > lowerLimit),
            hiddenClear,
          ];
        }

        if (!minimumTriggered && !maximumTriggered) {
          const currentMinimum = finiteFieldNumber(minimumInput);
          const currentMaximum = finiteFieldNumber(maximumInput);
          const preserveMinimum = selected[0] >= upperLimit && currentMinimum > upperLimit;
          const preserveMaximum = selected[1] >= upperLimit && (
            currentMaximum === null || currentMaximum >= upperLimit
          );
          return [
            noUpdate,
            preserveMinimum ? noUpdate : selected[0],
            preserveMaximum ? noUpdate : selected[1],
            clearVisibility((preserveMinimum ? currentMinimum : selected[0]) > lowerLimit),
            preserveMaximum && currentMaximum === null ? hiddenClear : visibleClear,
          ];
        }

        let minimum = finiteFieldNumber(minimumInput);
        let maximum = finiteFieldNumber(maximumInput);
        let minimumUpdate = noUpdate;
        let maximumUpdate = noUpdate;
        if (minimum === null || minimum < 0) {
          minimum = Math.max(0, lowerLimit);
          minimumUpdate = minimum;
        }
        if (maximum !== null && maximum < 0) {
          maximum = 0;
          maximumUpdate = maximum;
        }
        if (maximum !== null && minimum > maximum) {
          if (maximumTriggered && !minimumTriggered) {
            minimum = maximum;
            minimumUpdate = minimum;
          } else {
            maximum = minimum;
            maximumUpdate = maximum;
          }
        }

        const visualMinimum = clamp(minimum);
        const visualMaximum = clamp(maximum === null ? upperLimit : maximum);
        return [
          [Math.min(visualMinimum, visualMaximum), Math.max(visualMinimum, visualMaximum)],
          minimumUpdate,
          maximumUpdate,
          clearVisibility(minimum > lowerLimit),
          maximum === null ? hiddenClear : visibleClear,
        ];
      },

      /**
       * Capture rental controls in Dash callback order and stage or apply them.
       * Amenity choices travel with the draft so mobile previews and resets match the map.
       * @returns {Array<*>} Draft and applied values for the callback outputs.
       */
      captureLeaseFilterState: function (
        priceMinimum, priceMaximum, priceUpperBound,
        bedroomsRange, bedroomsUpperBound,
        bathroomsRange, bathroomsUpperBound, pets,
        sqftMinimum, sqftMaximum, sqftUpperBound, sqftMissing,
        ppsqftMinimum, ppsqftMaximum, ppsqftUpperBound, ppsqftMissing,
        parkingRange, parkingUpperBound, parkingMissing, yearRange, yearMissing,
        terms, termsMissing, furnished, furnishedMissing,
        securityMinimum, securityMaximum, securityUpperBound, securityMissing,
        petDepositMinimum, petDepositMaximum, petDepositUpperBound, petDepositMissing,
        keyDepositMinimum, keyDepositMaximum, keyDepositUpperBound, keyDepositMissing,
        otherDepositMinimum, otherDepositMaximum, otherDepositUpperBound, otherDepositMissing,
        laundry, laundryMissing, subtypes, listedRange, dateStart, dateEnd,
        dateMissing, downloadRange, uploadRange, ispMissing, rentControl,
        locationText, nearbyZip, zipBoundary, requiredAmenities, _applyClicks, _viewport, currentApplied
      ) {
        const priceRange = exactRange(priceMinimum, priceMaximum);
        const sqftRange = exactRange(sqftMinimum, sqftMaximum);
        const ppsqftRange = exactRange(ppsqftMinimum, ppsqftMaximum);
        const securityRange = exactRange(securityMinimum, securityMaximum);
        const petDepositRange = exactRange(petDepositMinimum, petDepositMaximum);
        const keyDepositRange = exactRange(keyDepositMinimum, keyDepositMaximum);
        const otherDepositRange = exactRange(otherDepositMinimum, otherDepositMaximum);
        return finalizeCapture("lease", {
          priceRange, priceUpperBound, bedroomsRange, bedroomsUpperBound,
          bathroomsRange, bathroomsUpperBound, pets,
          sqftRange, sqftUpperBound, sqftMissing,
          ppsqftRange, ppsqftUpperBound, ppsqftMissing,
          parkingRange, parkingUpperBound, parkingMissing, yearRange, yearMissing,
          terms, termsMissing, furnished, furnishedMissing,
          securityRange, securityUpperBound, securityMissing,
          petDepositRange, petDepositUpperBound, petDepositMissing,
          keyDepositRange, keyDepositUpperBound, keyDepositMissing,
          otherDepositRange, otherDepositUpperBound, otherDepositMissing,
          laundry, laundryMissing, subtypes, listedRange, dateStart, dateEnd,
          dateMissing, downloadRange, uploadRange, ispMissing, rentControl,
          locationText, nearbyZip, zipBoundary, requiredAmenities,
        }, currentApplied);
      },

      /**
       * Capture for-sale controls in Dash callback order and stage or apply them.
       * Amenity choices travel with the draft so mobile previews and resets match the map.
       * @returns {Array<*>} Draft and applied values for the callback outputs.
       */
      captureBuyFilterState: function (
        priceMinimum, priceMaximum, priceUpperBound,
        bedroomsRange, bedroomsUpperBound,
        bathroomsRange, bathroomsUpperBound,
        sqftMinimum, sqftMaximum, sqftUpperBound, sqftMissing,
        ppsqftMinimum, ppsqftMaximum, ppsqftUpperBound, ppsqftMissing,
        lotSizeMinimum, lotSizeMaximum, lotSizeUpperBound, lotSizeMissing,
        yearRange, yearMissing,
        subtypes, listedRange, dateStart, dateEnd, dateMissing,
        hoaMinimum, hoaMaximum, hoaUpperBound, hoaMissing, hoaFrequency,
        downloadRange, uploadRange, ispMissing,
        locationText, nearbyZip, zipBoundary, requiredAmenities, _applyClicks, _viewport, currentApplied
      ) {
        const priceRange = exactRange(priceMinimum, priceMaximum);
        const sqftRange = exactRange(sqftMinimum, sqftMaximum);
        const ppsqftRange = exactRange(ppsqftMinimum, ppsqftMaximum);
        const lotSizeRange = exactRange(lotSizeMinimum, lotSizeMaximum);
        const hoaRange = exactRange(hoaMinimum, hoaMaximum);
        return finalizeCapture("buy", {
          priceRange, priceUpperBound, bedroomsRange, bedroomsUpperBound,
          bathroomsRange, bathroomsUpperBound,
          sqftRange, sqftUpperBound, sqftMissing,
          ppsqftRange, ppsqftUpperBound, ppsqftMissing,
          lotSizeRange, lotSizeUpperBound, lotSizeMissing, yearRange, yearMissing,
          subtypes, listedRange, dateStart, dateEnd, dateMissing,
          hoaRange, hoaUpperBound, hoaMissing, hoaFrequency,
          downloadRange, uploadRange, ispMissing,
          locationText, nearbyZip, zipBoundary, requiredAmenities,
        }, currentApplied);
      },

      /**
       * Preview the number of rentals matching draft values.
       * @param {FilterState} state Draft rental filters.
       * @param {FeatureCollection} fullGeojson Source rental listings.
       * @returns {{count: number | null, updatedAt?: number}} Preview metadata.
       */
      previewLeaseFilterState: function (state, fullGeojson) {
        return preview("lease", state, fullGeojson);
      },
      /**
       * Preview the number of homes matching draft values.
       * @param {FilterState} state Draft for-sale filters.
       * @param {FeatureCollection} fullGeojson Source for-sale listings.
       * @returns {{count: number | null, updatedAt?: number}} Preview metadata.
       */
      previewBuyFilterState: function (state, fullGeojson) {
        return preview("buy", state, fullGeojson);
      },
      /**
       * Apply committed rental filters to the map data.
       * @param {FilterState} state Applied rental filters.
       * @param {FeatureCollection} fullGeojson Source rental listings.
       * @returns {FeatureCollection | *} Filtered data or Dash's no-update value.
       */
      applyLeaseFilterState: function (state, fullGeojson) {
        return apply("lease", state, fullGeojson);
      },
      /**
       * Apply committed for-sale filters to the map data.
       * @param {FilterState} state Applied for-sale filters.
       * @param {FeatureCollection} fullGeojson Source for-sale listings.
       * @returns {FeatureCollection | *} Filtered data or Dash's no-update value.
       */
      applyBuyFilterState: function (state, fullGeojson) {
        return apply("buy", state, fullGeojson);
      },

      /**
       * Show the inline status while location resolution and its map update are pending.
       * The same loading prop drives the field loader, so both indicators end together.
       * @param {boolean} loading Whether the latest location change is still being applied.
       * @returns {{display: string}} Inline status visibility.
       */
      syncLocationResolverSpinner: function (loading) {
        return { display: loading ? "flex" : "none" };
      },

      /**
       * Apply viewport-specific defaults or add a quick-filter target to the
       * accordion's expanded sections. Only a shortcut that expands a section
       * contributes an open event, so breakpoint changes cannot count as interest.
       * @returns {string[] | *} Expanded section keys or Dash's no-update value.
       */
      openFilterAccordionSection: function () {
        const args = Array.prototype.slice.call(arguments);
        const current = Array.isArray(args[args.length - 1]) ? args[args.length - 1] : [];
        const id = triggeredIds()[0] || "";
        const page = id.startsWith("buy-") ? "buy" : id.startsWith("lease-") ? "lease" : currentPage();
        if (id === "viewport-listener") {
          const viewportEvent = args[0];
          const isCompact = viewportEvent && typeof viewportEvent["detail.isMobile"] === "boolean"
            ? viewportEvent["detail.isMobile"]
            : window.innerWidth < DESKTOP_BREAKPOINT;
          const mode = isCompact ? "compact" : "desktop";
          ui.accordionModes = ui.accordionModes || {};
          if (ui.accordionModes[page] === mode) return window.dash_clientside.no_update;
          ui.accordionModes[page] = mode;
          return ACCORDION_DEFAULTS[page][mode].slice();
        }
        const button = document.getElementById(id);
        if (button?.classList.contains("map-filter-chip--active")) {
          return window.dash_clientside.no_update;
        }
        const section = button?.dataset.filterSection;
        if (!section) return window.dash_clientside.no_update;
        if (current.includes(section)) return current;
        trackSectionOpen(page, section, "quick_filter");
        return current.concat(section);
      },
    }),
  });

  // Capture the interaction before Dash's React handlers consume component clicks.
  document.addEventListener("click", clickHandler, true);
  document.addEventListener("keydown", trackLocationKey, true);
  document.addEventListener("keydown", keyHandler);
  window.addEventListener("resize", syncBreakpoint, { passive: true });
  window.addEventListener("orientationchange", syncBreakpoint, { passive: true });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attachFirstMapInteraction, { once: true });
  } else {
    attachFirstMapInteraction();
  }
})();
