// tests/derp-map/pinned_map_test.go: reads the pinned DERP map with headscale's own loader and
// compares it, field for field, with Tailscale's JSON map.
//
// CI (.github/workflows/headscale-dns-start.yml, job derp-map-pinned) copies this file into
// hscontrol/derp of a headscale checkout pinned to the commit of the tag the image builds
// (v0.29.4), so loadDERPMapFromPath below is the exact code that reads derp.paths at start:
// gopkg.in/yaml.v3 into tailcfg.DERPMap at the versions in headscale's go.sum. The JSON side is
// decoded with encoding/json into the same struct, which is what headscale does with a URL.
// Equal structs mean clients get the same map from the file as they got from the URL, every
// field included (addresses, ports, CanPort80, STUN-only, coordinates), not only the fields
// /debug/derp shows.
//
//	PINNED_DERP_YAML  path of config/templates/headscale/derp.yaml
//	SOURCE_DERP_JSON  path of a JSON copy of https://controlplane.tailscale.com/derpmap/default
//	DECODED_OUT       optional: where to write the decoded pinned map as JSON (evidence)
package derp

import (
	"encoding/json"
	"os"
	"reflect"
	"sort"
	"testing"

	"tailscale.com/tailcfg"
)

func TestPinnedDERPMapMatchesSource(t *testing.T) {
	pinnedPath := os.Getenv("PINNED_DERP_YAML")
	sourcePath := os.Getenv("SOURCE_DERP_JSON")
	if pinnedPath == "" || sourcePath == "" {
		t.Fatal("PINNED_DERP_YAML and SOURCE_DERP_JSON must be set")
	}

	got, err := loadDERPMapFromPath(pinnedPath)
	if err != nil {
		t.Fatalf("headscale's loader cannot read the pinned map: %v", err)
	}

	raw, err := os.ReadFile(sourcePath)
	if err != nil {
		t.Fatalf("reading the JSON map: %v", err)
	}
	var want tailcfg.DERPMap
	if err := json.Unmarshal(raw, &want); err != nil {
		t.Fatalf("decoding the JSON map: %v", err)
	}

	if out := os.Getenv("DECODED_OUT"); out != "" {
		b, _ := json.MarshalIndent(got, "", "  ")
		if err := os.WriteFile(out, b, 0o644); err != nil {
			t.Fatalf("writing %s: %v", out, err)
		}
	}

	if len(got.Regions) < 10 {
		t.Fatalf("the pinned map decodes to only %d regions", len(got.Regions))
	}
	nodes := 0
	for id, region := range got.Regions {
		if region == nil || region.RegionID != id || len(region.Nodes) == 0 {
			t.Fatalf("region %d decodes empty or with a wrong id", id)
		}
		for _, node := range region.Nodes {
			if node.HostName == "" || node.RegionID != id {
				t.Fatalf("a node of region %d decodes without a host name or with a wrong region", id)
			}
			nodes++
		}
	}

	if reflect.DeepEqual(got, &want) {
		t.Logf("the pinned map, read by headscale's loader, equals the JSON map: %d regions, %d nodes", len(got.Regions), nodes)
		return
	}

	ids := map[int]bool{}
	for id := range got.Regions {
		ids[id] = true
	}
	for id := range want.Regions {
		ids[id] = true
	}
	var sorted []int
	for id := range ids {
		sorted = append(sorted, id)
	}
	sort.Ints(sorted)
	for _, id := range sorted {
		g, w := got.Regions[id], want.Regions[id]
		switch {
		case g == nil:
			t.Errorf("region %d is only in the JSON map", id)
		case w == nil:
			t.Errorf("region %d is only in the pinned map", id)
		case !reflect.DeepEqual(g, w):
			gb, _ := json.Marshal(g)
			wb, _ := json.Marshal(w)
			t.Errorf("region %d differs\n pinned: %s\n   json: %s", id, gb, wb)
		}
	}
	gotRest, wantRest := *got, want
	gotRest.Regions, wantRest.Regions = nil, nil
	if !reflect.DeepEqual(gotRest, wantRest) {
		t.Errorf("top-level fields differ: pinned %+v, json %+v", gotRest, wantRest)
	}
	t.Fatal("the pinned map does not equal the JSON map")
}
