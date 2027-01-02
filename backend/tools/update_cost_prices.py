"""Rebuild Cluster Cost's bundled price table from public on-demand price lists (ADR 0060).

    uv run python tools/update_cost_prices.py [--out FILE] [--only aws,azure,gcp]

It reads only public pages, with no account and no key:

- AWS: the price data behind the EC2 On-Demand pricing page (Linux, shared tenancy).
- Azure: the Retail Prices API (Linux, pay as you go; no Spot, no Low Priority).
- Google Cloud: the machine type list of gcloud-compute.com (Apache-2.0, built from Google's SKU
  catalogue by Nils Knieling, credited in NOTICE).

The result is the file KubeiQ ships (``products/cost/assets/prices.json.gz``). The same file can
be loaded into a running KubeiQ from Cluster Cost, Prices. Nothing in KubeiQ runs this by itself.
"""

import argparse
import csv
import gzip
import io
import json
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

OUT = Path(__file__).parent.parent / "src/kubeiq/products/cost/assets/prices.json.gz"
AWS_LOCATIONS = "https://b0.p.awsstatic.com/locations/1.0/aws/current/locations.json"
AWS_PRICES = (
    "https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/"
    "ec2-ondemand-without-sec-sel/{location}/Linux/index.json"
)
AZURE_PRICES = "https://prices.azure.com/api/retail/prices"
GCP_PRICES = "https://gcloud-compute.com/machine-types-regions.csv"
TIMEOUT = 90


def fetch(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(url)
    request = urllib.request.Request(url, headers={"User-Agent": "kubeiq-price-table"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
        data: bytes = response.read()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def aws() -> dict[str, dict[str, float]]:
    locations = json.loads(fetch(AWS_LOCATIONS))
    regions = {
        name: place["code"]
        for name, place in locations.items()
        if place.get("type") == "AWS Region"
    }

    def one(item: tuple[str, str]) -> tuple[str, dict[str, float]]:
        name, code = item
        try:
            body = json.loads(fetch(AWS_PRICES.format(location=urllib.parse.quote(name))))
        except Exception as exc:
            print(f"aws {code}: {exc}", file=sys.stderr)
            return code, {}
        prices = {}
        for rows in body.get("regions", {}).values():
            for row in rows.values():
                price = float(row.get("price") or 0)
                if price > 0 and row.get("Instance Type"):
                    prices[row["Instance Type"]] = round(price, 5)
        return code, prices

    with ThreadPoolExecutor(8) as pool:
        return {code: prices for code, prices in pool.map(one, regions.items()) if prices}


def azure_regions() -> list[str]:
    """Every region that sells one common size: the API has no list of regions."""
    query = "serviceName eq 'Virtual Machines' and armSkuName eq 'Standard_D2s_v3'"
    return sorted({i["armRegionName"] for i in azure_items(query) if i.get("armRegionName")})


def azure_items(query: str) -> list[dict[str, Any]]:
    url: str | None = f"{AZURE_PRICES}?{urllib.parse.urlencode({'$filter': query})}"
    items: list[dict[str, Any]] = []
    while url:
        body = json.loads(fetch(url))
        items += body.get("Items") or []
        url = body.get("NextPageLink")
    return items


def azure() -> dict[str, dict[str, float]]:
    def one(region: str) -> tuple[str, dict[str, float]]:
        query = (
            "serviceName eq 'Virtual Machines' and priceType eq 'Consumption' "
            f"and armRegionName eq '{region}'"
        )
        try:
            items = azure_items(query)
        except Exception as exc:
            print(f"azure {region}: {exc}", file=sys.stderr)
            return region, {}
        prices: dict[str, float] = {}
        for item in items:
            name, sku = str(item.get("productName") or ""), str(item.get("skuName") or "")
            if "Windows" in name or "Spot" in sku or "Low Priority" in sku:
                continue
            if item.get("unitOfMeasure") != "1 Hour" or not item.get("armSkuName"):
                continue
            price = float(item.get("retailPrice") or 0)
            if price > 0:
                size = item["armSkuName"]
                prices[size] = round(min(price, prices.get(size, price)), 5)
        return region, prices

    with ThreadPoolExecutor(6) as pool:
        return {region: prices for region, prices in pool.map(one, azure_regions()) if prices}


def gcp() -> dict[str, dict[str, float]]:
    prices: dict[str, dict[str, float]] = {}
    for row in csv.DictReader(io.StringIO(fetch(GCP_PRICES).decode())):
        try:
            hour = float(row["hour"])
        except (KeyError, ValueError):
            continue
        if hour > 0 and row.get("name") and row.get("region"):
            prices.setdefault(row["region"], {})[row["name"]] = round(hour, 5)
    return prices


SOURCES = {"aws": aws, "azure": azure, "gcp": gcp}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--only", default=",".join(SOURCES))
    args = parser.parse_args()
    old: dict[str, Any] = {}
    if args.out.exists():
        old = json.loads(gzip.decompress(args.out.read_bytes())).get("instances", {})
    instances = dict(old)
    for name in args.only.split(","):
        found = SOURCES[name.strip()]()
        if not found:
            raise SystemExit(f"{name}: no prices were read; the old ones are kept")
        instances[name.strip()] = found
        print(f"{name}: {len(found)} regions, {sum(len(v) for v in found.values())} prices")
    table = {
        "version": 1,
        "updated": datetime.now(UTC).date().isoformat(),
        "currency": "USD",
        "note": "Public on-demand list prices per hour, Linux. Not a bill.",
        "instances": instances,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(table, sort_keys=True, separators=(",", ":")).encode()
    args.out.write_bytes(gzip.compress(data, mtime=0))
    print(f"{args.out}: {len(data) // 1024} KiB, {args.out.stat().st_size // 1024} KiB packed")


if __name__ == "__main__":
    main()
