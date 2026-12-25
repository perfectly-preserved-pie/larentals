window.dash_clientside = Object.assign({}, window.dash_clientside, {
    clientside: Object.assign({}, window.dash_clientside && window.dash_clientside.clientside, {
        /**
         * Filter rental GeoJSON for both desktop and responsive map views.
         *
         * The same selection path is used for the drawer preview and applied
         * map. Missing policy and amenity data stay separate from explicit
         * permission or availability; both amenity requirements must match.
         * @param {[number, number]} priceRange - [minPrice, maxPrice]
         * @param {[number, number]} bedroomsRange - [minBedrooms, maxBedrooms]
         *
         * @param {[number, number]} bathroomsRange - [minBathrooms, maxBathrooms]
         * @param {string[]|string|boolean} petPolicy - Selected statuses or a legacy radio choice
         *
         * @param {[number, number]} sqftRange - [minSqft, maxSqft]
         * @param {boolean} sqftIncludeMissing - Whether to include listings with null/undefined sqft
         *
         * @param {[number, number]} ppsqftRange - [minPpsqft, maxPpsqft]
         * @param {boolean} ppsqftIncludeMissing - Whether to include listings with null/undefined ppsqft
         *
         * @param {[number, number]} parkingSpacesRange - [minParking, maxParking]
         * @param {boolean} parkingSpacesIncludeMissing - Whether to include listings with null/undefined parking
         *
         * @param {[number, number]} yearBuiltRange - [minYear, maxYear]
         * @param {boolean} yearBuiltIncludeMissing - Whether to include listings with null/undefined year_built
         *
         * @param {string[]} rentalTerms - Array of user-selected rental terms
         * @param {boolean} termsIncludeMissing - Include listings with null/undefined terms?
         *
         * @param {string[]} furnishedChoices - Array of furnished options
         * @param {boolean} furnishedIncludeMissing - Include listings with unknown furnished status?
         *
         * @param {[number, number]} securityDepositRange - [minSecurityDeposit, maxSecurityDeposit]
         * @param {boolean} securityDepositIncludeMissing - Include listings with null/undefined deposit?
         *
         * @param {[number, number]} petDepositRange - [minPetDeposit, maxPetDeposit]
         * @param {boolean} petDepositIncludeMissing - Include listings with null/undefined pet deposit?
         *
         * @param {[number, number]} keyDepositRange - [minKeyDeposit, maxKeyDeposit]
         * @param {boolean} keyDepositIncludeMissing - Include listings with null/undefined key deposit?
         *
         * @param {[number, number]} otherDepositRange - [minOtherDeposit, maxOtherDeposit]
         * @param {boolean} otherDepositIncludeMissing - Include listings with null/undefined other deposit?
         *
         * @param {string[]} laundryChoices - Array of selected laundry categories
         * @param {boolean} laundryIncludeMissing - Include listings with unknown laundry category?
         *
         * @param {string[]} subtypeSelection - List of selected property subtypes
         * @param {string|null} dateStart - Start date (YYYY-MM-DD) for listed_date range
         *
         * @param {string|null} dateEnd - End date (YYYY-MM-DD) for listed_date range
         * @param {boolean} dateIncludeMissing - Whether to include properties with missing listed_date
         *
         * @param {[number, number]} downloadSpeedRange - [minDownload, maxDownload]
         * @param {[number, number]} uploadSpeedRange - [minUpload, maxUpload]
         *
         * @param {boolean} speedIncludeMissing - Whether to include listings with missing ISP speeds
         * @param {string[]|string} rentControlStatus - Selected statuses or a legacy single choice
         *
         * @param {number} priceUpperBound - Finite display maximum for the rent slider
         * @param {number} bedroomsUpperBound - Slider endpoint that represents bedrooms-or-more
         *
         * @param {number} bathroomsUpperBound - Slider endpoint that represents bathrooms-or-more
         * @param {number} sqftUpperBound - Finite display maximum for square footage
         *
         * @param {number} ppsqftUpperBound - Finite display maximum for price per square foot
         * @param {number} parkingUpperBound - Slider endpoint that represents parking-spaces-or-more
         *
         * @param {number} securityUpperBound - Finite display maximum for security deposits
         * @param {number} petDepositUpperBound - Finite display maximum for pet deposits
         *
         * @param {number} keyDepositUpperBound - Finite display maximum for key deposits
         * @param {number} otherDepositUpperBound - Finite display maximum for other deposits
         *
         * @param {Object} zipBoundaryData - Optional ZIP boundary feature payload
         * @param {Object} fullGeojson - GeoJSON data with .features array
         *
         * @param {string} hasAc - Any, Yes, No, or unknown AC choice
         * @param {string} hasDishwasher - Any, Yes, No, or unknown dishwasher choice
         * @param {boolean} quiet - Suppress analytics and debug publication for histogram samples.
         * @returns {Object} - A GeoJSON FeatureCollection of filtered features
         */
        filterAndClusterLease: function(
            priceRange,
            bedroomsRange,
            bathroomsRange,
            petPolicy,
            sqftRange,
            sqftIncludeMissing,
            ppsqftRange,
            ppsqftIncludeMissing,
            parkingSpacesRange,
            parkingSpacesIncludeMissing,
            yearBuiltRange,
            yearBuiltIncludeMissing,
            rentalTerms,
            termsIncludeMissing,
            furnishedChoices,
            furnishedIncludeMissing,
            securityDepositRange,
            securityDepositIncludeMissing,
            petDepositRange,
            petDepositIncludeMissing,
            keyDepositRange,
            keyDepositIncludeMissing,
            otherDepositRange,
            otherDepositIncludeMissing,
            laundryChoices,
            laundryIncludeMissing,
            subtypeSelection,
            dateStart,
            dateEnd,
            dateIncludeMissing,
            downloadSpeedRange,
            uploadSpeedRange,
            speedIncludeMissing,
            rentControlStatus,
            priceUpperBound,
            bedroomsUpperBound,
            bathroomsUpperBound,
            sqftUpperBound,
            ppsqftUpperBound,
            parkingUpperBound,
            securityUpperBound,
            petDepositUpperBound,
            keyDepositUpperBound,
            otherDepositUpperBound,
            zipBoundaryData,
            fullGeojson,
            hasAc,
            hasDishwasher,
            quiet = false
        ) {
            if (!quiet) window.larentals?.analytics?.trackLeaseFilterChanges();

            if (!fullGeojson || !fullGeojson.features) {
                return window.dash_clientside.no_update;
            }

            const exclusionCollector = quiet ? null : window.larentals?.filterDevtools?.createRunCollector(
                "lease",
                fullGeojson.features.length,
            );

            // Deconstruct range arrays
            const [minPrice, maxPrice]           = priceRange;
            const [minBedrooms, maxBedrooms]     = bedroomsRange;
            const [minBathrooms, maxBathrooms]   = bathroomsRange;
            const [minSqft, maxSqft]             = sqftRange;
            const [minPpsqft, maxPpsqft]         = ppsqftRange;
            const [minParking, maxParking]        = parkingSpacesRange;
            const [minYear, maxYear]             = yearBuiltRange;
            const [minSecurityDeposit, maxSecurityDeposit] = securityDepositRange;
            const [minPetDeposit, maxPetDeposit]           = petDepositRange;
            const [minKeyDeposit, maxKeyDeposit]           = keyDepositRange;
            const [minOtherDeposit, maxOtherDeposit]       = otherDepositRange;

            const upperIsOpen = (selectedMaximum, configuredMaximum) => (
                Number.isFinite(Number(configuredMaximum)) &&
                selectedMaximum >= Number(configuredMaximum)
            );
            const exactUpperIsOpen = (selectedMaximum) => (
                selectedMaximum === null || selectedMaximum === undefined || selectedMaximum === ""
            );
            const priceUpperIsOpen = exactUpperIsOpen(maxPrice);
            const bedroomsUpperIsOpen = upperIsOpen(maxBedrooms, bedroomsUpperBound);
            const bathroomsUpperIsOpen = upperIsOpen(maxBathrooms, bathroomsUpperBound);
            const sqftUpperIsOpen = exactUpperIsOpen(maxSqft);
            const ppsqftUpperIsOpen = exactUpperIsOpen(maxPpsqft);
            const parkingUpperIsOpen = upperIsOpen(maxParking, parkingUpperBound);
            const securityUpperIsOpen = exactUpperIsOpen(maxSecurityDeposit);
            const petDepositUpperIsOpen = exactUpperIsOpen(maxPetDeposit);
            const keyDepositUpperIsOpen = exactUpperIsOpen(maxKeyDeposit);
            const otherDepositUpperIsOpen = exactUpperIsOpen(maxOtherDeposit);

            const normalizedDownloadSpeedRange = Array.isArray(downloadSpeedRange)
                ? downloadSpeedRange
                : [downloadSpeedRange, downloadSpeedRange];
            const normalizedUploadSpeedRange = Array.isArray(uploadSpeedRange)
                ? uploadSpeedRange
                : [uploadSpeedRange, uploadSpeedRange];
            const [minDownloadSpeed, maxDownloadSpeed] = normalizedDownloadSpeedRange;
            const [minUploadSpeed, maxUploadSpeed] = normalizedUploadSpeedRange;

            // ZIP boundary setup
            const zipCodes = Array.isArray(zipBoundaryData?.zip_codes)
                ? zipBoundaryData.zip_codes
                : (zipBoundaryData?.zip_code ? [String(zipBoundaryData.zip_code).trim()] : []);
            const zipFeatures = Array.isArray(zipBoundaryData?.features)
                ? zipBoundaryData.features
                : (zipBoundaryData?.feature ? [zipBoundaryData.feature] : []);
            const shouldFilterByZip = zipFeatures.length > 0 || zipCodes.length > 0;

            // Convert "include missing" flags to booleans
            const sqftIncludeMissingBool            = Boolean(sqftIncludeMissing);
            const ppsqftIncludeMissingBool          = Boolean(ppsqftIncludeMissing);
            const parkingSpacesIncludeMissingBool   = Boolean(parkingSpacesIncludeMissing);
            const yearBuiltIncludeMissingBool       = Boolean(yearBuiltIncludeMissing);
            const termsIncludeMissingBool           = Boolean(termsIncludeMissing);
            const furnishedIncludeMissingBool       = Boolean(furnishedIncludeMissing);
            const securityDepositIncludeMissingBool = Boolean(securityDepositIncludeMissing);
            const petDepositIncludeMissingBool      = Boolean(petDepositIncludeMissing);
            const keyDepositIncludeMissingBool      = Boolean(keyDepositIncludeMissing);
            const otherDepositIncludeMissingBool    = Boolean(otherDepositIncludeMissing);
            const laundryIncludeMissingBool         = Boolean(laundryIncludeMissing);
            const dateIncludeMissingBool            = Boolean(dateIncludeMissing);
            const speedIncludeMissingBool           = Boolean(speedIncludeMissing);

            // Convert dateStart and dateEnd to Date objects
            const filterMinDate = dateStart ? new Date(dateStart) : null;
            const filterMaxDate = dateEnd ? new Date(dateEnd) : null;

            // Filter each feature
            const filteredFeatures = fullGeojson.features.filter(feature => {
                // Basic properties
                const price = feature.properties.list_price;
                const bedrooms = feature.properties.bedrooms;
                const bathrooms = feature.properties.total_bathrooms;
                const petPolicyValue = feature.properties.pet_policy;
                const sqft = feature.properties.sqft;
                const ppsqft = feature.properties.ppsqft;
                const parkingSpaces = feature.properties.parking_spaces;
                const yearBuilt = feature.properties.year_built;
                const laundryCategory = feature.properties.laundry_category;
                const subtype = feature.properties.subtype;
                const date = feature.properties.listed_date;
                const mls_number = feature.properties.mls_number;
                const downloadSpeed = feature.properties.best_dn;
                const uploadSpeed = feature.properties.best_up;
                const termsValueRaw = feature.properties.terms;
                const rentControlStatusValue = feature.properties.rent_control_status || "unknown";
                // Normalize terms: null/undefined stay null, non-null strings are trimmed.
                const termsValue = (termsValueRaw === null || termsValueRaw === undefined)
                    ? null
                    : String(termsValueRaw).trim();
                const isTermsMissing = (termsValue === null || termsValue === "");

                // Transform "Both" -> "Furnished Or Unfurnished"
                let furnished = feature.properties.furnished;
                if (furnished === "Both") {
                    furnished = "Furnished Or Unfurnished";
                }

                // Deposits
                const securityDeposit = feature.properties.security_deposit;
                const petDeposit = feature.properties.pet_deposit;
                const keyDeposit = feature.properties.key_deposit;
                const otherDeposit = feature.properties.other_deposit;

                // An unreported or call-only rule remains uncertain, not allowed.
                const petStatus = window.larentals.filters.petPolicyStatus(petPolicyValue);
                let petPolicyFilter = true;
                if (Array.isArray(petPolicy)) {
                    petPolicyFilter = !petPolicy.length || petPolicy.includes(petStatus);
                } else if (petPolicy === "allowed" || petPolicy === true) {
                    petPolicyFilter = petStatus === "allowed";
                } else if (petPolicy === "possible") {
                    petPolicyFilter = petStatus !== "prohibited";
                } else if (petPolicy === "unknown") {
                    petPolicyFilter = petStatus === "unknown";
                } else if (petPolicy === "prohibited" || petPolicy === false) {
                    petPolicyFilter = petStatus === "prohibited";
                }

                // 2) sqftFilter
                let sqftFilter = true;
                if (sqftIncludeMissingBool) {
                    sqftFilter = (sqft === null || sqft === undefined) ||
                                 (sqft >= minSqft &&
                                  (sqftUpperIsOpen || sqft <= maxSqft));
                } else {
                    sqftFilter = (sqft !== null && sqft !== undefined) &&
                                 (sqft >= minSqft &&
                                  (sqftUpperIsOpen || sqft <= maxSqft));
                }

                // 3) ppsqftFilter
                let ppsqftFilter = true;
                if (ppsqftIncludeMissingBool) {
                    ppsqftFilter = (ppsqft === null || ppsqft === undefined) ||
                                   (ppsqft >= minPpsqft &&
                                    (ppsqftUpperIsOpen || ppsqft <= maxPpsqft));
                } else {
                    ppsqftFilter = (ppsqft !== null && ppsqft !== undefined) &&
                                   (ppsqft >= minPpsqft &&
                                    (ppsqftUpperIsOpen || ppsqft <= maxPpsqft));
                }

                // 4) parkingFilter
                let parkingFilter = true;
                if (parkingSpacesIncludeMissingBool) {
                    parkingFilter = (parkingSpaces === null || parkingSpaces === undefined) ||
                                    (parkingSpaces >= minParking &&
                                     (parkingUpperIsOpen || parkingSpaces <= maxParking));
                } else {
                    parkingFilter = (parkingSpaces !== null && parkingSpaces !== undefined) &&
                                    (parkingSpaces >= minParking &&
                                     (parkingUpperIsOpen || parkingSpaces <= maxParking));
                }

                // 5) yearBuiltFilter
                let yearBuiltFilter = true;
                if (yearBuiltIncludeMissingBool) {
                    yearBuiltFilter = (yearBuilt === null || yearBuilt === undefined) ||
                                      (yearBuilt >= minYear && yearBuilt <= maxYear);
                } else {
                    yearBuiltFilter = (yearBuilt !== null && yearBuilt !== undefined) &&
                                      (yearBuilt >= minYear && yearBuilt <= maxYear);
                }

                // 6) termsFilter
                let termsFilter = true;
                const chosenTerms = Array.isArray(rentalTerms)
                    ? rentalTerms.filter(t => t && String(t).trim().length > 0)
                    : [];
                if (chosenTerms.length === 0) {
                    termsFilter = !isTermsMissing || termsIncludeMissingBool;
                } else {
                    // Include missing terms only if the listing is missing terms AND
                    // the "include missing" switch is on
                    const unknownFilter = isTermsMissing && termsIncludeMissingBool;

                    const pattern = chosenTerms.map(term =>
                        term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
                    ).join("|");
                    const regex = new RegExp(pattern, "i");
                    termsFilter = (termsValue !== null && termsValue !== "" && regex.test(termsValue)) || unknownFilter;
                }

                // 7) furnishedFilter
                let furnishedFilter = true;
                const isFurnishedMissing = (
                    furnished === null ||
                    furnished === undefined ||
                    furnished === "" ||
                    furnished === "Unknown"
                );
                const chosenFurnished = Array.isArray(furnishedChoices)
                    ? furnishedChoices.filter(value => value && value !== "Unknown")
                    : [];
                if (chosenFurnished.length === 0) {
                    furnishedFilter = !isFurnishedMissing || furnishedIncludeMissingBool;
                } else {
                    const unknownFilter = isFurnishedMissing && furnishedIncludeMissingBool;
                    furnishedFilter = chosenFurnished.includes(furnished) || unknownFilter;
                }

                // 8) securityDepositFilter
                let securityDepositFilter = true;
                if (securityDepositIncludeMissingBool) {
                    securityDepositFilter = (securityDeposit === null || securityDeposit === undefined) ||
                                            (securityDeposit >= minSecurityDeposit &&
                                             (securityUpperIsOpen || securityDeposit <= maxSecurityDeposit));
                } else {
                    securityDepositFilter = (securityDeposit !== null && securityDeposit !== undefined) &&
                                            (securityDeposit >= minSecurityDeposit &&
                                             (securityUpperIsOpen || securityDeposit <= maxSecurityDeposit));
                }

                // 9) petDepositFilter
                let petDepositFilter = true;
                if (petDepositIncludeMissingBool) {
                    petDepositFilter = (petDeposit === null || petDeposit === undefined) ||
                                       (petDeposit >= minPetDeposit &&
                                        (petDepositUpperIsOpen || petDeposit <= maxPetDeposit));
                } else {
                    petDepositFilter = (petDeposit !== null && petDeposit !== undefined) &&
                                       (petDeposit >= minPetDeposit &&
                                        (petDepositUpperIsOpen || petDeposit <= maxPetDeposit));
                }

                // 10) keyDepositFilter
                let keyDepositFilter = true;
                if (keyDepositIncludeMissingBool) {
                    keyDepositFilter = (keyDeposit === null || keyDeposit === undefined) ||
                                       (keyDeposit >= minKeyDeposit &&
                                        (keyDepositUpperIsOpen || keyDeposit <= maxKeyDeposit));
                } else {
                    keyDepositFilter = (keyDeposit !== null && keyDeposit !== undefined) &&
                                       (keyDeposit >= minKeyDeposit &&
                                        (keyDepositUpperIsOpen || keyDeposit <= maxKeyDeposit));
                }

                // 11) otherDepositFilter
                let otherDepositFilter = true;
                if (otherDepositIncludeMissingBool) {
                    otherDepositFilter = (otherDeposit === null || otherDeposit === undefined) ||
                                         (otherDeposit >= minOtherDeposit &&
                                          (otherDepositUpperIsOpen || otherDeposit <= maxOtherDeposit));
                } else {
                    otherDepositFilter = (otherDeposit !== null && otherDeposit !== undefined) &&
                                         (otherDeposit >= minOtherDeposit &&
                                          (otherDepositUpperIsOpen || otherDeposit <= maxOtherDeposit));
                }

                // 12) laundryFilter
                let laundryFilter = true;
                const isLaundryMissing = (
                    laundryCategory === null ||
                    laundryCategory === undefined ||
                    laundryCategory === "Unknown"
                );
                const chosenLaundry = Array.isArray(laundryChoices)
                    ? laundryChoices.filter(value => value && value !== "Unknown")
                    : [];
                if (chosenLaundry.length === 0) {
                    laundryFilter = !isLaundryMissing || laundryIncludeMissingBool;
                } else {
                    const unknownLaundryOk = isLaundryMissing && laundryIncludeMissingBool;
                    laundryFilter = chosenLaundry.includes(laundryCategory) || unknownLaundryOk;
                }

                // Group choices and exact MLS types share the same dropdown.
                const subtypeFilter = window.larentals.filters.matchesHomeType(subtype, subtypeSelection);

                // 14) priceFilter, bedroomsFilter, bathroomsFilter
                const priceFilter = price >= minPrice &&
                    (priceUpperIsOpen || price <= maxPrice);
                const bedroomsFilter = bedrooms >= minBedrooms &&
                    (bedroomsUpperIsOpen || bedrooms <= maxBedrooms);
                const bathroomsFilter = bathrooms >= minBathrooms &&
                    (bathroomsUpperIsOpen || bathrooms <= maxBathrooms);

                // 15) dateFilter
                let dateFilter = true;
                const listingDate = date ? new Date(date) : null;
                if (dateIncludeMissingBool) {
                    dateFilter = (listingDate === null) ||
                                 (listingDate >= filterMinDate && listingDate <= filterMaxDate);
                } else {
                    dateFilter = (listingDate !== null) &&
                                 (listingDate >= filterMinDate && listingDate <= filterMaxDate);
                }

                // 16) ISP speed filters
                const downloadSpeedFilter = speedRangeFilter(
                    downloadSpeed,
                    minDownloadSpeed,
                    maxDownloadSpeed,
                    speedIncludeMissingBool,
                );
                const uploadSpeedFilter = speedRangeFilter(
                    uploadSpeed,
                    minUploadSpeed,
                    maxUploadSpeed,
                    speedIncludeMissingBool,
                );

                // 17) The LAHD inventory is property-level. `some` therefore
                // means some units are covered, not necessarily this listing.
                const rentControlFilter = Array.isArray(rentControlStatus)
                    ? !rentControlStatus.length || rentControlStatus.includes(rentControlStatusValue)
                    : !rentControlStatus || rentControlStatus === "any" || rentControlStatusValue === rentControlStatus;

                // 18) ZIP boundary filter (Census ZCTA)
                let zipFilter = true;
                if (shouldFilterByZip) {
                    zipFilter = (
                        featureWithinAnyPolygon(feature, zipFeatures) ||
                        featureMatchesAnyZip(feature, zipCodes)
                    );
                }

                const acFilter = !hasAc || hasAc === "any" ||
                    (hasAc === "unknown" ? !["Yes", "No"].includes(feature.properties.has_ac) : feature.properties.has_ac === hasAc);
                const dishwasherFilter = !hasDishwasher || hasDishwasher === "any" ||
                    (hasDishwasher === "unknown" ? !["Yes", "No"].includes(feature.properties.has_dishwasher) : feature.properties.has_dishwasher === hasDishwasher);

                // Combine all filters
                const includeFeature =
                    priceFilter &&
                    bedroomsFilter &&
                    bathroomsFilter &&
                    petPolicyFilter &&
                    acFilter &&
                    dishwasherFilter &&
                    sqftFilter &&
                    ppsqftFilter &&
                    parkingFilter &&
                    yearBuiltFilter &&
                    termsFilter &&
                    furnishedFilter &&
                    securityDepositFilter &&
                    petDepositFilter &&
                    keyDepositFilter &&
                    otherDepositFilter &&
                    laundryFilter &&
                    subtypeFilter &&
                    dateFilter &&
                    downloadSpeedFilter &&
                    uploadSpeedFilter &&
                    rentControlFilter &&
                    zipFilter;

                if (!includeFeature && exclusionCollector) {
                    const failedReasons = [];

                    if (!priceFilter) failedReasons.push("Price");
                    if (!bedroomsFilter) failedReasons.push("Bedrooms");
                    if (!bathroomsFilter) failedReasons.push("Bathrooms");
                    if (!petPolicyFilter) failedReasons.push("Pet policy");
                    if (!acFilter) failedReasons.push("Air conditioning");
                    if (!dishwasherFilter) failedReasons.push("Dishwasher");
                    if (!sqftFilter) failedReasons.push("Sqft");
                    if (!ppsqftFilter) failedReasons.push("Price per sqft");
                    if (!parkingFilter) failedReasons.push("Parking");
                    if (!yearBuiltFilter) failedReasons.push("Year built");
                    if (!termsFilter) failedReasons.push("Lease terms");
                    if (!furnishedFilter) failedReasons.push("Furnished");
                    if (!securityDepositFilter) failedReasons.push("Security deposit");
                    if (!petDepositFilter) failedReasons.push("Pet deposit");
                    if (!keyDepositFilter) failedReasons.push("Key deposit");
                    if (!otherDepositFilter) failedReasons.push("Other deposit");
                    if (!laundryFilter) failedReasons.push("Laundry");
                    if (!subtypeFilter) failedReasons.push("Subtype");
                    if (!dateFilter) failedReasons.push("Listed date");
                    if (!downloadSpeedFilter) failedReasons.push("Download speed");
                    if (!uploadSpeedFilter) failedReasons.push("Upload speed");
                    if (!rentControlFilter) failedReasons.push("Rent control");
                    if (!zipFilter) failedReasons.push("ZIP boundary");

                    exclusionCollector.capture(mls_number, failedReasons, feature.properties);
                }

                return includeFeature;
            });

            exclusionCollector?.publish(filteredFeatures.length);

            // Return the filtered FeatureCollection
            return {
                type: "FeatureCollection",
                features: filteredFeatures
            };
        }
    })
});

window.larentals = window.larentals || {};
window.larentals.filters = window.larentals.filters || {};
/**
 * Adapt the responsive Rent filter-state object to the existing filter engine.
 * Reusing the existing filter path keeps drawer results consistent with desktop controls.
 *
 * @param {Object<string, *>} state Applied rental filter values.
 * @param {{type: string, features: Array<Object>}} fullGeojson Source listings.
 *
 * @param {boolean} quiet Suppress analytics and debug publication for auxiliary samples.
 * @returns {{type: string, features: Array<Object>}} Filtered rental listings.
 */
window.larentals.filters.filterLeaseState = function(state, fullGeojson, quiet = false) {
    return window.dash_clientside.clientside.filterAndClusterLease(
        state.priceRange,
        state.bedroomsRange,
        state.bathroomsRange,
        state.pets,
        state.sqftRange,
        state.sqftMissing,
        state.ppsqftRange,
        state.ppsqftMissing,
        state.parkingRange,
        state.parkingMissing,
        state.yearRange,
        state.yearMissing,
        state.terms,
        state.termsMissing,
        state.furnished,
        state.furnishedMissing,
        state.securityRange,
        state.securityMissing,
        state.petDepositRange,
        state.petDepositMissing,
        state.keyDepositRange,
        state.keyDepositMissing,
        state.otherDepositRange,
        state.otherDepositMissing,
        state.laundry,
        state.laundryMissing,
        state.subtypes,
        state.dateStart,
        state.dateEnd,
        state.dateMissing,
        state.downloadRange,
        state.uploadRange,
        state.ispMissing,
        state.rentControl,
        state.priceUpperBound,
        state.bedroomsUpperBound,
        state.bathroomsUpperBound,
        state.sqftUpperBound,
        state.ppsqftUpperBound,
        state.parkingUpperBound,
        state.securityUpperBound,
        state.petDepositUpperBound,
        state.keyDepositUpperBound,
        state.otherDepositUpperBound,
        state.zipBoundary,
        fullGeojson,
        state.requiredAmenities?.includes("has_ac") ? "Yes" : "any",
        state.requiredAmenities?.includes("has_dishwasher") ? "Yes" : "any",
        quiet
    );
};
