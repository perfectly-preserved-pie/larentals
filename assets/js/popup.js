// This is a JavaScript file to customize the Leaflet popup.
// It should be used with dl.GeoJSON's `onEachFeature` option.
// See https://github.com/perfectly-preserved-pie/larentals/issues/86#issuecomment-1585304809

/**
 * @typedef {{ properties?: Record<string, unknown> }} PopupFeature
 */

/**
 * @typedef {{
 * bindPopup: (content: string, options?: Record<string, unknown>) => unknown,
 * on: (eventName: string, handler: () => void) => unknown,
 * getPopup?: () => ({
 * getElement?: () => HTMLElement | null,
 * setContent?: (content: string) => unknown,
 * } | null),
 * _map?: { getContainer?: () => HTMLElement | null } | null,
 * }} PopupLayer
 */

(function () {
    "use strict";

    /** @type {Map<string, Promise<Record<string, unknown>>>} */
    const listingDetailFetchCache = new Map();
    const propertyRecordsTypes = new Map([
        ["apartment", "apartment"],
        ["studio", "apartment"],
        ["condominium", "condo"],
        ["condo", "condo"],
        ["single family residence", "single_family"],
        ["sfr", "single_family"],
        ["townhouse", "townhouse"],
        ["townhome", "townhouse"],
        ["duplex", "multifamily"],
        ["triplex", "multifamily"],
        ["quadplex", "multifamily"],
    ]);

    /**
     * Track external links rendered dynamically in a listing popup.
     * Browsers use auxclick for middle-button navigation and also emit it for right clicks.
     * Property reports have their own event to keep provider funnels comparable.
     * @param {MouseEvent} event Delegated link activation.
     */
    function trackListingLinkClick(event) {
        if (event.type === "auxclick" && event.button !== 1) return;
        const target = event.target;
        const link = target && typeof target.closest === "function"
            ? target.closest(".plausible-listing-link, .listing-popup__property-records")
            : null;
        if (!link) return;
        const activation = event.type === "auxclick" ? "middle" : "primary";
        const analytics = window.larentals?.analytics;
        if (link.classList.contains("listing-popup__property-records")) {
            analytics?.trackPropertyRecordsLinkClicked(activation, link.dataset.propertyType);
        } else {
            analytics?.trackListingLinkClicked(activation);
        }
    }

    document.addEventListener("click", trackListingLinkClick);
    document.addEventListener("auxclick", trackListingLinkClick);

    /**
     * Escape text for safe HTML interpolation.
     * This protects listing and provider values inserted into popup markup.
     *
     * @param {unknown} value Raw text value.
     * @returns {string} Escaped string.
     */
    function escapeHtml(value) {
        const s = value === null || value === undefined ? "" : String(value);
        return s
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#039;");
    }

    /**
     * Normalize nullable strings.
     * Empty text and common serialized null markers are treated as missing values.
     *
     * @param {unknown} value Raw string-like value.
     * @returns {string|null} Trimmed string or `null`.
     */
    function normalizeNullableString(value) {
        if (value === null || value === undefined) return null;
        const normalized = String(value).trim();
        if (!normalized || ["none", "null", "nan"].includes(normalized.toLowerCase())) {
            return null;
        }
        return normalized;
    }

    /**
     * Parse a listing URL and reject non-http(s) values.
     * Restricting schemes prevents unsafe protocols from becoming clickable popup links.
     *
     * @param {unknown} value Raw listing URL value.
     * @returns {URL|null} Parsed URL or `null` when unusable.
     */
    function parseListingUrl(value) {
        const safeUrl = normalizeNullableString(value);
        if (!safeUrl) return null;
        try {
            const parsedUrl = new URL(safeUrl);
            if (!["http:", "https:"].includes(parsedUrl.protocol)) {
                return null;
            }
            return parsedUrl;
        } catch (error) {
            return null;
        }
    }

    /**
     * Normalize a listing identifier while preserving leading zeroes.
     * Only the trailing decimal artifact from numeric CSV values is removed.
     *
     * @param {unknown} value Listing id / MLS value.
     * @returns {string} Normalized identifier string.
     */
    function normalizeListingId(value) {
        if (value === null || value === undefined) return "";
        return String(value).trim().replace(/\.0$/, "");
    }

    /**
     * Strip a terminal `.0` without disturbing meaningful decimals.
     * Numeric inputs are converted back to numbers so downstream formatting stays numeric.
     *
     * @param {string|number|null|undefined} value String or numeric display value.
     * @returns {string|number|null|undefined} Cleaned display value.
     */
    function stripTrailingPointZero(value) {
        if (value === null || value === undefined) return value;
        const cleaned = String(value).replace(/\.0$/, "");
        if (typeof value === "number") {
            const asNum = Number(cleaned);
            return Number.isNaN(asNum) ? value : asNum;
        }
        return cleaned;
    }

    /**
     * Format lot size with separators while preserving up to two decimals.
     * Blank and null-like source strings return no value instead of a misleading zero.
     *
     * @param {unknown} value Raw lot size value.
     * @returns {string|null} Human-readable lot size or `null`.
     */
    function formatLotSize(value) {
        if (value === null || value === undefined) return null;
        if (typeof value === "string") {
            const normalized = value.replace(/,/g, "").trim();
            if (!normalized || ["none", "null", "nan"].includes(normalized.toLowerCase())) {
                return null;
            }
            const num = Number(normalized);
            if (Number.isNaN(num)) return null;
            const formatted = num % 1 === 0
                ? num.toLocaleString("en-US")
                : num.toLocaleString("en-US", { maximumFractionDigits: 2 });
            return stripTrailingPointZero(formatted);
        }

        const num = Number(value);
        if (Number.isNaN(num)) return null;
        const formatted = num % 1 === 0
            ? num.toLocaleString("en-US")
            : num.toLocaleString("en-US", { maximumFractionDigits: 2 });
        return stripTrailingPointZero(formatted);
    }

    /**
     * Format a numeric value as US currency without decimals.
     * Missing or non-finite source values display as `Unknown`.
     *
     * @param {unknown} value Raw currency-like value.
     * @returns {string} Currency string or `"Unknown"`.
     */
    function formatCurrency(value) {
        if (value === null || value === undefined || value === "") return "Unknown";

        const n = Number(value);
        if (!Number.isFinite(n)) return "Unknown";

        return `$${n.toLocaleString()}`;
    }

    /**
     * Format a 0/1-like flag as Yes / No / Unknown.
     * Unrecognized values remain `Unknown` so malformed source data is not presented as a choice.
     *
     * @param {unknown} value Raw boolean-like value.
     * @returns {string} Human-readable flag label.
     */
    function formatYesNoUnknown(value) {
        if (value === null || value === undefined || value === "") return "Unknown";

        const normalized = String(value).trim().toLowerCase();
        if (["1", "true", "yes", "y"].includes(normalized)) return "Yes";
        if (["0", "false", "no", "n"].includes(normalized)) return "No";
        return "Unknown";
    }

    /**
     * Format a miles distance for popup display.
     * Distances use two decimal places, while absent or invalid values show `Unknown`.
     *
     * @param {unknown} value Raw miles value.
     * @returns {string} Formatted miles or `Unknown`.
     */
    function formatMiles(value) {
        if (value === null || value === undefined || value === "") return "Unknown";

        const n = Number(value);
        if (!Number.isFinite(n)) return "Unknown";
        return `${n.toFixed(2)} mi`;
    }

    /**
     * Format a numeric value as a localized integer.
     * Invalid values fall back to zero because popup count fields need a stable display.
     *
     * @param {unknown} value Raw numeric value.
     * @returns {string} Localized integer string.
     */
    function formatWholeNumber(value) {
        const n = Number(value);
        if (!Number.isFinite(n)) return "0";
        return Math.round(n).toLocaleString("en-US");
    }

    /**
     * Render the Dash drawer trigger for a matched Housing Department property.
     * A usable APN is required because the drawer request is keyed by parcel number.
     *
     * @param {Record<string, unknown>} summary Housing Department property summary.
     * @returns {string} HTML drawer trigger or empty string.
     */
    function renderLahdRecordsTrigger(summary) {
        const apn = normalizeNullableString(summary?.apn);
        if (!apn) return "";

        const address = normalizeNullableString(summary?.address) || "";

        return `
            <button
                type="button"
                class="lahd-records-trigger"
                data-lahd-records-trigger="true"
                data-lahd-apn="${escapeHtml(apn)}"
                data-lahd-address="${escapeHtml(address)}"
                data-lahd-source="listing-popup"
            >
                Details
            </button>
        `;
    }

    /**
     * Build the compact Housing Department summary shown in listing popups.
     * Separate the record count, estimated status, and latest case date so a
     * historical record does not read as a confirmed current violation. Counts
     * come from the same local snapshot as the drawer; closure fields only
     * suggest whether issues remain unresolved.
     *
     * @param {unknown} summary Raw `lahd_property_summary` payload.
     * @returns {string} Human-readable housing issue summary.
     */
    function formatLahdIssueSummary(summary) {
        if (!summary || typeof summary !== "object") {
            return "Not available";
        }

        if (summary.data_available === false) {
            return "Not available";
        }

        if (!summary.matched || Number(summary.documented_issue_count) === 0) {
            return "No cases or violations";
        }

        const documented = formatWholeNumber(summary.documented_issue_count);
        const unresolved = formatWholeNumber(summary.unresolved_issue_count);
        const cases = Number(summary.investigation_case_count);
        const violations = Number(summary.violations_cited);
        const counts = [];
        if (cases > 0) counts.push(`${formatWholeNumber(cases)} ${cases === 1 ? "case" : "cases"}`);
        if (violations > 0) counts.push(`${formatWholeNumber(violations)} ${violations === 1 ? "violation" : "violations"}`);
        const countLabel = counts.length
            ? counts.join(", ")
            : `${documented} ${Number(summary.documented_issue_count) === 1 ? "case or violation" : "cases or violations"}`;
        const status = Number(summary.unresolved_issue_count) > 0
            ? `${unresolved} possibly unresolved`
            : "Appears resolved";
        const latestCaseDate = normalizeNullableString(summary.latest_case_date);
        const datePart = latestCaseDate?.split("T")[0];
        const date = datePart ? new Date(`${datePart}T00:00:00Z`) : null;
        const dateLabel = date && !Number.isNaN(date.getTime())
            ? date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" })
            : datePart;
        const latestCaseLabel = latestCaseDate
            ? `<span class="listing-popup__housing-date">Last case: ${escapeHtml(dateLabel)}</span>`
            : "";

        return `<span class="listing-popup__housing-summary">
            <span>${countLabel}<span title="Estimated from case closure and violation clearance fields in city data; this does not confirm current conditions."> · ${status}</span></span>
            ${latestCaseLabel}
        </span>`;
    }

    /**
     * Render the Housing Department issue row for listing popups.
     * Out-of-jurisdiction and unavailable summaries are omitted rather than implying zero records.
     * Give the history its own full-width block so status text does not become
     * a tall, narrow value column beside the heading. A successful no-match
     * stays on one line with a right-aligned value like the surrounding rows.
     * A matched property with zero records uses that same empty state; there
     * are no issues to describe as resolved or records to open in the drawer.
     *
     * @param {Record<string, unknown>} popupData Listing detail payload.
     * @returns {string} HTML row.
     */
    function renderLahdIssueRow(popupData) {
        const summary = popupData.lahd_property_summary;
        if (!summary || typeof summary !== "object") {
            return "";
        }

        if (summary.jurisdiction_in_scope === false || summary.data_available === false) {
            return "";
        }

        if (!summary.matched || Number(summary.documented_issue_count) === 0) {
            return `<div class="property-row listing-popup__housing listing-popup__housing--empty">
                <strong>Complaints &amp; violations</strong>
                <span class="value">No cases or violations</span>
            </div>`;
        }

        return `
            <div class="property-row listing-popup__housing">
                <div class="listing-popup__housing-header">
                    <strong>Complaints &amp; violations</strong>
                    ${renderLahdRecordsTrigger(summary)}
                </div>
                ${formatLahdIssueSummary(summary)}
            </div>
        `;
    }

    /**
     * Link to the public report for a parcel matched by the county index.
     * Keep leading zeros in the AIN and send the site's origin only when
     * the visitor opens the external report. Put the bounded property type on
     * the link so both analytics events use the same category.
     *
     * @param {Record<string, unknown>} popupData Listing detail payload.
     * @returns {string} HTML link row or an empty string for unmatched parcels.
     */
    function renderPropertyRecordsLink(popupData) {
        const ain = popupData.assessor_ain;
        if (typeof ain !== "string" || !/^[0-9]{10}$/.test(ain)) {
            return "";
        }
        const subtype = String(popupData.subtype ?? "").trim().toLowerCase();
        const propertyType = propertyRecordsTypes.get(subtype) ?? (subtype && subtype !== "unknown" ? "other" : "unknown");

        return `<div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd; gap: 12px;">
            <span class="label" style="font-weight: bold;">Property records</span>
            <span class="value" style="text-align: right;">
                <a class="listing-popup__property-records" data-property-type="${propertyType}" href="https://propopen.net/property/${ain}" target="_blank" rel="noopener" referrerpolicy="origin">
                    View on PropOpen
                </a>
            </span>
        </div>`;
    }

    /**
     * Format LAHD's property-level RSO inventory result without claiming a
     * listing unit is covered when counts are missing or coverage is mixed.
     *
     * @param {unknown} summary Raw `rso_property_summary` payload.
     * @returns {string} Human-readable RSO status.
     */
    function formatRsoSummary(summary) {
        if (!summary || typeof summary !== "object" || summary.data_available === false) {
            return "Not available";
        }
        if (!summary.matched || summary.coverage === "unknown") {
            return "Unknown";
        }

        const unitCount = formatWholeNumber(summary.rso_units);
        const unitRange = normalizeNullableString(summary.unit_range);
        const totalUnitsLabel = unitRange ? ` of ${escapeHtml(unitRange)}` : "";
        if (summary.coverage === "all") {
            return `All units covered (${unitCount}${totalUnitsLabel})`;
        }
        return `${unitCount} RSO units${totalUnitsLabel}; verify this unit`;
    }

    /**
     * Render the LA City Rent Stabilization Ordinance row for rental popups.
     * Properties outside the covered jurisdiction have no row in this listing popup.
     *
     * @param {Record<string, unknown>} popupData Listing detail payload.
     * @returns {string} HTML row.
     */
    function renderRsoRow(popupData) {
        const summary = popupData.rso_property_summary;
        if (!summary || typeof summary !== "object" || summary.jurisdiction_in_scope === false) {
            return "";
        }
        return `
            <div class="property-row" style="display: flex; justify-content: space-between; align-items: flex-start; padding: 8px; border-bottom: 1px solid #ddd; gap: 12px;">
                <span class="label" style="font-weight: bold;">Rent Control Status</span>
                <span class="value" style="text-align: right; white-space: normal; overflow-wrap: anywhere;">
                    ${formatRsoSummary(summary)}
                </span>
            </div>
        `;
    }

    /**
     * Convert a street address string into title case for popup display.
     * The transformation is presentation-only; normalized address keys are handled separately.
     *
     * @param {string} value Address string to normalize.
     * @returns {string} Title-cased address string.
     */
    function toTitleCase(value) {
        return String(value).replace(/\w\S*/g, function (txt) {
            return txt.charAt(0).toUpperCase() + txt.substr(1).toLowerCase();
        });
    }

    /**
     * Return Dash's requests pathname prefix without a trailing slash.
     * Root deployments use an empty prefix so same-origin requests do not gain a duplicate slash.
     *
     * @returns {string} Prefix or an empty string for root apps.
     */
    function getDashPrefix() {
        const cfg = window.__dash_config || {};
        const prefix = cfg.requests_pathname_prefix || cfg.url_base_pathname || "/";
        if (!prefix || prefix === "/") return "";
        return prefix.endsWith("/") ? prefix.slice(0, -1) : prefix;
    }

    /**
     * Build a same-origin URL that respects Dash's pathname prefix.
     * Requests include the app prefix when Dash is mounted below the site root.
     *
     * @param {string} path App-relative path.
     * @returns {string} Absolute same-origin URL for `fetch`.
     */
    function buildSameOriginDashUrl(path) {
        const cleanPath = path.startsWith("/") ? path : `/${path}`;
        return `${window.location.origin}${getDashPrefix()}${cleanPath}`;
    }

    /**
     * Resolve the page-specific listing-detail API base path.
     * Buy pages use their own endpoint; every other listing page uses the lease endpoint.
     *
     * @returns {string} Lease or buy listing-detail API prefix.
     */
    function getListingDetailApiBasePath() {
        const path = String(window.location?.pathname || "").toLowerCase();
        return path === "/buy" || path.startsWith("/buy")
            ? "/api/buy/listing-details/"
            : "/api/lease/listing-details/";
    }

    /**
     * Fetch listing details for a single popup and cache the in-flight request.
     * Concurrent popup opens share the promise, while a failure clears it so a later open can retry.
     *
     * @param {string} listingId Listing identifier used by the API.
     * @returns {Promise<Record<string, unknown>>} Promise resolving to popup detail data.
     */
    function fetchListingDetails(listingId) {
        const base = getListingDetailApiBasePath();
        const id = normalizeListingId(listingId);
        const cacheKey = `${base}::${id}`;

        const cached = listingDetailFetchCache.get(cacheKey);
        if (cached) return cached;

        const url = buildSameOriginDashUrl(`${base}${encodeURIComponent(id)}`);

        const p = fetch(url, {
            method: "GET",
            headers: { Accept: "application/json" },
            credentials: "same-origin",
        })
            .then((res) => {
                if (!res.ok) throw new Error(`Listing detail fetch failed (${res.status})`);
                return res.json();
            })
            .catch((err) => {
                listingDetailFetchCache.delete(cacheKey);
                throw err;
            });

        listingDetailFetchCache.set(cacheKey, p);
        return p;
    }

    /**
     * Render the popup title block, linking the address when a listing URL exists.
     * The source label is derived from the URL hostname, with `www` removed for display.
     *
     * @param {string|number} address Display-ready street address.
     * @param {URL|null} listingUrl Parsed listing detail URL, if available.
     * @returns {string} HTML string for the popup heading.
     */
    function getListingUrlBlock(address, listingUrl) {
        if (!listingUrl) {
            return `
                <div style="text-align: center;">
                    <h5>${address}</h5>
                </div>
            `;
        }

        const host = listingUrl.hostname.toLowerCase().replace(/^www\./, "");
        const sourceName = {
            "theagencyre.com": "The Agency",
            "bhhscalifornia.com": "BHHS California",
        }[host] || host;
        return `
            <div class="listing-popup__heading">
                <a href="${escapeHtml(listingUrl.href)}" class="plausible-listing-link" referrerPolicy="noreferrer" target="_blank" rel="noreferrer">
                    <h5>${address}</h5>
                    <span class="listing-popup__source-label">View listing on ${escapeHtml(sourceName)}</span>
                </a>
            </div>
        `;
    }

    function formatPhoneNumber(value) {
        const raw = normalizeNullableString(value);
        if (!raw) return null;
        const digits = raw.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "");
        if (digits.length === 10) {
            return `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}`;
        }
        return raw;
    }

    function renderListingSource(popupData) {
        const phone = normalizeNullableString(popupData?.phone_number);
        if (!phone) return "";
        const digits = phone.replace(/\D/g, "");
        if (digits.length < 7) return "";
        const telNumber = phone.replace(/[^\d+]/g, "").replace(/(?!^)\+/g, "");
        const displayPhone = formatPhoneNumber(phone);
        return `<div class="listing-popup__source--phone"><a href="tel:${escapeHtml(telNumber)}">Call listing office · ${escapeHtml(displayPhone)}</a></div>`;
    }

    /**
     * Render the property photo row, optionally wrapping the image in the listing URL.
     * When a photo is missing, valid coordinates provide a Street View fallback.
     * Reserve the pipeline's 400-by-300 photo frame before the request finishes
     * so loading an image does not push the listing details down.
     *
     * @param {string|null} photoUrl Image URL for the listing.
     * @param {URL|null} listingUrl Parsed listing detail URL, if available.
     * @param {Record<string, unknown>} popupData Listing address and fallback coordinates.
     * @returns {string} HTML string for the image row.
     */
    function buildImageRow(photoUrl, listingUrl, popupData) {
        if (photoUrl) {
            const imageTag = `<img src="${escapeHtml(photoUrl)}" alt="Property photo" width="400" height="300" loading="lazy" decoding="async" style="display:block;width:100%;height:auto;aspect-ratio:4/3;object-fit:contain;">`;
            return listingUrl
                ? `<div class="listing-popup__media"><a href="${escapeHtml(listingUrl.href)}" class="plausible-listing-link" target="_blank" rel="noreferrer">${imageTag}</a></div>`
                : `<div class="listing-popup__media">${imageTag}</div>`;
        }

        const latitude = Number(popupData?.latitude);
        const longitude = Number(popupData?.longitude);
        if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) return "";
        const address = normalizeNullableString(popupData.full_street_address) || "this listing";
        const streetViewUrl = `https://maps.google.com/maps?q=&layer=c&cbll=${latitude},${longitude}&cbp=11,0,0,0,0&output=svembed`;
        return `<div class="listing-popup__media listing-popup__media--streetview">
            <iframe src="${streetViewUrl}" title="Street View near ${escapeHtml(address)}" loading="lazy" referrerpolicy="no-referrer-when-downgrade" allowfullscreen style="display:block;width:100%;height:180px;border:0;border-radius:8px;"></iframe>
        </div>`;
    }

    /**
     * Format a date-like value as `YYYY-MM-DD`.
     * Unparseable values retain their original date portion instead of disappearing.
     *
     * @param {unknown} dateString Date value pulled from the listing payload.
     * @returns {string} ISO-style date string or `"Unknown"`.
     */
    function formatDate(dateString) {
        if (!dateString) return "Unknown";
        const date = new Date(dateString);
        if (Number.isNaN(date.getTime())) {
            return String(dateString).split("T")[0] || "Unknown";
        }
        return date.toISOString().split("T")[0];
    }

    /**
     * Render the report-listing footer link for a popup.
     * The listing identifier is encoded as data for the delegated click listener,
     * so popups created after page load need no inline JavaScript handlers.
     *
     * @param {string} listingId Listing identifier / MLS number.
     * @returns {string} HTML string for the report link.
     */
    function renderReportLink(listingId) {
        const payload = encodeURIComponent(JSON.stringify({ mls_number: listingId }));
        return `
            <div style="text-align: center; margin-top: 10px;">
                <a href="#" title="Report Listing" data-report-listing="${escapeHtml(payload)}" style="text-decoration: none; color: #d55e00;">
                    <i class="fa-solid fa-flag" style="font-size:1.25em; vertical-align: middle;"></i>
                    <span style="vertical-align: middle; margin-left: 5px;">Report Listing</span>
                </a>
            </div>
        `;
    }

    /**
     * Build the lease-page popup body for a single listing.
     * Amenities distinguish reported availability from missing data. ISP options
     * load separately so the listing body does not wait for provider availability.
     * The ISP disclosure restores the same expansion preference across listings.
     *
     * @param {Record<string, unknown>} popupData Listing properties shown in the popup.
     * @returns {string} HTML string bound to the Leaflet popup.
     */
    function generateLeasePopupContent(popupData) {
        const listingUrl = parseListingUrl(popupData.listing_url);
        const mlsPhoto = normalizeNullableString(popupData.mls_photo);
        const fullStreetAddressRaw = stripTrailingPointZero(
            normalizeNullableString(popupData.full_street_address),
        ) || "Unknown Address";
        const fullStreetAddress = toTitleCase(fullStreetAddressRaw);
        const listingUrlBlock = getListingUrlBlock(fullStreetAddress, listingUrl);
        const imageRow = buildImageRow(mlsPhoto, listingUrl, popupData);
        const phoneNumber = normalizeNullableString(popupData.phone_number);
        const phoneNumberBlock = phoneNumber
            ? `<a href="tel:${phoneNumber}">${phoneNumber}</a>`
            : "Unknown";
        const subtype = (popupData?.subtype ?? "Unknown").toString();
        const mlsNumberDisplay = stripTrailingPointZero(popupData.mls_number);
        const reportLink = renderReportLink(normalizeListingId(popupData.mls_number));

        return `
            <div>
                ${imageRow}
                ${listingUrlBlock}
                ${renderListingSource(popupData)}
                <div class="property-card" style="display: flex; flex-direction: column; gap: 8px; margin-top: 10px;">
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Listed Date</span>
                        <span class="value">${formatDate(popupData.listed_date)}</span>
                    </div>
                    ${renderLahdIssueRow(popupData)}
                    ${renderPropertyRecordsLink(popupData)}
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Listing ID (MLS#)</span>
                        <span class="value">${mlsNumberDisplay}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">List Office Phone</span>
                        <span class="value">${phoneNumberBlock}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Rental Price</span>
                        <span class="value">${formatCurrency(popupData.list_price)}</span>
                    </div>
                    ${renderRsoRow(popupData)}
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Security Deposit</span>
                        <span class="value">${formatCurrency(popupData.security_deposit)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Pet Deposit</span>
                        <span class="value">${formatCurrency(popupData.pet_deposit)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Key Deposit</span>
                        <span class="value">${formatCurrency(popupData.key_deposit)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Other Deposit</span>
                        <span class="value">${formatCurrency(popupData.other_deposit)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Square Feet</span>
                        <span class="value">${popupData.sqft ? `${Number(popupData.sqft).toLocaleString()} sq. ft` : "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Price Per Square Foot</span>
                        <span class="value">${popupData.ppsqft ? `$${Number(popupData.ppsqft).toLocaleString()}` : "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Bedrooms/Bathrooms</span>
                        <span class="value">${popupData.bedrooms}/${popupData.total_bathrooms}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Parking Spaces</span>
                        <span class="value">${popupData.parking_spaces || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Air Conditioning</span>
                        <span class="value">${["Yes", "No"].includes(popupData.has_ac) ? popupData.has_ac + " (reported)" : "Not reported"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Dishwasher</span>
                        <span class="value">${["Yes", "No"].includes(popupData.has_dishwasher) ? popupData.has_dishwasher + " (reported)" : "Not reported"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Pets Allowed?</span>
                        <span class="value">${popupData.pet_policy || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Furnished?</span>
                        <span class="value">${popupData.furnished || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Laundry Features</span>
                        <span class="value" style="white-space: normal; word-wrap: break-word; overflow-wrap: break-word; word-break: break-word;">
                            ${popupData.laundry || "Unknown"}
                        </span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Year Built</span>
                        <span class="value">${popupData.year_built || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Rental Terms</span>
                        <span class="value">${popupData.terms || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Physical Sub Type</span>
                        <span class="value">${subtype || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="padding:8px; border-bottom:1px solid #ddd;">
                        ${window.larentals?.isp?.renderIspOptionsPlaceholderHtml(popupData.mls_number) ?? ""}
                    </div>
                </div>
                ${reportLink}
            </div>
        `;
    }

    /**
     * Build the buy-page popup body for a single listing.
     * Amenities distinguish reported availability from missing data, including
     * older buy tables. ISP options load separately from the listing body.
     * The ISP disclosure shares its saved expansion preference with lease popups.
     *
     * @param {Record<string, unknown>} popupData Listing properties shown in the popup.
     * @returns {string} HTML string bound to the Leaflet popup.
     */
    function generateBuyPopupContent(popupData) {
        const listingUrl = parseListingUrl(popupData.listing_url);
        const mlsPhoto = normalizeNullableString(popupData.mls_photo);
        const fullStreetAddressRaw = stripTrailingPointZero(
            normalizeNullableString(popupData.full_street_address),
        ) || "Unknown Address";
        const fullStreetAddress = toTitleCase(fullStreetAddressRaw);
        const listingUrlBlock = getListingUrlBlock(fullStreetAddress, listingUrl);
        const imageRow = buildImageRow(mlsPhoto, listingUrl, popupData);
        const lotSizeDisplay = formatLotSize(popupData.lot_size);
        const mlsNumberDisplay = stripTrailingPointZero(popupData.mls_number);
        const subtype = (popupData?.subtype ?? "Unknown").toString();
        const isSfr = subtype.includes("SFR") || subtype.includes("Single Family Residence");
        const reportLink = renderReportLink(normalizeListingId(popupData.mls_number));

        let parkingContent = "";
        if (!isSfr) {
            parkingContent = `
                <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                    <span class="label" style="font-weight: bold;">Parking Spaces</span>
                    <span class="value">${popupData.garage_spaces || "Unknown"}</span>
                </div>
            `;
        }

        return `
            <div>
                ${imageRow}
                ${listingUrlBlock}
                ${renderListingSource(popupData)}
                <div class="property-card" style="display: flex; flex-direction: column; gap: 8px; margin-top: 10px;">
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Listed Date</span>
                        <span class="value">${formatDate(popupData.listed_date)}</span>
                    </div>
                    ${renderLahdIssueRow(popupData)}
                    ${renderPropertyRecordsLink(popupData)}
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Listing ID (MLS#)</span>
                        <span class="value">${mlsNumberDisplay}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">List Office Phone</span>
                        <span class="value">Unknown</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">List Price</span>
                        <span class="value">${formatCurrency(popupData.list_price)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">HOA Fee</span>
                        <span class="value">${formatCurrency(popupData.hoa_fee)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">HOA Fee Frequency</span>
                        <span class="value">${popupData.hoa_fee_frequency || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Square Feet</span>
                        <span class="value">${popupData.sqft ? `${Number(popupData.sqft).toLocaleString()} sq. ft` : "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Price Per Square Foot</span>
                        <span class="value">${formatCurrency(popupData.ppsqft)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Lot Size</span>
                        <span class="value">${lotSizeDisplay ? `${lotSizeDisplay} sq. ft` : "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Bedrooms/Bathrooms</span>
                        <span class="value">${popupData.bedrooms}/${popupData.total_bathrooms}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Air Conditioning</span>
                        <span class="value">${["Yes", "No"].includes(popupData.has_ac) ? popupData.has_ac + " (reported)" : "Not reported"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Dishwasher</span>
                        <span class="value">${["Yes", "No"].includes(popupData.has_dishwasher) ? popupData.has_dishwasher + " (reported)" : "Not reported"}</span>
                    </div>
                    ${parkingContent}
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Year Built</span>
                        <span class="value">${popupData.year_built || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">School District</span>
                        <span class="value">${popupData.school_district_name || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Nearest High School</span>
                        <span class="value">${formatMiles(popupData.nearest_high_school_mi)}</span>
                    </div>
                    <div class="property-row" style="display: flex; justify-content: space-between; align-items: center; padding: 8px; border-bottom: 1px solid #ddd;">
                        <span class="label" style="font-weight: bold;">Physical Sub Type</span>
                        <span class="value">${subtype || "Unknown"}</span>
                    </div>
                    <div class="property-row" style="padding:8px; border-bottom:1px solid #ddd;">
                        ${window.larentals?.isp?.renderIspOptionsPlaceholderHtml(popupData.mls_number) ?? ""}
                    </div>
                </div>
                ${reportLink}
            </div>
        `;
    }

    /**
     * Render a lightweight loading shell while popup details are fetched.
     * The initial marker summary keeps the popup useful before the detail request finishes.
     *
     * @param {Record<string, unknown>} summaryData Initial marker data.
     * @returns {string} HTML string for the loading state.
     */
    function renderPopupLoadingContent(summaryData) {
        const listingId = normalizeListingId(summaryData.mls_number) || "Unknown";
        const subtype = escapeHtml(summaryData.subtype || "Listing");
        const price = escapeHtml(formatCurrency(summaryData.list_price));

        return `
            <div style="min-width: 220px; padding: 6px 2px;">
                <div style="font-size: 15px; font-weight: 700; margin-bottom: 6px;">${subtype}</div>
                <div style="font-size: 13px; color: #555; margin-bottom: 4px;">MLS ${escapeHtml(listingId)}</div>
                <div style="font-size: 13px; color: #111; margin-bottom: 10px;">${price}</div>
                <div style="font-size: 13px; color: #666;">Loading listing details...</div>
            </div>
        `;
    }

    /**
     * Render a fallback error state when popup details fail to load.
     * Marker summary data remains visible so a transient API failure does not leave a blank popup.
     *
     * @param {Record<string, unknown>} summaryData Initial marker data.
     * @returns {string} HTML string for the error state.
     */
    function renderPopupErrorContent(summaryData) {
        const listingId = normalizeListingId(summaryData.mls_number) || "Unknown";
        return `
            <div style="min-width: 220px; padding: 6px 2px;">
                <div style="font-size: 15px; font-weight: 700; margin-bottom: 6px;">Listing ${escapeHtml(listingId)}</div>
                <div style="font-size: 13px; color: #666;">Could not load listing details right now.</div>
                ${renderReportLink(listingId)}
            </div>
        `;
    }

    /**
     * Compute the responsive popup sizing constraints for a map layer.
     * Use the map's intersection with the viewport, since a map partly below the
     * fold cannot offer its full height. Reserve a quarter of that visible area
     * for map context and subtract space for Leaflet's margins and popup tip;
     * the remaining listing details scroll inside the popup.
     *
     * @param {PopupLayer} layer Leaflet layer bound to the popup.
     * @returns {Record<string, unknown>} Leaflet popup options.
     */
    function buildPopupOptions(layer) {
        const isMobile = L.Browser.mobile || window.innerWidth < 768;
        const mapEl = layer?._map?.getContainer?.() ?? null;
        const rect = mapEl?.getBoundingClientRect?.() ?? null;

        const availW = Math.max(0, Math.floor(Math.min(window.innerWidth, rect?.right ?? window.innerWidth) - Math.max(0, rect?.left ?? 0)));
        const availH = Math.max(0, Math.floor(Math.min(window.innerHeight, rect?.bottom ?? window.innerHeight) - Math.max(0, rect?.top ?? 0)));

        const padding = isMobile ? 24 : 48;
        const leaseLikeMaxWidthCap = isMobile ? 225 : 350;
        const leaseLikeMaxHeightCap = isMobile ? 405 : 650;

        return {
            maxWidth: Math.max(200, Math.min(leaseLikeMaxWidthCap, availW - padding)),
            maxHeight: Math.max(80, Math.min(leaseLikeMaxHeightCap, Math.floor(availH * 0.75) - padding)),
            keepInView: false,
            autoPanPadding: [10, 10],
            closeButton: true,
            className: "responsive-popup",
        };
    }

    /**
     * Center a focused listing popup in the map's visible area.
     * This keeps list-selected popups from being clipped behind the results panel or map edge.
     *
     * @param {object} popup Leaflet popup to center.
     * @returns {void}
     */
    function centerFocusedPopup(popup) {
        const map = popup?._map;
        if (!popup?.larentalsCenterInMap || !map || !map.hasLayer(popup)) return;
        const mapEl = map.getContainer?.();
        const popupEl = popup.getElement?.();
        if (!mapEl || !popupEl) return;
        const mapRect = mapEl.getBoundingClientRect();
        const popupRect = popupEl.getBoundingClientRect();
        const x = popupRect.left + popupRect.width / 2 - (mapRect.left + mapRect.width / 2);
        const y = popupRect.top + popupRect.height / 2 - (mapRect.top + mapRect.height / 2);
        if (Math.abs(x) > 2 || Math.abs(y) > 2) {
            map.panBy([x, y], { animate: true, duration: 0.2 });
        }
    }

    /**
     * Update the popup content and hydrate ISP placeholder content if present.
     * Hydration runs after markup replacement so the new placeholder can be found in the popup DOM.
     * Recompute Leaflet's content limits when the map resizes; otherwise an open
     * popup retains its original height after a browser or split-panel resize.
     * Retain a DOM body rather than an HTML string so Leaflet's later layout
     * updates preserve hydrated ISP disclosure contents. Count a property
     * records exposure once per popup instance when its details are mounted.
     *
     * @param {PopupLayer} layer Leaflet layer whose popup should be updated.
     * @param {string} content HTML content for the popup.
     * @returns {void}
     */
    function setPopupContent(layer, content) {
        const popup = layer.getPopup?.();
        if (!popup || typeof popup.setContent !== "function") return;

        if (popup._map && !popup.larentalsResizeHandler) {
            const map = popup._map;
            popup.larentalsResizeHandler = () => {
                Object.assign(popup.options, buildPopupOptions({ _map: map }));
                popup.update();
            };
            map.on("resize", popup.larentalsResizeHandler);
            popup.once("remove", () => {
                map.off("resize", popup.larentalsResizeHandler);
                popup.larentalsResizeHandler = null;
            });
        }

        const body = document.createElement("div");
        body.innerHTML = content;
        popup.setContent(body);

        const popupEl = popup.getElement?.();
        if (!popupEl) return;
        const propertyRecordsLink = body.querySelector(".listing-popup__property-records");
        if (!popup.larentalsPropertyRecordsShown && propertyRecordsLink) {
            popup.larentalsPropertyRecordsShown = true;
            window.larentals?.analytics?.trackPropertyRecordsLinkShown(propertyRecordsLink.dataset.propertyType);
        }
        if (popup.larentalsCenterInMap) {
            if (typeof ResizeObserver === "function" && !popup.larentalsCenterObserver) {
                popup.larentalsCenterObserver = new ResizeObserver(() => {
                    window.requestAnimationFrame(() => centerFocusedPopup(popup));
                });
                popup.larentalsCenterObserver.observe(popupEl);
                popup.once("remove", () => popup.larentalsCenterObserver?.disconnect());
            }
            window.requestAnimationFrame(() => centerFocusedPopup(popup));
        }

        const ispApi = window.larentals?.isp;
        if (!ispApi) return;

        ispApi.hydrateIspOptionsInPopup(popupEl);
    }

    const larentals = window.larentals = window.larentals || {};
    larentals.popups = Object.assign({}, larentals.popups, {
        /**
         * Open a listing popup with its summary while full details load.
         * Mark results-panel opens for the entrance animation before Leaflet
         * mounts the popup, so fetching details never restarts the animation.
         * The same flag attributes the open to the results list in analytics.
         */
        openAt: function (latlng, summaryData, options) {
            const map = larentals.map;
            if (!map || !latlng) return null;
            const data = summaryData || {};
            const popupOptions = buildPopupOptions({ _map: map });
            if (options?.fromResults) popupOptions.className += " listing-popup-from-results";
            const popup = L.popup(popupOptions).setLatLng(latlng);
            popup.larentalsMls = data.mls_number;
            popup.larentalsCenterInMap = options?.centerInMap === true;
            popup.setContent(renderPopupLoadingContent(data)).openOn(map);
            const target = { getPopup: () => popup };
            const listingId = normalizeListingId(data.mls_number);
            if (!listingId) {
                setPopupContent(target, renderPopupErrorContent(data));
                return popup;
            }
            fetchListingDetails(listingId)
                .then((details) => {
                    if (!map.hasLayer(popup)) return;
                    const popupData = Object.assign({}, data, details || {});
                    const isBuyPage = String(window.location?.pathname || "").toLowerCase().startsWith("/buy");
                    setPopupContent(target, isBuyPage ? generateBuyPopupContent(popupData) : generateLeasePopupContent(popupData));
                })
                .catch((error) => {
                    console.error("Failed to load listing details", listingId, error);
                    if (map.hasLayer(popup)) setPopupContent(target, renderPopupErrorContent(data));
                });
            window.larentals?.analytics?.trackListingOpened(options?.fromResults ? "results_list" : "map_pin");
            return popup;
        },
    });

    window.dash_props = Object.assign({}, window.dash_props, {
        module: Object.assign({}, window.dash_props && window.dash_props.module, {
            /**
             * Open listing details independently of the clicked GeoJSON marker.
             * Clustering can replace that marker when the larger detail popup
             * pans the map. A marker-bound popup would close on source removal,
             * making cold opens flash and disappear while cached reopens work.
             * Cluster features share this hook but have no listing identity;
             * leave their clicks to the cluster's zoom handler.
             *
             * @param {PopupFeature} feature GeoJSON feature emitted by Dash Leaflet.
             * @param {PopupLayer} layer Leaflet layer receiving the popup binding.
             * @returns {void} Does not return a value; mutates the supplied layer.
             */
            on_each_feature: function (feature, layer) {
                if (!feature.properties) {
                    console.warn("Feature properties are missing.");
                    return;
                }

                const summaryData = feature.properties;
                if (summaryData.cluster || summaryData.cluster_id != null || !normalizeListingId(summaryData.mls_number)) return;
                layer.on("click", function handleListingClick() {
                    const latlng = layer.getLatLng?.();
                    if (!latlng) return;
                    larentals.popups.openAt(latlng, summaryData);
                });
            },
        }),
    });
})();
