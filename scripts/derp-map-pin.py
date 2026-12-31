#!/usr/bin/env python3
"""Write, or check, the pinned copy of Tailscale's default DERP map.

    scripts/derp-map-pin.py --from-json FILE [--out PATH]   write the pinned YAML from a saved JSON copy
    scripts/derp-map-pin.py --fetch [--out PATH]            fetch the live map, then write it
                                                           (both also keep the source JSON in
                                                           tests/fixtures/derp-map-source.json,
                                                           or --source-out PATH)
    scripts/derp-map-pin.py --check [--pinned PATH]         compare the pinned copy with the live map
    scripts/derp-map-pin.py --summary PATH                  print the regions and nodes of a pinned file

Why a pinned copy at all: headscale 0.29.4 fetches every `derp.urls` entry while it starts and
gives up when one fetch fails (hscontrol/derp/derp.go GetDERPMap returns the first error,
hscontrol/app.go wraps it as "getting DERPMap" and exits). A host whose DNS or uplink is down
for two minutes therefore has no control plane for two minutes, even though nothing about the
DERP relays changed. A file in `derp.paths` is read from disk, so the server starts without the
network. The price is that the map only changes when this file changes: run --fetch when the
package is released (and --check in CI shows when Tailscale's map has moved on).

headscale reads `derp.paths` with gopkg.in/yaml.v3 into tailcfg.DERPMap, whose fields carry
JSON tags only. yaml.v3 then matches the lower-cased Go field names (regionid, hostname, ipv4,
canport80, ...) and needs integer region keys, so the JSON the URL serves cannot be copied
verbatim: this script maps each JSON field name to the name yaml.v3 expects and writes block
YAML with every string double-quoted. Only the standard library is used.
"""
import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

URL = "https://controlplane.tailscale.com/derpmap/default"
REPO = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO / "config" / "templates" / "headscale" / "derp.yaml"
# The JSON the pinned file was written from; CI decodes the pinned file with headscale's own
# loader and compares it with this copy (tests/derp-map/pinned_map_test.go).
DEFAULT_SOURCE_OUT = REPO / "tests" / "fixtures" / "derp-map-source.json"

# JSON field names of tailcfg.DERPRegion and tailcfg.DERPNode (tailscale.com 1.10x) that the
# default map uses or may use. An unknown field is refused rather than silently dropped.
REGION_FIELDS = ("RegionID", "RegionCode", "RegionName", "Latitude", "Longitude", "Avoid",
                 "NoMeasureNoHome", "Nodes")
NODE_FIELDS = ("Name", "RegionID", "HostName", "CertName", "IPv4", "IPv6", "STUNPort", "STUNOnly",
               "DERPPort", "InsecureForTests", "STUNTestIP", "CanPort80")


def scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(value)  # a JSON string is a valid double-quoted YAML scalar
    raise ValueError(f"unexpected value type {type(value).__name__}")


def validate(data: dict) -> dict:
    extra = set(data) - {"Regions"}
    if extra:
        raise ValueError(f"unexpected top-level keys: {sorted(extra)}")
    regions = data.get("Regions")
    if not isinstance(regions, dict) or not regions:
        raise ValueError("the map has no regions")
    for key, region in regions.items():
        if not isinstance(region, dict) or int(key) != region.get("RegionID"):
            raise ValueError(f"region {key}: key and RegionID differ")
        unknown = set(region) - set(REGION_FIELDS)
        if unknown:
            raise ValueError(f"region {key}: unknown fields {sorted(unknown)}")
        nodes = region.get("Nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError(f"region {key}: no nodes")
        for node in nodes:
            unknown = set(node) - set(NODE_FIELDS)
            if unknown:
                raise ValueError(f"region {key}: node with unknown fields {sorted(unknown)}")
            if not node.get("HostName") or node.get("RegionID") != region["RegionID"]:
                raise ValueError(f"region {key}: node without a host name or with another region")
    return regions


def to_yaml(raw: bytes) -> str:
    data = json.loads(raw)
    regions = validate(data)
    digest = hashlib.sha256(raw).hexdigest()
    out = [
        "# Tailscale's default DERP map, pinned. Written by scripts/derp-map-pin.py; do not edit by hand.",
        f"# source: {URL}",
        f"# source-sha256: {digest}",
        f"# regions: {len(regions)}",
        "#",
        "# Rendered to ~/.config/headscale/headscale/derp.yaml and read by headscale from",
        "# /etc/headscale/derp.yaml (derp.paths in config.yaml), so the control plane starts",
        "# even when DNS or the uplink is down. Field names are what gopkg.in/yaml.v3 expects for",
        "# tailcfg.DERPMap (lower-cased Go field names); region keys are integers.",
        "regions:",
    ]
    for key in sorted(regions, key=int):
        region = regions[key]
        out.append(f"  {int(key)}:")
        for field in REGION_FIELDS:
            if field == "Nodes" or field not in region:
                continue
            out.append(f"    {field.lower()}: {scalar(region[field])}")
        out.append("    nodes:")
        for node in region["Nodes"]:
            first = True
            for field in NODE_FIELDS:
                if field not in node:
                    continue
                prefix = "      - " if first else "        "
                out.append(f"{prefix}{field.lower()}: {scalar(node[field])}")
                first = False
    return "\n".join(out) + "\n"


def fetch(timeout: float) -> bytes:
    req = urllib.request.Request(URL, headers={"User-Agent": "derp-map-pin"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https URL
        return resp.read()


def summary_from_json(raw: bytes) -> dict[int, list[tuple[str, str]]]:
    regions = validate(json.loads(raw))
    return {int(k): sorted((n["Name"], n["HostName"]) for n in r["Nodes"]) for k, r in regions.items()}


def summary_from_pinned(text: str) -> dict[int, list[tuple[str, str]]]:
    """Read back the subset of YAML this script writes (not a general YAML parser)."""
    result: dict[int, list[tuple[str, str]]] = {}
    region = None
    node: dict[str, str] = {}

    def flush() -> None:
        if region is not None and node:
            result[region].append((node.get("name", ""), node.get("hostname", "")))

    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or line == "regions:":
            continue
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":"):
            flush()
            node = {}
            region = int(line.strip()[:-1])
            result[region] = []
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            flush()
            node = {}
            stripped = stripped[2:]
        if line.startswith("      ") and ": " in stripped:
            key, value = stripped.split(": ", 1)
            node[key] = json.loads(value)
    flush()
    return {k: sorted(v) for k, v in result.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--from-json", type=Path)
    mode.add_argument("--fetch", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--summary", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--pinned", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--source-out", type=Path, default=DEFAULT_SOURCE_OUT)
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args()

    if args.summary:
        print(json.dumps(summary_from_pinned(args.summary.read_text()), sort_keys=True))
        return 0
    if args.check:
        raw = fetch(args.timeout)
        live = summary_from_json(raw)
        pinned_text = args.pinned.read_text()
        pinned = summary_from_pinned(pinned_text)

        def body(text: str) -> list[str]:
            return [line for line in text.splitlines() if not line.startswith("#")]

        if body(to_yaml(raw)) == body(pinned_text):
            print(f"pinned DERP map matches the live map field for field: {len(live)} regions")
            return 0
        if live == pinned:
            print(f"pinned DERP map has the same regions and nodes as the live map ({len(live)} regions); "
                  "some other field (address, coordinates, order) differs")
            return 1
        print(f"pinned DERP map differs from the live map: regions only live {sorted(set(live) - set(pinned))}, "
              f"only pinned {sorted(set(pinned) - set(live))}, "
              f"changed {sorted(k for k in set(live) & set(pinned) if live[k] != pinned[k])}")
        return 1
    raw = args.from_json.read_bytes() if args.from_json else fetch(args.timeout)
    text = to_yaml(raw)
    # Round trip: what the reader sees must be exactly what the JSON says.
    if summary_from_pinned(text) != summary_from_json(raw):
        print("internal error: the written YAML does not read back as the source map", file=sys.stderr)
        return 2
    args.out.write_text(text)
    if not (args.from_json and args.from_json.resolve() == args.source_out.resolve()):
        args.source_out.write_bytes(raw)
    print(f"wrote {args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out}: "
          f"{text.count(chr(10))} lines, sha256 {hashlib.sha256(text.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
