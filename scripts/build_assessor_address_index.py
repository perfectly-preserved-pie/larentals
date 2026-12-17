"""Build the server-side address index from LA County's 2025 assessor roll."""

import argparse
import csv
import io
import json
import re
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from functions.assessor_parcels import ASSESSOR_ADDRESS_INDEX, normalize_assessor_unit
from functions.lahd import _normalize_property_address_for_lookup


def build_index(source: Path, output: Path, roll_year: str) -> None:
    """Publish address keys and AINs for one roll year from the county CSV archive.

    The bulk file includes several years and two ZIP columns. Use the last ZIP
    column alongside the structured situs address and omit historical rows.
    Keep collisions as null entries so a duplicated address cannot link to an
    arbitrary parcel. Replace the output only after every ZIP has been written.

    Args:
        source: County parcel archive containing Parcel_Data_0.csv.
        output: Destination for the ZIP-partitioned address index.
        roll_year: Roll year as it appears in the CSV.

    Returns:
        None.
    """
    postal_zips = defaultdict(dict)
    with ZipFile(source) as archive, archive.open("Parcel_Data_0.csv") as raw:
        for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
            if row["Roll Year"] != roll_year:
                continue
            ain = row["AIN"].strip()
            postal_zip = row["Zip Code"].strip()[:5]
            if not re.fullmatch(r"[0-9]{10}", ain) or not re.fullmatch(r"[0-9]{5}", postal_zip):
                continue
            if not row["Address House Number"].strip() or not row["Street"].strip():
                continue
            street = _normalize_property_address_for_lookup(" ".join(
                row[field] for field in (
                    "Address House Number", "Address House Number Fraction", "Direction", "Street",
                )
            ))
            unit = normalize_assessor_unit(row["Unit Number"])
            units = postal_zips[postal_zip].setdefault(street, {})
            if units.setdefault(unit, ain) != ain:
                units[unit] = None

    if not postal_zips:
        raise ValueError(f"No parcel addresses found for roll year {roll_year}")

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as archive:
            for postal_zip, addresses in sorted(postal_zips.items()):
                archive.writestr(f"{postal_zip}.json", json.dumps(addresses, separators=(",", ":"), sort_keys=True))
        staged.chmod(0o644)
        staged.replace(output)
    finally:
        staged.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="County assessor parcel roll ZIP")
    parser.add_argument("--output", type=Path, default=ASSESSOR_ADDRESS_INDEX)
    parser.add_argument("--roll-year", default="2025")
    args = parser.parse_args()
    build_index(args.source, args.output, args.roll_year)
