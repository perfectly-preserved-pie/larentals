/**
 * Format oil-and-gas feature properties into popup markup.
 */
(function() {
    "use strict";

    const popupApi = window.additionalLayerPopups;
    const popupUtils = popupApi && popupApi.utils;
    const popupRuntime = popupApi && popupApi.runtime;
    const registerPopupBuilder = popupRuntime && popupRuntime.registerPopupBuilder;

    if (!popupUtils || typeof registerPopupBuilder !== "function") {
        console.error("Additional layer popup utils did not load before the oil popup builder.");
        return;
    }

    const escapeHtml = popupUtils.escapeHtml;
    const formatPopupDate = popupUtils.formatPopupDate;
    const formatTextValue = popupUtils.formatTextValue;
    const getTrimmedString = popupUtils.getTrimmedString;
    const isBlankValue = popupUtils.isBlankValue;
    const renderPopupCard = popupUtils.renderPopupCard;

    const oilWellStatusLabels = {
        A: "Active",
        B: "Buried",
        I: "Idle",
        N: "New",
        P: "Plugged",
        U: "Unknown",
    };

    /**
     * Build the status row value for an oil/gas well popup.
     * The county now spells out statuses. Keep the same colors for the known
     * labels and continue to interpret letter codes from older exports.
     *
     * @param {Record<string, unknown>} properties Feature properties for the well.
     * @returns {string} Styled status value.
     */
    function buildOilWellStatus(properties) {
        const rawStatus = getTrimmedString(properties.WellStatus);
        const legacyLabel = Object.hasOwn(oilWellStatusLabels, rawStatus)
            ? oilWellStatusLabels[rawStatus]
            : null;
        const status = legacyLabel || rawStatus;
        const statusLabel = legacyLabel ? `${legacyLabel} (${rawStatus})` : (status || "N/A");
        const statusColorClass = Object.values(oilWellStatusLabels).includes(status)
            ? status.toLowerCase()
            : "unknown";

        return `<span class="additional-layer-popup__status additional-layer-popup__status--${statusColorClass}">${escapeHtml(statusLabel)}</span>`;
    }

    /**
     * Build the popup title for an oil/gas well feature.
     * Field and well identifiers are preferred; the API number is the fallback identifier.
     *
     * @param {Record<string, unknown>} properties Feature properties for the well.
     * @returns {string} Popup title.
     */
    function buildOilWellTitle(properties) {
        const wellNumber = getTrimmedString(properties.WellNumber);
        const fieldName = getTrimmedString(properties.FieldName);
        const apiNumber = getTrimmedString(properties.APINumber) || getTrimmedString(properties.API);

        if (fieldName && wellNumber) {
            return `${fieldName} - Well ${wellNumber}`;
        }

        if (wellNumber) {
            return `Oil/Gas Well Number ${wellNumber}`;
        }

        return `Oil/Gas Well API ${apiNumber || "Unknown"}`;
    }

    /**
     * Build the detail rows rendered in an oil/gas well popup.
     * The county feed supplies SpudDate and omits several dates from the older
     * export. Include those dates when available.
     *
     * @param {Record<string, unknown>} properties Feature properties for the well.
     * @returns {{ label: string, value: string }[]} Popup rows for the feature.
     */
    function buildOilWellRows(properties) {
        const apiNumber = getTrimmedString(properties.APINumber) || getTrimmedString(properties.API);
        return [
            {
                label: "API Number",
                value: formatTextValue(apiNumber),
            },
            {
                label: "Operator",
                value: formatTextValue(properties.OperatorNa),
            },
            {
                label: "Field Name",
                value: formatTextValue(properties.FieldName),
            },
            {
                label: "County",
                value: formatTextValue(properties.CountyName),
            },
            {
                label: "Start Date",
                value: formatPopupDate(properties.SpudDate || properties.SPUDDate),
            },
            !isBlankValue(properties.Completion) ? {
                label: "Completion Date",
                value: formatPopupDate(properties.Completion),
            } : null,
            !isBlankValue(properties.AbandonedD) ? {
                label: "Abandoned Date",
                value: formatPopupDate(properties.AbandonedD),
            } : null,
            !isBlankValue(properties.LatestUpdate) ? {
                label: "Latest Update",
                value: formatPopupDate(properties.LatestUpdate),
            } : null,
            {
                label: "Well Status",
                value: buildOilWellStatus(properties),
            },
        ];
    }

    /**
     * Build the complete oil/gas well popup markup.
     * Title and ordered detail rows share the standard additional-layer popup shell.
     *
     * @param {Record<string, unknown>} properties Feature properties for the well.
     * @returns {string} HTML string bound to the Leaflet popup.
     */
    function buildOilWellPopupContent(properties) {
        return renderPopupCard({
            title: buildOilWellTitle(properties),
            rows: buildOilWellRows(properties),
        });
    }

    registerPopupBuilder("buildOilWellPopupContent", buildOilWellPopupContent);
})();
