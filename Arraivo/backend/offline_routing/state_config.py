"""Authoritative configuration for all 28 Indian state offline road graph packages."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


THIS_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(THIS_DIR)
PROJECT_ROOT = os.path.dirname(BACKEND_DIR)
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
ZONES_DIR = os.path.join(DATA_DIR, "zones")
INDIA_FULL_PBF = os.path.join(DATA_DIR, "india-latest.osm.pbf")
BOUNDARIES_FILE = os.path.join(THIS_DIR, "data", "india_states_boundaries.json.gz")
DIST_DIR = os.path.join(THIS_DIR, "dist")
STATES_DIST_DIR = os.path.join(DIST_DIR, "states")

REQUIRED_STATE_IDS: Tuple[str, ...] = (
    "andhra_pradesh",
    "arunachal_pradesh",
    "assam",
    "bihar",
    "chhattisgarh",
    "goa",
    "gujarat",
    "haryana",
    "himachal_pradesh",
    "jharkhand",
    "karnataka",
    "kerala",
    "madhya_pradesh",
    "maharashtra",
    "manipur",
    "meghalaya",
    "mizoram",
    "nagaland",
    "odisha",
    "punjab",
    "rajasthan",
    "sikkim",
    "tamil_nadu",
    "telangana",
    "tripura",
    "uttar_pradesh",
    "uttarakhand",
    "west_bengal",
)


@dataclass(frozen=True)
class StatePackConfig:
    state_id: str
    state_name: str
    iso_code: str
    osm_relation_id: int
    zone_key: str
    primary_pbf_rel: str
    fallback_pbf_rel: str
    boundary_overlap_m: float = 600.0
    cell_size_deg: float = 0.008
    simplify_tolerance_m: float = 2.0
    default_download: bool = False
    absorb_ut_enclave_holes: bool = True

    @property
    def output_dir(self) -> str:
        return os.path.join(STATES_DIST_DIR, self.state_id)

    @property
    def output_rel_dir(self) -> str:
        return f"states/{self.state_id}"

    @property
    def roads_filename(self) -> str:
        return f"{self.state_id}_roads.bin"

    @property
    def spatial_filename(self) -> str:
        return f"{self.state_id}_spatial.bin"

    @property
    def metadata_filename(self) -> str:
        return "metadata.json"

    def resolve_source_pbfs(self) -> List[str]:
        """Resolve local PBF source file(s) without automatically triggering full downloads."""
        primary = os.path.join(DATA_DIR, self.primary_pbf_rel)
        if os.path.isfile(primary):
            return [primary]
        fallback = os.path.join(DATA_DIR, self.fallback_pbf_rel)
        if os.path.isfile(fallback):
            return [fallback]
        if os.path.isfile(INDIA_FULL_PBF):
            return [INDIA_FULL_PBF]
        raise FileNotFoundError(
            f"Missing PBF source for state '{self.state_id}': checked {primary} and {fallback}"
        )

    def to_dict(self) -> Dict:
        return {
            "state_id": self.state_id,
            "state_name": self.state_name,
            "iso_code": self.iso_code,
            "osm_relation_id": self.osm_relation_id,
            "zone_key": self.zone_key,
            "source_pbf": self.primary_pbf_rel,
            "fallback_pbf": self.fallback_pbf_rel,
            "output_dir": self.output_rel_dir,
            "roads_filename": self.roads_filename,
            "spatial_filename": self.spatial_filename,
            "metadata_filename": self.metadata_filename,
            "boundary_overlap_m": self.boundary_overlap_m,
            "cell_size_deg": self.cell_size_deg,
            "default_download": self.default_download,
        }


# Zone-seam-aware mapping: states straddling Geofabrik zone clips use india-latest.osm.pbf
# directly (already present locally on disk) so border roads are never truncated at zone rectangles,
# whereas interior single-zone states scan the faster regional zone PBF first.
_SPEC_DEFS: List[StatePackConfig] = [
    StatePackConfig("andhra_pradesh", "Andhra Pradesh", "IN-AP", 2022095, "south", "zones/southern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("arunachal_pradesh", "Arunachal Pradesh", "IN-AR", 2027346, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("assam", "Assam", "IN-AS", 2025886, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("bihar", "Bihar", "IN-BR", 1958982, "east", "zones/eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("chhattisgarh", "Chhattisgarh", "IN-CG", 1972004, "central", "india-latest.osm.pbf", "zones/central-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("goa", "Goa", "IN-GA", 11251493, "west", "zones/western-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("gujarat", "Gujarat", "IN-GJ", 1949080, "west", "zones/western-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("haryana", "Haryana", "IN-HR", 1942601, "north", "zones/northern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("himachal_pradesh", "Himachal Pradesh", "IN-HP", 364186, "north", "zones/northern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("jharkhand", "Jharkhand", "IN-JH", 1960191, "east", "zones/eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("karnataka", "Karnataka", "IN-KA", 2019939, "south", "zones/southern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("kerala", "Kerala", "IN-KL", 2018151, "south", "zones/southern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("madhya_pradesh", "Madhya Pradesh", "IN-MP", 1950071, "central", "india-latest.osm.pbf", "zones/central-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("maharashtra", "Maharashtra", "IN-MH", 1950884, "west", "india-latest.osm.pbf", "zones/western-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("manipur", "Manipur", "IN-MN", 2027869, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("meghalaya", "Meghalaya", "IN-ML", 2027521, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("mizoram", "Mizoram", "IN-MZ", 2029046, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("nagaland", "Nagaland", "IN-NL", 2027973, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("odisha", "Odisha", "IN-OD", 1984022, "east", "india-latest.osm.pbf", "zones/eastern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("punjab", "Punjab", "IN-PB", 1942686, "north", "zones/northern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("rajasthan", "Rajasthan", "IN-RJ", 1942920, "north", "india-latest.osm.pbf", "zones/northern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("sikkim", "Sikkim", "IN-SK", 1791324, "east", "india-latest.osm.pbf", "zones/eastern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("tamil_nadu", "Tamil Nadu", "IN-TN", 96905, "south", "zones/southern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0, default_download=True),
    StatePackConfig("telangana", "Telangana", "IN-TS", 3250963, "south", "india-latest.osm.pbf", "zones/southern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("tripura", "Tripura", "IN-TR", 2026458, "north_east", "zones/north-eastern-zone-latest.osm.pbf", "india-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("uttar_pradesh", "Uttar Pradesh", "IN-UP", 1942587, "central", "india-latest.osm.pbf", "zones/central-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("uttarakhand", "Uttarakhand", "IN-UK", 9987086, "north", "india-latest.osm.pbf", "zones/northern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
    StatePackConfig("west_bengal", "West Bengal", "IN-WB", 1960177, "east", "india-latest.osm.pbf", "zones/eastern-zone-latest.osm.pbf", boundary_overlap_m=600.0),
]

STATES_CONFIG: Dict[str, StatePackConfig] = {cfg.state_id: cfg for cfg in _SPEC_DEFS}
ISO_TO_STATE_ID: Dict[str, str] = {cfg.iso_code: cfg.state_id for cfg in _SPEC_DEFS}

assert tuple(STATES_CONFIG.keys()) == REQUIRED_STATE_IDS, "State ID list mismatch"


def get_state_config(state_id: str) -> StatePackConfig:
    sid = state_id.strip().lower()
    if sid not in STATES_CONFIG:
        raise ValueError(f"Unknown Indian state ID '{state_id}'. Valid IDs: {list(REQUIRED_STATE_IDS)}")
    return STATES_CONFIG[sid]


REQUIRED_UT_IDS: Tuple[str, ...] = (
    "andaman_nicobar",
    "chandigarh",
    "dadra_nagar_haveli_daman_diu",
    "delhi",
    "jammu_kashmir",
    "ladakh",
    "lakshadweep",
    "puducherry",
)


@dataclass(frozen=True)
class UnionTerritoryConfig:
    ut_id: str
    ut_name: str
    iso_code: str
    osm_relation_id: int
    integration_strategy: str
    adjacent_states: Tuple[str, ...]
    primary_pbf_rel: str
    fallback_pbf_rel: str
    notes: str

    def to_dict(self) -> Dict:
        return {
            "ut_id": self.ut_id,
            "ut_name": self.ut_name,
            "iso_code": self.iso_code,
            "osm_relation_id": self.osm_relation_id,
            "integration_strategy": self.integration_strategy,
            "adjacent_states": list(self.adjacent_states),
            "source_pbf": self.primary_pbf_rel,
            "fallback_pbf": self.fallback_pbf_rel,
            "notes": self.notes,
        }


_UT_DEFS: List[UnionTerritoryConfig] = [
    UnionTerritoryConfig(
        "andaman_nicobar",
        "Andaman and Nicobar Islands",
        "IN-AN",
        2025855,
        "independent_island_ut_pack",
        (),
        "zones/southern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Island archipelago with no road connection to mainland states; distributed as an optional standalone UT pack.",
    ),
    UnionTerritoryConfig(
        "chandigarh",
        "Chandigarh",
        "IN-CH",
        1942809,
        "enclave_or_border_ut_pack",
        ("punjab", "haryana"),
        "zones/northern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Joint capital enclaved along Punjab-Haryana border; inland enclave holes absorbed into neighboring states and also available as an independent UT pack.",
    ),
    UnionTerritoryConfig(
        "dadra_nagar_haveli_daman_diu",
        "Dadra and Nagar Haveli and Daman and Diu",
        "IN-DH",
        1952530,
        "multi_enclave_with_host_states",
        ("gujarat", "maharashtra"),
        "india-latest.osm.pbf",
        "zones/western-zone-latest.osm.pbf",
        "Multiple enclaves inside Gujarat & Maharashtra; inland enclave holes absorbed into host state graphs plus standalone UT package metadata.",
    ),
    UnionTerritoryConfig(
        "delhi",
        "Delhi (NCT)",
        "IN-DL",
        1942586,
        "independent_mainland_ut_pack",
        ("haryana", "uttar_pradesh"),
        "india-latest.osm.pbf",
        "zones/northern-zone-latest.osm.pbf",
        "National Capital Territory bordering Haryana & Uttar Pradesh; planned standalone UT pack connected via shared OSM border nodes.",
    ),
    UnionTerritoryConfig(
        "jammu_kashmir",
        "Jammu and Kashmir",
        "IN-JK",
        1943188,
        "independent_mainland_ut_pack",
        ("himachal_pradesh", "punjab"),
        "zones/northern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Northern UT connected via highway corridors to Punjab, Himachal Pradesh, and Ladakh.",
    ),
    UnionTerritoryConfig(
        "ladakh",
        "Ladakh",
        "IN-LA",
        5515045,
        "independent_mainland_ut_pack",
        ("himachal_pradesh",),
        "zones/northern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Trans-Himalayan UT connected to Himachal Pradesh and Jammu and Kashmir.",
    ),
    UnionTerritoryConfig(
        "lakshadweep",
        "Lakshadweep",
        "IN-LD",
        2027460,
        "independent_island_ut_pack",
        (),
        "zones/southern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Arabian Sea island archipelago with no mainland road links; standalone optional island UT pack.",
    ),
    UnionTerritoryConfig(
        "puducherry",
        "Puducherry",
        "IN-PY",
        107001,
        "multi_enclave_with_host_states",
        ("tamil_nadu", "kerala", "andhra_pradesh"),
        "zones/southern-zone-latest.osm.pbf",
        "india-latest.osm.pbf",
        "Four disjoint enclaves (Pondicherry & Karaikal bordered/enclaved in Tamil Nadu, Mahe in Kerala, Yanam in Andhra Pradesh); inland enclaves absorbed cleanly into surrounding state packs while full UT polygon is tracked separately.",
    ),
]

UNION_TERRITORIES_CONFIG: Dict[str, UnionTerritoryConfig] = {u.ut_id: u for u in _UT_DEFS}
ISO_TO_UT_ID: Dict[str, str] = {u.iso_code: u.ut_id for u in _UT_DEFS}
assert tuple(UNION_TERRITORIES_CONFIG.keys()) == REQUIRED_UT_IDS, "UT ID list mismatch"
