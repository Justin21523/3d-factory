#!/usr/bin/env python3
"""P3-7-Fresh5Themes-FullCompliance: 5 Brand-New RPG Themes (100 Fresh Assets),
5 Distinct Spatial Topologies, W1-W9 Hard Gates, and Full Ecosystem Audit.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.asset_rag import index_published_assets, search_3d_assets
from src.asset_factory.dag_orchestrator import DEFAULT_ARTIFACTS_ROOT
from src.asset_factory.generators.dispatcher import free_comfy_vram
from src.asset_factory.kit_generator import run_theme_kit_batch
from src.asset_factory.physics_variants import generate_destructible_pair
from src.world_factory.world_qc_runner import verify_cross_world_divergence
from src.world_factory.world_theme_compiler import WorldThemeSpec, compile_themed_world

PUBLISHED_ROOT = os.path.join(REPO_ROOT, "artifacts", "published")
STAGING_ROOT = os.path.join(REPO_ROOT, "artifacts", "staging")
WORLDS_ROOT = os.path.join(REPO_ROOT, "artifacts", "worlds")
MEGA_DIR = os.path.join(REPO_ROOT, "artifacts", "verification_v24_mega")
UNITY_BIN = os.environ.get("UNITY_BIN", "/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity")


def build_five_theme_specs() -> list[dict[str, Any]]:
    """Return 5 brand-new RPG themes (zero overlap with P3-6), each with 20 dedicated assets (100 total)."""
    return [
        {
            "world_id": "clockwork_steampunk_port_01",
            "theme_name": "Brassgear Steampunk Harbor",
            "layout_archetype": "tiered_harbor_promenade",
            "prompt": "Stylized Victorian steampunk harbor port with brass clocktower, copper steam pipes, airship docks, and warm golden sunset light",
            "seed": 201,
            "terrain_profile": {"base_noise": 0.15, "harbor_step": True},
            "water_plane": {"enabled": True, "y": -0.45, "size_m": 260, "color_hex": "#1d4e6b", "roughness": 0.14, "opacity": 0.86},
            "theme_visuals": {
                "sky_top_hex": "#3b6b9c", "sky_mid_hex": "#d9a773", "sky_horizon_hex": "#fde6ba",
                "fog_hex": "#e8c8a2", "fog_density": 0.0026,
                "sun_hex": "#ffd9a0", "sun_energy": 1.9, "hemi_sky_hex": "#c8dcf0", "hemi_ground_hex": "#5a4d3c", "hemi_energy": 1.35, "fill_hex": "#fde68a", "fill_energy": 0.65,
                "ground_base_hex": "#766957", "ground_speckle_a": "#8f7e68", "ground_speckle_b": "#5d5244",
                "accent_dot_a": "#f59e0b", "accent_dot_b": "#fbbf24",
                "road_base_hex": "#9b8c78", "road_curb_hex": "#5f5244", "trail_hex": "#85735c", "road_style": "cobblestone",
            },
            "theme_dialogues": {
                "guardian_name": "Chief Engineer Barnaby",
                "guardian_dialogue": "Welcome to Brassgear Harbor! Inspect the Clocktower on the upper quay.",
                "vendor_name": "Tinkerer Pippa",
                "vendor_dialogue": "Press [1], [2], [3] to swap your wrench, gaslight, or tesla wand!",
                "ranger_name": "Airship Mate Vance",
                "ranger_dialogue": "The brass drydock vault lies past the eastern iron arches.",
                "keeper_name": "Chronometer Master",
                "keeper_dialogue": "Smash the oil drums on the west pier for the Master Gear Key!",
                "relic_name": "Clockwork Vault Chest",
            },
            "assets": {
                "hero_player": "steam_clockwork_automaton",
                "hero_npc": "steam_aviator_captain",
                "landmark_tower": "steam_brass_clocktower",
                "cottage": "steam_victorian_workshop",
                "stall": "steam_gear_bazaar_stall",
                "fountain": "steam_copper_boiler_fountain",
                "lamp": "steam_brass_gaslight_post",
                "arch": "steam_riveted_iron_arch",
                "tree_primary": "steam_brass_pine_topiary",
                "tree_secondary": "steam_copper_pipe_elm",
                "fence": "steam_wrought_iron_railing",
                "boulder": "steam_coal_slag_rock",
                "barrel": "steam_brass_oil_drum",
                "table": "steam_drafting_gear_table",
                "shelf": "steam_pressure_gauge_rack",
                "chest": "steam_riveted_brass_chest",
                "signpost": "steam_clockwork_direction_post",
                "tool_1": "steam_brass_pipe_wrench",
                "tool_2": "steam_copper_gas_lantern",
                "tool_3": "steam_tesla_coil_wand",
            },
            "prompts": {
                "hero_player": "cute chibi brass clockwork automaton robot adventurer with goggles and leather satchel, stylized RPG 3D character, A-pose",
                "hero_npc": "stylized steampunk airship captain in brown leather trenchcoat and brass goggles, RPG 3D hero character, A-pose",
                "landmark_tower": "tall Victorian steampunk brick and brass clocktower with giant glowing clock face and copper gears, stylized RPG 3D building",
                "cottage": "stylized Victorian steampunk workshop cottage with copper chimney pipes and arched windows, RPG 3D building",
                "stall": "steampunk open-air gear merchant stall with striped awning and brass cogs, stylized RPG 3D building",
                "fountain": "ornate copper and brass steampunk boiler fountain with pressure pipes and water basin, stylized RPG 3D prop",
                "lamp": "tall Victorian wrought-iron and brass gaslight street lamp with warm amber glass, stylized RPG 3D prop",
                "arch": "grand riveted dark iron and brass steampunk harbor bridge archway with cogs, stylized RPG 3D modular architecture",
                "tree_primary": "stylized chunky cozy RPG cypress pine tree with thick trunk and solid rounded layered green foliage mass, isolated single object",
                "tree_secondary": "stylized chunky cozy RPG autumn bronze-leaf elm tree with thick trunk and solid rounded foliage crown, isolated single object",
                "fence": "ornate Victorian wrought-iron harbor railing fence with brass finials, stylized RPG 3D prop",
                "boulder": "dark slate harbor breakwater rock boulder with barnacles, stylized RPG 3D prop",
                "barrel": "riveted brass and oak steampunk oil drum barrel with copper bands, stylized RPG 3D prop",
                "table": "sturdy oak engineer drafting table with brass gears and blueprint scroll, stylized RPG 3D prop",
                "shelf": "tall steampunk iron rack with brass pressure gauges and glass vials, stylized RPG 3D prop",
                "chest": "heavy riveted brass and mahogany steampunk treasure chest with gear lock, stylized RPG 3D prop",
                "signpost": "brass and iron harbor signpost with riveted direction plates, stylized RPG 3D prop",
                "tool_1": "stylized heavy brass steampunk pipe wrench weapon with copper gear, RPG 3D prop",
                "tool_2": "handheld brass miner gaslight lantern with glowing amber glass core, RPG 3D prop",
                "tool_3": "steampunk copper tesla coil wand staff with glowing blue arc rings, RPG 3D wand",
            },
        },
        {
            "world_id": "elven_bioluminescent_grove_01",
            "theme_name": "Lumina Elven Canopy Grove",
            "layout_archetype": "spiral_canopy_terraces",
            "prompt": "Stylized magical elven forest sanctuary with bioluminescent willow trees, crystal moonspire, glowing teal-violet flora, and serene twilight",
            "seed": 202,
            "terrain_profile": {"base_noise": 0.25},
            "water_plane": {"enabled": True, "y": -0.50, "size_m": 260, "color_hex": "#164e63", "emissive_hex": "#06b6d4", "emissive_intensity": 0.28, "opacity": 0.80},
            "theme_visuals": {
                "sky_top_hex": "#172554", "sky_mid_hex": "#312e81", "sky_horizon_hex": "#67e8f9",
                "fog_hex": "#2e3668", "fog_density": 0.0028,
                "sun_hex": "#cffafe", "sun_energy": 1.6, "hemi_sky_hex": "#67e8f9", "hemi_ground_hex": "#1e3a3a", "hemi_energy": 1.45, "fill_hex": "#c084fc", "fill_energy": 0.75,
                "ground_base_hex": "#275d4f", "ground_speckle_a": "#34806c", "ground_speckle_b": "#1c453b",
                "accent_dot_a": "#22d3ee", "accent_dot_b": "#e879f9",
                "road_base_hex": "#648a8e", "road_curb_hex": "#3d5e66", "trail_hex": "#4a7375", "road_style": "cobblestone",
            },
            "theme_dialogues": {
                "guardian_name": "Warden Sylphie",
                "guardian_dialogue": "Welcome to Lumina Grove! Follow the spiral terraces up to the Moonspire.",
                "vendor_name": "Herbalist Lyra",
                "vendor_dialogue": "Press [1], [2], [3] to equip your moonblade, spore-orb, or starlight staff!",
                "ranger_name": "Canopy Scout Faelan",
                "ranger_dialogue": "The Moonstone Relic waits inside the eastern crystal arches.",
                "keeper_name": "Elder Aethel",
                "keeper_dialogue": "Break the glowing spore urns on the west terrace for the Moon Key!",
                "relic_name": "Moonstone Sanctum Chest",
            },
            "assets": {
                "hero_player": "elven_chibi_sylph_ranger",
                "hero_npc": "elven_moon_paladin_guard",
                "landmark_tower": "elven_living_moonspire",
                "cottage": "elven_petal_treehouse",
                "stall": "elven_alchemist_canopy_stall",
                "fountain": "elven_moonwell_lotus_fountain",
                "lamp": "elven_glowing_vine_lantern",
                "arch": "elven_silver_leaf_arch",
                "tree_primary": "elven_glow_willow_tree",
                "tree_secondary": "elven_biolum_fern_tree",
                "fence": "elven_curved_wood_balustrade",
                "boulder": "elven_luminous_crystal_rock",
                "barrel": "elven_glowing_spore_urn",
                "table": "elven_carved_moonwood_table",
                "shelf": "elven_crystal_potion_rack",
                "chest": "elven_silver_leaf_chest",
                "signpost": "elven_glowing_rune_waystone",
                "tool_1": "elven_crescent_moonblade",
                "tool_2": "elven_fairy_spore_lantern",
                "tool_3": "elven_starlight_lotus_staff",
            },
            "prompts": {
                "hero_player": "cute chibi elven sylph ranger girl with pointed ears, emerald cloak and flower crown, stylized RPG 3D character, A-pose",
                "hero_npc": "noble elven moon paladin guardian in silver-teal leaf armor, stylized RPG 3D hero character, A-pose",
                "landmark_tower": "tall spiral white-wood elven moonspire tower wrapped in glowing cyan vines and crescent moon crest, stylized RPG 3D building",
                "cottage": "organic curved elven treehouse cottage with glowing teal leaf roof and arched doorway, stylized RPG 3D building",
                "stall": "elven open-air herbalist pavilion stall with draped silk canopy and glowing potion jars, stylized RPG 3D building",
                "fountain": "carved white stone elven moonwell fountain with glowing cyan water and lotus petals, stylized RPG 3D prop",
                "lamp": "curved silver-wood elven lantern post holding a hanging glowing cyan crystal flower, stylized RPG 3D prop",
                "arch": "graceful intertwined silver branch elven archway inlaid with glowing blue runes, stylized RPG 3D modular architecture",
                "tree_primary": "stylized chunky cozy RPG weeping willow tree with thick trunk and solid rounded glowing cyan foliage crown, isolated single object",
                "tree_secondary": "lush giant bioluminescent teal and violet fantasy canopy tree, stylized RPG 3D tree",
                "fence": "curved silver-wood elven garden railing with carved leaf motifs, stylized RPG 3D prop",
                "boulder": "moss-covered forest boulder embedded with glowing cyan-violet moon crystals, stylized RPG 3D prop",
                "barrel": "ornate carved wooden elven storage urn with glowing teal rune bands, stylized RPG 3D prop",
                "table": "elegant curved white moonwood table with glowing crystal vials, stylized RPG 3D prop",
                "shelf": "tall carved elven wooden shelf filled with luminous potion bottles, stylized RPG 3D prop",
                "chest": "ornate silver and emerald elven treasure chest with glowing moonstone clasp, stylized RPG 3D prop",
                "signpost": "carved ancient elven stone waystone pillar with glowing teal directional runes, stylized RPG 3D prop",
                "tool_1": "graceful curved silver and glowing cyan elven crescent sword, stylized RPG 3D weapon",
                "tool_2": "handheld silver filigree lantern holding a glowing teal fairy orb, stylized RPG 3D prop",
                "tool_3": "slender white-wood elven staff topped with glowing lotus crystal, stylized RPG 3D wand",
            },
        },
        {
            "world_id": "volcanic_obsidian_forge_01",
            "theme_name": "Obsidian Dragonforge Citadel",
            "layout_archetype": "canyon_lava_citadel",
            "prompt": "Stylized volcanic obsidian fortress citadel over glowing molten lava canyon with iron anvil smithies, dragon forge spire, and fiery ember glow",
            "seed": 203,
            "terrain_profile": {"base_noise": 0.20},
            "water_plane": {"enabled": True, "y": -0.58, "size_m": 260, "color_hex": "#dc2626", "emissive_hex": "#f97316", "emissive_intensity": 0.85, "roughness": 0.35, "opacity": 0.96},
            "theme_visuals": {
                "sky_top_hex": "#271722", "sky_mid_hex": "#7c2d12", "sky_horizon_hex": "#fb923c",
                "fog_hex": "#4a1f16", "fog_density": 0.0028,
                "sun_hex": "#fed7aa", "sun_energy": 1.85, "hemi_sky_hex": "#fdba74", "hemi_ground_hex": "#3b1d19", "hemi_energy": 1.35, "fill_hex": "#fb923c", "fill_energy": 0.75,
                "ground_base_hex": "#3f383a", "ground_speckle_a": "#574c4f", "ground_speckle_b": "#2a2426",
                "accent_dot_a": "#f97316", "accent_dot_b": "#ef4444",
                "road_base_hex": "#52494c", "road_curb_hex": "#2d2628", "trail_hex": "#6b4739", "road_style": "cobblestone",
            },
            "theme_dialogues": {
                "guardian_name": "Forgemaster Ignis",
                "guardian_dialogue": "Stand tall in Dragonforge Citadel! Cross the basalt causeway to the Dragon Spire.",
                "vendor_name": "Armorer Ember",
                "vendor_dialogue": "Press [1], [2], [3] to wield your obsidian axe, magma lamp, or ember staff!",
                "ranger_name": "Caldera Warden Kael",
                "ranger_dialogue": "The Dragon Vault sits beyond the eastern basalt arches.",
                "keeper_name": "Pyromancer Tor",
                "keeper_dialogue": "Smash the iron slag kegs on the west ridge for the Forge Master Key!",
                "relic_name": "Dragonforge Vault Chest",
            },
            "assets": {
                "hero_player": "forge_chibi_drake_smith",
                "hero_npc": "forge_obsidian_knight",
                "landmark_tower": "forge_dragon_anvil_citadel",
                "cottage": "forge_basalt_smithy_hall",
                "stall": "forge_weaponsmith_pavilion",
                "fountain": "forge_molten_brazier_fountain",
                "lamp": "forge_iron_ember_torch",
                "arch": "forge_obsidian_spike_arch",
                "tree_primary": "forge_charred_ironwood_tree",
                "tree_secondary": "forge_ember_ash_tree",
                "fence": "forge_spiked_iron_barricade",
                "boulder": "forge_magma_veined_basalt",
                "barrel": "forge_iron_slag_keg",
                "table": "forge_heavy_anvil_workbench",
                "shelf": "forge_molten_weapon_rack",
                "chest": "forge_obsidian_dragon_chest",
                "signpost": "forge_iron_runic_totem",
                "tool_1": "forge_obsidian_war_axe",
                "tool_2": "forge_iron_magma_lantern",
                "tool_3": "forge_ember_dragon_staff",
            },
            "prompts": {
                "hero_player": "cute chibi dragonkin blacksmith apprentice with small horns, leather apron and goggles, stylized RPG 3D character, A-pose",
                "hero_npc": "heavy obsidian and glowing orange-rune knight sentinel warrior, stylized RPG 3D hero character, A-pose",
                "landmark_tower": "massive dark basalt and iron dragonforge citadel tower with glowing orange furnace vents, stylized RPG 3D building",
                "cottage": "sturdy dark basalt blacksmith smithy hall with iron chimney and glowing forge window, stylized RPG 3D building",
                "stall": "volcanic iron weaponsmith market stall with dark leather canopy and anvil display, stylized RPG 3D building",
                "fountain": "octagonal dark basalt basin fountain with glowing molten orange ember core, stylized RPG 3D prop",
                "lamp": "tall forged dark iron brazier torch post with glowing orange flame crystal, stylized RPG 3D prop",
                "arch": "imposing dark obsidian and iron fortress archway with glowing orange runes, stylized RPG 3D modular architecture",
                "tree_primary": "stylized chunky cozy RPG dark ironwood tree with thick trunk and solid rounded fiery orange foliage crown, isolated single object",
                "tree_secondary": "stylized chunky cozy RPG volcanic ash tree with thick trunk and solid rounded crimson-amber foliage crown, isolated single object",
                "fence": "heavy dark forged iron spike barricade fence with chain links, stylized RPG 3D prop",
                "boulder": "jagged dark basalt rock boulder with glowing molten orange lava cracks, stylized RPG 3D prop",
                "barrel": "heavy banded dark iron forge slag keg barrel with rivets, stylized RPG 3D prop",
                "table": "thick dark iron and oak blacksmith workbench with hammer and tongs, stylized RPG 3D prop",
                "shelf": "sturdy dark iron blacksmith weapon and ingot storage rack, stylized RPG 3D prop",
                "chest": "heavy dark obsidian and gold-trimmed dragon treasure chest with glowing ember gem, stylized RPG 3D prop",
                "signpost": "carved dark basalt totem pillar with glowing orange directional runes, stylized RPG 3D prop",
                "tool_1": "stylized dark obsidian battle axe with glowing orange molten edge, RPG 3D weapon",
                "tool_2": "handheld dark iron cage lantern with glowing orange magma ember core, RPG 3D prop",
                "tool_3": "forged dark iron staff topped with glowing fire ruby crystal, RPG 3D wand",
            },
        },
        {
            "world_id": "coral_atlantis_lagoon_01",
            "theme_name": "Coral Atlantis Lagoon",
            "layout_archetype": "archipelago_causeway_lagoon",
            "prompt": "Stylized sunlit Atlantis island archipelago with white pearl villas, trident spire, giant branching coral reefs, and turquoise crystal lagoon",
            "seed": 204,
            "terrain_profile": {"base_noise": 0.14},
            "water_plane": {"enabled": True, "y": -0.42, "size_m": 260, "color_hex": "#06b6d4", "emissive_hex": "#0891b2", "emissive_intensity": 0.16, "roughness": 0.10, "opacity": 0.78},
            "theme_visuals": {
                "sky_top_hex": "#0284c7", "sky_mid_hex": "#7dd3fc", "sky_horizon_hex": "#e0f2fe",
                "fog_hex": "#bae6fd", "fog_density": 0.0022,
                "sun_hex": "#fffbeb", "sun_energy": 1.95, "hemi_sky_hex": "#bae6fd", "hemi_ground_hex": "#2dd4bf", "hemi_energy": 1.45, "fill_hex": "#67e8f9", "fill_energy": 0.70,
                "ground_base_hex": "#d6c59c", "ground_speckle_a": "#e6d8b3", "ground_speckle_b": "#c2af84",
                "accent_dot_a": "#38bdf8", "accent_dot_b": "#fb7185",
                "road_base_hex": "#e2e8f0", "road_curb_hex": "#94a3b8", "trail_hex": "#cbb88f", "road_style": "cobblestone",
            },
            "theme_dialogues": {
                "guardian_name": "Tideguard Marina",
                "guardian_dialogue": "Welcome to Coral Atlantis! Cross the causeways to the Trident Spire.",
                "vendor_name": "Pearl Diver Coralie",
                "vendor_dialogue": "Press [1], [2], [3] to swap your trident, pearl lamp, or conch wand!",
                "ranger_name": "Reef Scout Nerio",
                "ranger_dialogue": "The Sunken Relic Chest rests on the East Reef Island.",
                "keeper_name": "Oracle Thalassa",
                "keeper_dialogue": "Smash the amphorae on the West Pearl Isle for the Sea Key!",
                "relic_name": "Sunken Pearl Chest",
            },
            "assets": {
                "hero_player": "coral_chibi_triton_diver",
                "hero_npc": "coral_atlantean_guard",
                "landmark_tower": "coral_trident_pearl_spire",
                "cottage": "coral_white_shell_villa",
                "stall": "coral_pearl_bazaar_kiosk",
                "fountain": "coral_seashell_pearl_fountain",
                "lamp": "coral_biolum_pearl_post",
                "arch": "coral_atlantean_marble_arch",
                "tree_primary": "coral_giant_staghorn_tree",
                "tree_secondary": "coral_tropical_palm_tree",
                "fence": "coral_carved_shell_railing",
                "boulder": "coral_encrusted_reef_rock",
                "barrel": "coral_amphora_jar_barrel",
                "table": "coral_pearl_mosaic_table",
                "shelf": "coral_shell_relic_rack",
                "chest": "coral_golden_pearl_chest",
                "signpost": "coral_trident_marker_post",
                "tool_1": "coral_golden_trident_spear",
                "tool_2": "coral_glowing_pearl_lantern",
                "tool_3": "coral_conch_shell_scepter",
            },
            "prompts": {
                "hero_player": "cute chibi Atlantean ocean explorer kid with seashell crown and turquoise tunic, stylized RPG 3D character, A-pose",
                "hero_npc": "noble Atlantean reef guardian knight in white pearl and gold scale armor, stylized RPG 3D hero character, A-pose",
                "landmark_tower": "tall white marble and turquoise Atlantis trident spire tower with glowing giant pearl dome, stylized RPG 3D building",
                "cottage": "curved white limestone and turquoise domed Atlantean island villa house with shell motifs, stylized RPG 3D building",
                "stall": "sunny Atlantean pearl bazaar market stall with turquoise sail awning and coral bowls, stylized RPG 3D building",
                "fountain": "ornate white marble giant seashell fountain holding a glowing pearl orb, stylized RPG 3D prop",
                "lamp": "slender white coral-carved street lamp post holding a glowing turquoise pearl orb, stylized RPG 3D prop",
                "arch": "grand white marble Atlantean island archway inlaid with turquoise coral patterns, stylized RPG 3D modular architecture",
                "tree_primary": "vibrant pink-coral and teal branching staghorn coral reef cluster on solid stone base, stylized RPG 3D tree",
                "tree_secondary": "tall stylized tropical island palm tree with lush green fronds and curved trunk, RPG 3D tree",
                "fence": "carved white marble and seashell lagoon balustrade fence, stylized RPG 3D prop",
                "boulder": "weathered coastal reef rock boulder encrusted with colorful pink and orange coral, stylized RPG 3D prop",
                "barrel": "ornate terracotta and turquoise Atlantean amphora storage jar with rope net, stylized RPG 3D prop",
                "table": "circular white marble table with turquoise pearl mosaic top, stylized RPG 3D prop",
                "shelf": "carved white coral display rack holding glowing shells and bottles, stylized RPG 3D prop",
                "chest": "ornate gold and turquoise Atlantean treasure chest adorned with pearls, stylized RPG 3D prop",
                "signpost": "carved white limestone trident marker pillar with turquoise direction plaque, stylized RPG 3D prop",
                "tool_1": "ornate golden Atlantean trident spear weapon with glowing aqua gem, stylized RPG 3D weapon",
                "tool_2": "handheld brass and seashell lantern holding a glowing aqua pearl, stylized RPG 3D prop",
                "tool_3": "spiral conch shell magic scepter wand with glowing turquoise crystal, stylized RPG 3D wand",
            },
        },
        {
            "world_id": "witch_autumn_hollow_01",
            "theme_name": "Harvest Witch Autumn Hollow",
            "layout_archetype": "winding_hollow_village",
            "prompt": "Stylized cozy Halloween autumn witch village with crooked manor tower, glowing maple trees, pumpkin stalls, emerald cauldron, and golden twilight",
            "seed": 205,
            "terrain_profile": {"base_noise": 0.22},
            "water_plane": {"enabled": False},
            "theme_visuals": {
                "sky_top_hex": "#312e81", "sky_mid_hex": "#9d4edd", "sky_horizon_hex": "#fdba74",
                "fog_hex": "#4c3563", "fog_density": 0.0026,
                "sun_hex": "#fed7aa", "sun_energy": 1.75, "hemi_sky_hex": "#d8b4fe", "hemi_ground_hex": "#5c3d2e", "hemi_energy": 1.35, "fill_hex": "#f59e0b", "fill_energy": 0.65,
                "ground_base_hex": "#78583a", "ground_speckle_a": "#9a6c42", "ground_speckle_b": "#5e432b",
                "accent_dot_a": "#fb923c", "accent_dot_b": "#a855f7",
                "road_base_hex": "#8c7a6b", "road_curb_hex": "#54483f", "trail_hex": "#6b5341", "road_style": "cobblestone",
            },
            "theme_dialogues": {
                "guardian_name": "Scarecrow Constable",
                "guardian_dialogue": "Welcome to Autumn Hollow! Follow the winding lane to the Crooked Witch Manor.",
                "vendor_name": "Brewmaster Hazel",
                "vendor_dialogue": "Press [1], [2], [3] to swap your broom, jack-o-lantern, or crystal wand!",
                "ranger_name": "Owlery Scout Bram",
                "ranger_dialogue": "The Enchanted Coven Chest sits beyond the eastern pumpkin arches.",
                "keeper_name": "Matron Morgana",
                "keeper_dialogue": "Smash the potion barrels on the west lane for the Witch Key!",
                "relic_name": "Coven Grimoire Chest",
            },
            "assets": {
                "hero_player": "witch_chibi_apprentice",
                "hero_npc": "witch_pumpkin_scarecrow",
                "landmark_tower": "witch_crooked_manor_tower",
                "cottage": "witch_timber_apothecary",
                "stall": "witch_pumpkin_potion_stall",
                "fountain": "witch_bubbling_emerald_cauldron",
                "lamp": "witch_wrought_pumpkin_lamp",
                "arch": "witch_gnarled_stone_arch",
                "tree_primary": "witch_autumn_maple_tree",
                "tree_secondary": "witch_gnarled_birch_tree",
                "fence": "witch_crooked_wood_fence",
                "boulder": "witch_carved_moss_pumpkin_rock",
                "barrel": "witch_oak_potion_cask",
                "table": "witch_spellbook_oak_table",
                "shelf": "witch_alchemy_potion_shelf",
                "chest": "witch_purple_velvet_chest",
                "signpost": "witch_crooked_lantern_sign",
                "tool_1": "witch_carved_flying_broom",
                "tool_2": "witch_glowing_jack_lantern",
                "tool_3": "witch_amethyst_moon_wand",
            },
            "prompts": {
                "hero_player": "cute chibi witch apprentice girl in purple pointed hat and orange autumn cloak, stylized RPG 3D character, A-pose",
                "hero_npc": "friendly stylized pumpkin-head scarecrow guardian in patchwork coat, RPG 3D hero character, A-pose",
                "landmark_tower": "whimsical crooked gothic witch manor tower with purple shingled roof and glowing attic window, stylized RPG 3D building",
                "cottage": "cozy stylized witch apothecary timber cottage with crooked chimney and autumn vines, RPG 3D building",
                "stall": "cozy autumn harvest stall with purple striped awning, pumpkins and potion bottles, stylized RPG 3D building",
                "fountain": "large ornate cast-iron witch cauldron monument bubbling with glowing emerald green potion, stylized RPG 3D prop",
                "lamp": "crooked wrought-iron village street lamp post hanging a glowing carved jack-o-lantern, stylized RPG 3D prop",
                "arch": "mossy crooked stone archway entwined with autumn ivy and glowing purple runes, stylized RPG 3D modular architecture",
                "tree_primary": "lush stylized autumn maple tree with vibrant orange and crimson foliage, RPG 3D tree",
                "tree_secondary": "stylized chunky cozy RPG autumn birch tree with thick white trunk and solid rounded golden-yellow foliage crown, isolated single object",
                "fence": "cozy crooked wooden village picket fence with iron hinges, stylized RPG 3D prop",
                "boulder": "mossy forest boulder surrounded by bright orange harvest pumpkins, stylized RPG 3D prop",
                "barrel": "banded dark oak witch potion cask barrel with purple wax seal, stylized RPG 3D prop",
                "table": "carved dark oak spellbook table with candle and open grimoire, stylized RPG 3D prop",
                "shelf": "tall wooden witch apothecary shelf filled with colorful potion bottles, stylized RPG 3D prop",
                "chest": "ornate dark wood and purple-gold witch coven treasure chest, stylized RPG 3D prop",
                "signpost": "crooked wooden village signpost with hanging small lantern, stylized RPG 3D prop",
                "tool_1": "stylized carved wooden witch flying broomstick with purple ribbon, RPG 3D prop",
                "tool_2": "handheld glowing carved jack-o-lantern pumpkin lamp with iron handle, RPG 3D prop",
                "tool_3": "slender twisted wood witch wand topped with glowing purple amethyst crescent, RPG 3D wand",
            },
        },
    ]


def _relay_spellcast_cauldron() -> str | None:
    """Import a real Spellcast3D exported GLB into witch_bubbling_emerald_cauldron via :8790 relay."""
    sc_exports = "/mnt/c/ai_tools/spellcast3d/exports"
    os.makedirs(sc_exports, exist_ok=True)
    src_glb = None
    for fn in sorted(os.listdir(sc_exports)):
        if fn.lower().endswith(".glb") and os.path.getsize(os.path.join(sc_exports, fn)) > 8192:
            src_glb = fn
            break
    if not src_glb:
        return None
    try:
        payload = json.dumps({
            "filename": src_glb,
            "asset_id": "witch_bubbling_emerald_cauldron",
            "category": "prop",
            "profile": "personal_unrestricted",
            "target_tris": 15000,
            "mock_vlm": False,
        }).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:8790/api/spellcast/import",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        if res.get("ok") and res.get("status") == "PUBLISHED":
            return res.get("published_dir")
    except Exception:
        return None
    return None


def forge_all_five_themes(resume: bool = True) -> dict[str, Any]:
    """Phase 1: Forge 100 brand-new assets across 5 themes using Persistent Batch-Lease."""
    themes = build_five_theme_specs()
    phase1_report: dict[str, Any] = {"themes": {}, "total_published": 0, "total_assets": 0}
    for ts in themes:
        wid = ts["world_id"]
        items: list[dict[str, Any]] = []
        for role_key, aid in ts["assets"].items():
            cat = "hero" if role_key.startswith("hero") else ("modular" if role_key in ("landmark_tower", "cottage", "stall", "arch") else "prop")
            tris = 24000 if cat == "hero" else (18000 if cat == "modular" else 12000)
            items.append({
                "asset_id": aid,
                "category": cat,
                "profile": "personal_unrestricted",
                "prompt": ts["prompts"][role_key],
                "enable_rigging": (cat == "hero"),
                "target_tris": tris,
                "tex_size": 1024,
                "mesh_engine": "trellis32",
                "seed": ts["seed"] + len(items) * 3 + 3313,
            })

        if wid == "witch_autumn_hollow_01":
            cauldron_pub = os.path.join(PUBLISHED_ROOT, "prop", "witch_bubbling_emerald_cauldron", "asset_master.glb")
            if not (resume and os.path.isfile(cauldron_pub)):
                _relay_spellcast_cauldron()

        kit_manifest = {
            "kit_name": f"{wid}_kit",
            "theme": ts["theme_name"],
            "profile": "personal_unrestricted",
            "items": items,
        }
        rep = run_theme_kit_batch(kit_manifest, dry_run=False, mock_vlm=False, artifacts_root=DEFAULT_ARTIFACTS_ROOT)

        barrel_id = ts["assets"]["barrel"]
        barrel_dir = os.path.join(PUBLISHED_ROOT, "prop", barrel_id)
        barrel_glb = os.path.join(barrel_dir, "asset_master.glb")
        frac_glb = os.path.join(barrel_dir, "destructible", "fractured.glb")
        if os.path.isfile(barrel_glb) and not os.path.isfile(frac_glb):
            try:
                generate_destructible_pair(barrel_glb, os.path.join(barrel_dir, "destructible"), pieces=8)
            except Exception:
                pass

        phase1_report["themes"][wid] = {
            "published_count": rep.get("published_count", 0),
            "item_count": rep.get("item_count", 0),
            "pipeline_telemetry_path": rep.get("pipeline_telemetry_path"),
        }
        phase1_report["total_published"] += int(rep.get("published_count", 0))
        phase1_report["total_assets"] += int(rep.get("item_count", 0))

    rag_res = index_published_assets(PUBLISHED_ROOT)
    phase1_report["rag_indexed_count"] = rag_res.get("indexed_count", 0)
    return phase1_report


def build_all_five_worlds(resume: bool = True) -> dict[str, Any]:
    """Phase 2: Compile 5 distinct-topology RPG worlds + W1-W9 + 300-frame 25s 1080p."""
    themes = build_five_theme_specs()
    results: dict[str, Any] = {}
    for ts in themes:
        wid = ts["world_id"]
        cert_path = os.path.join(WORLDS_ROOT, wid, "world_gate_certificate.json")
        if resume and os.path.isfile(cert_path):
            with open(cert_path, "r", encoding="utf-8") as f:
                c = json.load(f)
            if c.get("passed") and any(g["id"] == "W9" and g["passed"] for g in c.get("gates", [])):
                results[wid] = {
                    "ok": True, "world_id": wid, "cached": True,
                    "world_dir": os.path.join(WORLDS_ROOT, wid),
                    "certificate_path": cert_path, "gates": c["gates"],
                    "walkthrough_mp4": c["w6"].get("walkthrough_mp4"),
                }
                continue
        spec = WorldThemeSpec(
            world_id=wid,
            theme_name=ts["theme_name"],
            prompt=ts["prompt"],
            assets=ts["assets"],
            theme_visuals=ts["theme_visuals"],
            layout_archetype=ts["layout_archetype"],
            terrain_profile=ts.get("terrain_profile", {}),
            water_plane=ts.get("water_plane", {}),
            theme_dialogues=ts.get("theme_dialogues", {}),
            seed=ts["seed"],
        )
        res = compile_themed_world(
            spec, published_root=PUBLISHED_ROOT, worlds_root=WORLDS_ROOT,
            record_video=True, use_vlm=True, frames_count=300,
        )
        results[wid] = res
        if os.path.isdir(STAGING_ROOT):
            shutil.rmtree(STAGING_ROOT, ignore_errors=True)
            os.makedirs(STAGING_ROOT, exist_ok=True)
    return results


def _spot_check_unity_worlds(world_ids: list[str]) -> list[dict[str, Any]]:
    """Run real Unity 6 -batchmode import verification on selected worlds."""
    out: list[dict[str, Any]] = []
    if not os.path.isfile(UNITY_BIN):
        return [{"world_id": wid, "ok": False, "error": f"Unity binary not found: {UNITY_BIN}"} for wid in world_ids]
    for wid in world_ids:
        u_dir = os.path.join(WORLDS_ROOT, wid, "unity_export")
        proj_dir = os.path.join("/tmp", f"unity_p37_{wid}")
        shutil.rmtree(proj_dir, ignore_errors=True)
        os.makedirs(os.path.join(proj_dir, "Assets", "Editor"), exist_ok=True)
        imp = os.path.join(u_dir, "CrossEngineGlbImporter.cs")
        if os.path.isfile(imp):
            shutil.copy2(imp, os.path.join(proj_dir, "Assets", "Editor", "CrossEngineGlbImporter.cs"))
        log_path = os.path.join(proj_dir, "unity_batch.log")
        proc = subprocess.run(
            [UNITY_BIN, "-batchmode", "-nographics", "-quit", "-projectPath", proj_dir, "-logFile", log_path],
            capture_output=True, text=True, timeout=180,
        )
        cs_errors = 0
        if os.path.isfile(log_path):
            with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                cs_errors = sum(1 for ln in lf if "error CS" in ln)
        out.append({"world_id": wid, "rc": proc.returncode, "cs_errors": cs_errors, "ok": proc.returncode == 0 and cs_errors == 0})
        shutil.rmtree(proj_dir, ignore_errors=True)
    return out


def verify_full_ecosystem(phase1: dict[str, Any], phase2: dict[str, Any]) -> dict[str, Any]:
    """Phase 3: Verify Web App, Discord Bot, FastMCP/Hermes, bilingual RAG, divergence, and Unity 6."""
    eco: dict[str, Any] = {}

    p_surf = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "scripts", "verify_tool_call_surfaces.py")], capture_output=True, text=True, timeout=60)
    eco["tool_surfaces_rc"] = p_surf.returncode
    eco["tool_surfaces_ok"] = (p_surf.returncode == 0)

    bot_py = os.path.join(REPO_ROOT, ".venv-bot", "bin", "python")
    if os.path.isfile(bot_py):
        p_bot = subprocess.run(
            [bot_py, "-c", "from src.discord_bot.bot import build_discord_bot; c = build_discord_bot(); print('BOT_BUILD_OK', type(c).__name__)"],
            env={**os.environ, "DISCORD_ALLOWED_USER_IDS": "123456789"},
            capture_output=True, text=True, timeout=30,
        )
        eco["discord_bot_ok"] = ("BOT_BUILD_OK" in p_bot.stdout)
    else:
        eco["discord_bot_ok"] = False

    queries = ["齒輪鐘樓", "發光精靈樹", "黑曜石熔爐", "珊瑚三叉戟", "女巫大鍋"]
    rag_hits = {}
    for q in queries:
        res = search_3d_assets(q, top_k=3)
        rag_hits[q] = [h.get("asset_id") for h in res.get("hits", [])]
    eco["rag_bilingual_hits"] = rag_hits
    eco["rag_all_hit"] = all(len(v) > 0 for v in rag_hits.values())

    try:
        with urllib.request.urlopen("http://127.0.0.1:8790/api/health", timeout=5) as r:
            eco["webapp_8790_ok"] = (r.status == 200)
    except Exception:
        eco["webapp_8790_ok"] = False

    wdirs = [os.path.join(WORLDS_ROOT, ts["world_id"]) for ts in build_five_theme_specs()]
    eco["cross_world_divergence"] = verify_cross_world_divergence(wdirs, min_mean_dist_m=4.0)
    eco["unity_spot_check"] = _spot_check_unity_worlds(["clockwork_steampunk_port_01", "volcanic_obsidian_forge_01"])
    eco["phase1_summary"] = phase1
    eco["phase2_summary"] = {k: {"passed": v.get("ok"), "walkthrough_mp4": v.get("walkthrough_mp4")} for k, v in phase2.items()}
    return eco


def build_mega_dashboard(phase1: dict[str, Any], phase2: dict[str, Any], eco: dict[str, Any]) -> str:
    os.makedirs(MEGA_DIR, exist_ok=True)
    html_path = os.path.join(MEGA_DIR, "index.html")
    world_cards = []
    for wid, w in phase2.items():
        mp4_rel = f"../worlds/{wid}/witness/walkthrough_threejs.mp4"
        app_rel = f"../worlds/{wid}/threejs_app/index.html"
        gates_html = "".join(
            f"<span style='display:inline-block;margin:2px 4px;padding:2px 7px;border-radius:4px;font-size:12px;background:{'#14532d' if g['passed'] else '#7f1d1d'};color:#fff'>{g['id']}: {'PASS' if g['passed'] else 'FAIL'}</span>"
            for g in (w.get("gates") or [])
        )
        world_cards.append(f"""
        <div class="card">
          <h3>{wid} — <span style="color:{'#4ade80' if w.get('ok') else '#f87171'}">{'ALL W1-W9 PASSED' if w.get('ok') else 'CHECK NEEDED'}</span></h3>
          <video controls autoplay loop muted playsinline style="width:100%;max-width:720px;border-radius:8px"><source src="{mp4_rel}" type="video/mp4"></video>
          <div style="margin:8px 0">{gates_html}</div>
          <a href="{app_rel}" style="color:#38bdf8">開啟 Three.js 互動試玩 ↗</a>
        </div>""")

    div_ok = (eco.get("cross_world_divergence") or {}).get("ok")
    unity_ok = all(u.get("ok") for u in (eco.get("unity_spot_check") or []))
    html = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <title>Spoke B v2.4 Mega Acceptance — 5 Fresh Topologies & 100+ Assets</title>
  <style>
    body {{ font-family: system-ui, sans-serif; background: #0b1120; color: #e2e8f0; margin: 0; padding: 28px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 20px; margin-bottom: 20px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 18px; }}
    code {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <h1>Spoke B v2.4 全合規總驗收中心（5 大全新拓撲世界 × 100 件專屬資產）</h1>
  <div class="card">
    <h2>全生態總覽</h2>
    <p><b>Phase 1 資產入庫：</b><code>{phase1.get('total_published')}/{phase1.get('total_assets')}</code> Published | <b>LanceDB RAG 總庫：</b><code>{phase1.get('rag_indexed_count')}</code></p>
    <p><b>Web App (:8790)：</b><code>{eco.get('webapp_8790_ok')}</code> | <b>Discord Bot：</b><code>{eco.get('discord_bot_ok')}</code> | <b>FastMCP/Hermes：</b><code>{eco.get('tool_surfaces_ok')}</code> | <b>雙語 RAG 命中：</b><code>{eco.get('rag_all_hit')}</code></p>
    <p><b>跨世界拓撲差異度 (&gt;4.0m)：</b><code>{div_ok}</code> | <b>Unity 6 Batchmode 抽檢：</b><code>{unity_ok}</code></p>
  </div>
  <div class="grid">{''.join(world_cards)}</div>
</body>
</html>"""
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(MEGA_DIR, "mega_ecosystem_report.json"), "w", encoding="utf-8") as f:
        json.dump(eco, f, indent=2, ensure_ascii=False)
    return html_path


def main() -> int:
    ap = argparse.ArgumentParser(description="P3-7 Mega 5-World Acceptance Runner")
    ap.add_argument("--resume", action="store_true", default=True)
    ap.add_argument("--phase", choices=["all", "1", "2", "3"], default="all")
    args = ap.parse_args()

    t0 = time.monotonic()
    p1: dict[str, Any] = {}
    p2: dict[str, Any] = {}
    if args.phase in ("all", "1"):
        p1 = forge_all_five_themes(resume=args.resume)
    if args.phase in ("all", "2"):
        p2 = build_all_five_worlds(resume=args.resume)
    eco = verify_full_ecosystem(p1, p2)
    dash = build_mega_dashboard(p1, p2, eco)
    free_comfy_vram()
    print(json.dumps({"ok": True, "elapsed_s": round(time.monotonic() - t0, 2), "dashboard": dash, "phase1": p1, "worlds": {k: v.get("ok") for k, v in p2.items()}}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
