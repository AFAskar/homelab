"""Shared TTRPG audio library indexer and classifier (zero external deps)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

_AUDIO_TAGS_CACHE: dict[str, list[Any]] | None = None
_LAYER_DECODE = {"m": "music", "a": "ambience", "s": "sfx"}

SANDBOX_LABELS: dict[str, str] = {
    "battle_skirmish": "Skirmish",
    "battle_orchestral_boss": "Orchestral Boss",
    "battle_choir_epic": "Choir / God Boss",
    "battle_gothic_boss": "Gothic Boss",
    "battle_electronic": "Electronic / Constructs",
    "battle_rock_metal": "Rock / Metal",
    "mood_tavern": "Tavern",
    "mood_overland_travel": "Overland & Village",
    "mood_east_asian": "East Asian",
    "mood_court_intrigue": "Royal Court Intrigue",
    "mood_mystery_spy": "Spy / Political Intrigue",
    "mood_speakeasy_swing": "Speakeasy (Big Band)",
    "mood_noir_sultry": "Brothel / Noir Lounge",
    "mood_feywild_arcane": "Feywild / Arcane Shop",
    "mood_calm_library": "Arcane Library / Rest",
    "mood_mechanus_synth": "Mechanus / Sci-Fi Synth",
    "mood_underdark_dungeon": "Underdark / Dungeon",
    "mood_gothic_sinister": "Gothic / Shadowfell",
    "mood_hell_horror": "Nine Hells / Cosmic Horror",
    "env_tavern": "Env: Tavern",
    "env_town_eu": "Env: Town (EU)",
    "env_town_me": "Env: Town (ME / Bazaar)",
    "env_town_asia": "Env: Town (Asia)",
    "env_desert": "Env: Desert",
    "env_forest": "Env: Forest",
    "env_campfire": "Env: Campfire & Hearth",
    "env_dungeon_cave": "Env: Dungeon / Cave",
    "env_sea_ship": "Env: Sea / Ship",
    "env_eerie_horror": "Env: Eerie / Horror",
    "wx_rain": "Weather: Rain",
    "wx_thunder_lightning": "Weather: Thunder & Lightning",
    "wx_snow_blizzard": "Weather: Snow / Blizzard",
    "wx_wind_storm": "Weather: Wind / Sandstorm / Storm",
    "sfx_combat_melee": "SFX: Combat Melee",
    "sfx_magic_spell": "SFX: Magic & Spells",
    "sfx_scare_intimidation": "SFX: Intimidation & Scares",
    "off_chiptune": "Off: Chiptune",
    "off_pop_hiphop_funk": "Off: Pop / Hip-Hop / Funk",
}


def _load_audio_tags() -> dict[str, list[Any]]:
    global _AUDIO_TAGS_CACHE
    if _AUDIO_TAGS_CACHE is not None:
        return _AUDIO_TAGS_CACHE
    here = Path(__file__).resolve().parent
    gz = here / "audio_tags.json.gz"
    raw_json = here / "audio_tags.json"
    try:
        if gz.is_file():
            with gzip.open(gz, "rt", encoding="utf-8") as f:
                _AUDIO_TAGS_CACHE = json.load(f)
        elif raw_json.is_file():
            with raw_json.open("r", encoding="utf-8") as f:
                _AUDIO_TAGS_CACHE = json.load(f)
        else:
            _AUDIO_TAGS_CACHE = {}
    except Exception:
        _AUDIO_TAGS_CACHE = {}
    return _AUDIO_TAGS_CACHE


def _setting_for_sandbox_cat(cat: str) -> str:
    if cat.startswith("off_"):
        return "off_genre"
    if cat in ("mood_noir_sultry", "mood_speakeasy_swing", "mood_mystery_spy", "mood_hell_horror", "mood_gothic_sinister", "battle_gothic_boss"):
        return "noir_coc"
    if cat.startswith(("env_", "wx_", "sfx_")) or cat in ("battle_electronic", "battle_rock_metal", "mood_mechanus_synth"):
        return "universal"
    return "fantasy"

AUDIO_EXTS = {".opus", ".mp3", ".flac", ".wav", ".ogg", ".m4a"}

AUDIOALCHEMY_MUSIC = {
    "Fantasy Music Pack Vol. 3": ("fantasy", "music", "fantasy_travel_adventure"),
    "Fantasy Music Pack Vol. 5": ("fantasy", "music", "fantasy_tavern_town"),
    "Magical Music Pack Vol. 1": ("fantasy", "music", "fantasy_weird_arcane"),
    "Nordic Music Pack Vol. 1": ("fantasy", "music", "fantasy_travel_adventure"),
    "Epic Music Pack Vol. 2": ("fantasy", "music", "fantasy_boss_epic"),
    "Ethereal Music Pack": ("fantasy", "music", "fantasy_weird_arcane"),
    "Orchestral Ambient Music Pack Vol. 1": ("universal", "ambience", "amb_dark_horror_drones"),
    "Orchestral Ambient Music Pack Vol. 2": ("fantasy", "music", "fantasy_rest_emotional"),
    "Classical Music Pack Vol. 2": ("universal", "music", "fantasy_tavern_town"),
    "Japanese Music Pack Vol. 2": ("fantasy", "music", "fantasy_travel_adventure"),
    "Western Music Pack Vol. 1": ("off_genre", "music", "off_genre_other"),
    "Rhythmic Music Pack Vol. 1": ("fantasy", "music", "fantasy_combat"),
    "Jazz Music Pack Vol. 2": ("noir_coc", "music", "noir_jazz_lounge"),
    "Spy Flick Music Pack": ("noir_coc", "music", "noir_mystery_investigation"),
    "Horror Music Pack Vol. 4": ("noir_coc", "music", "noir_horror_dread"),
    "Keys Music Pack Vol. 2": ("noir_coc", "music", "noir_piano_melancholy"),
    "Ambient Music Pack Vol. 6": ("noir_coc", "ambience", "amb_dark_horror_drones"),
    "Ambient Vol Music Pack 4": ("universal", "ambience", "amb_dark_horror_drones"),
    "Action Flick Music Pack": ("noir_coc", "music", "noir_action_chase"),
    "Synth Fantasy Music Pack Vol. 1": ("fantasy", "music", "fantasy_weird_arcane"),
    "Synth Fantasy Music Pack Vol. 2": ("fantasy", "music", "fantasy_weird_arcane"),
    "80s Music Pack Vol. 2": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Casual Music Pack Vol. 1": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Casual Music Pack Vol. 3": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Chiptune Music Pack Vol. 3": ("off_genre", "music", "off_genre_retro_chiptune"),
    "Chiptune Music Pack Vol. 4": ("off_genre", "music", "off_genre_retro_chiptune"),
    "Cyberpunk Sound FX Pack Vol. 1": ("off_genre", "sfx", "off_genre_scifi_cyber"),
    "Electronic Ambient Music Pack Vol. 1": ("off_genre", "ambience", "off_genre_scifi_cyber"),
    "Electronic Music Pack Vol. 4": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Funk Music Pack": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Heavy Electronic Music Pack Vol. 2": ("off_genre", "music", "off_genre_scifi_cyber"),
    "Hip Hop Music Pack Vol. 2": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Hip Hop Music Pack Vol. 3": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Industrial Music Pack Vol. 1": ("off_genre", "music", "off_genre_scifi_cyber"),
    "Lo-Fi Music Pack Vol. 2": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Orchestral Rock Music Pack Vol. 2": ("off_genre", "music", "off_genre_metal_rock"),
    "Synthpop Music Pack Vol. 1": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Wordless Expressions VO Pack": ("off_genre", "sfx", "off_genre_vo_comedy"),
}

AUDIOALCHEMY_SFX = {
    "Environmental Ambiences Sound FX Pack Vol. 1": ("universal", "ambience", "amb_nature_weather"),
    "Crowds Sound FX Pack": ("universal", "ambience", "amb_crowds_env"),
    "Fire Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_environment_fire_water_sea"),
    "Water Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_environment_fire_water_sea"),
    "Seafaring Sound FX Pack": ("fantasy", "sfx", "sfx_environment_fire_water_sea"),
    "Medieval Sound FX Pack Vol. 2": ("fantasy", "sfx", "sfx_medieval_world"),
    "Simple Magic Sound FX Pack Vol. 1": ("fantasy", "sfx", "sfx_magic_spells"),
    "Horror & Suspense Sound FX Pack Vol. 2": ("noir_coc", "sfx", "sfx_horror_suspense"),
    "Mutated Beings Sound FX Pack": ("universal", "sfx", "sfx_monsters_undead"),
    "Animals Sound FX Pack": ("universal", "sfx", "sfx_creatures_animals"),
    "Friendly Creatures Sound FX Pack": ("fantasy", "sfx", "sfx_creatures_animals"),
    "Microscale; Bugs Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_creatures_animals"),
    "Destruction Sound FX Pack": ("universal", "sfx", "sfx_combat_weapons"),
    "Combos Crits and Fails Sound FX Pack": ("fantasy", "sfx", "sfx_combat_weapons"),
    "Motion and Impacts Sound FX Pack Vol. 2": ("universal", "sfx", "sfx_foley_footsteps_impacts"),
    "Foley; Footsteps Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_foley_footsteps_impacts"),
    "Foley; Impacts Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_foley_footsteps_impacts"),
    "Foley; Movement Sound FX Pack Vol. 1": ("universal", "sfx", "sfx_foley_footsteps_impacts"),
    "Hollywood Action Sound FX Pack Vol. 2": ("noir_coc", "sfx", "sfx_combat_weapons"),
    "Crafting Sound FX": ("fantasy", "sfx", "sfx_medieval_world"),
    "Cooking Sound FX Pack": ("fantasy", "sfx", "sfx_medieval_world"),
    "Decks and Cards Sound FX Pack": ("universal", "sfx", "sfx_medieval_world"),
    "Jingles & Stingers Sound FX Pack Vol. 2": ("universal", "stinger", "stinger_jingles"),
    "Steampunk Sound FX Pack Vol. 1": ("noir_coc", "sfx", "sfx_medieval_world"),
    "Noises and Static Sound FX Pack": ("noir_coc", "sfx", "sfx_horror_suspense"),
    "Building Tycoon Sound FX Pack": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Casual & Mobile Sound FX Pack Vol. 1": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Comedy Sound FX Pack": ("off_genre", "sfx", "off_genre_vo_comedy"),
    "Computers & Machines Sound FX Pack Vol. 2": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Flying Vehicles Sound FX Pack": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Foley; Appliances Sound FX Pack Vol. 1": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Player Status Sound FX Pack": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Science Fiction Sound FX Pack Vol. 2": ("off_genre", "sfx", "off_genre_scifi_cyber"),
    "Short Phrases VO Pack": ("off_genre", "sfx", "off_genre_vo_comedy"),
    "UI & Menus Sound FX Pack Vol. 2": ("off_genre", "sfx", "off_genre_modern_sfx_ui"),
    "Vehicles; Cars Sound FX Pack Vol. 1": ("noir_coc", "sfx", "sfx_foley_footsteps_impacts"),
}

INEEDMUSIC = {
    "Medieval Music": ("fantasy", "music", "fantasy_tavern_town"),
    "Epic Music": ("fantasy", "music", "fantasy_boss_epic"),
    "Ethereal Music": ("fantasy", "music", "fantasy_weird_arcane"),
    "Action Music": ("universal", "music", "fantasy_combat"),
    "Classical": ("universal", "music", "fantasy_tavern_town"),
    "Acoustic Guitar": ("fantasy", "music", "fantasy_rest_emotional"),
    "Acoustic Guitar Vol2": ("fantasy", "music", "fantasy_rest_emotional"),
    "Drumline": ("fantasy", "music", "fantasy_combat"),
    "Japanese": ("fantasy", "music", "fantasy_travel_adventure"),
    "Spanish": ("fantasy", "music", "fantasy_tavern_town"),
    "Western African": ("fantasy", "music", "fantasy_travel_adventure"),
    "Dark Ambient": ("noir_coc", "ambience", "amb_dark_horror_drones"),
    "Horror Music": ("noir_coc", "music", "noir_horror_dread"),
    "Big Band Music": ("noir_coc", "music", "noir_jazz_lounge"),
    "Coffee Shop": ("noir_coc", "music", "noir_jazz_lounge"),
    "Piano Music": ("noir_coc", "music", "noir_piano_melancholy"),
    "Downtempo": ("noir_coc", "music", "noir_mystery_investigation"),
    "Romantic Music": ("universal", "music", "fantasy_rest_emotional"),
    "8 Bit Music Vol2": ("off_genre", "music", "off_genre_retro_chiptune"),
    "8-Bit": ("off_genre", "music", "off_genre_retro_chiptune"),
    "Bossa Nova": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Comedic": ("off_genre", "music", "off_genre_vo_comedy"),
    "Country": ("off_genre", "music", "off_genre_other"),
    "Disco": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "DnB Music": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Dubstep Music": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "EDM": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Easy Listening": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Easy Listening Vol2": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Funk": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Hip Hop": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "House": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Lo-Fi": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Metalcore Music": ("off_genre", "music", "off_genre_metal_rock"),
    "Punk Rock": ("off_genre", "music", "off_genre_metal_rock"),
    "RnB": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
    "Rock Music": ("off_genre", "music", "off_genre_metal_rock"),
    "Symphonic Metal Music": ("off_genre", "music", "off_genre_metal_rock"),
    "Synthwave": ("off_genre", "music", "off_genre_scifi_cyber"),
    "Techno": ("off_genre", "music", "off_genre_modern_pop_hiphop"),
}

SITUATION_LABELS = {
    "fantasy_combat": "Combat",
    "fantasy_boss_epic": "Boss & Epic",
    "fantasy_dungeon_dark": "Dungeon & Crypt",
    "fantasy_tavern_town": "Tavern & Town",
    "fantasy_travel_adventure": "Travel & Adventure",
    "fantasy_weird_arcane": "Weird & Arcane",
    "fantasy_stealth_tension": "Stealth & Tension",
    "fantasy_rest_emotional": "Rest & Emotional",
    "fantasy_general": "Fantasy General",
    "noir_jazz_lounge": "Noir Jazz & Lounge",
    "noir_mystery_investigation": "Investigation & Mystery",
    "noir_horror_dread": "Horror & Dread",
    "noir_action_chase": "Noir Chase & Action",
    "noir_piano_melancholy": "Noir Piano",
    "amb_locations": "Locations",
    "amb_nature_weather": "Nature & Weather",
    "amb_dark_horror_drones": "Dark & Horror Drones",
    "amb_crowds_env": "Crowds",
    "sfx_combat_weapons": "Combat & Weapons",
    "sfx_magic_spells": "Magic & Spells",
    "sfx_monsters_undead": "Monsters & Undead",
    "sfx_horror_suspense": "Horror & Suspense",
    "sfx_foley_footsteps_impacts": "Footsteps & Foley",
    "sfx_environment_fire_water_sea": "Fire, Water & Sea",
    "sfx_medieval_world": "Medieval & World",
    "sfx_creatures_animals": "Creatures & Animals",
    "stinger_cinematic_hits": "Cinematic Hits",
    "stinger_victory_defeat": "Victory & Defeat",
    "stinger_jingles": "Jingles & Stingers",
}


def _classify_monument(pack: str, subpack: str) -> tuple[str, str, str]:
    if pack == "Battle Music Vol 1 and 2":
        return ("fantasy", "music", "fantasy_combat")
    if pack in ("Fantasy Music Vol 1", "Fantasy Music Vol 2"):
        return ("fantasy", "music", "fantasy_travel_adventure")
    if pack in ("Fantasy Locations Vol 1", "Fantasy Locations Vol 2"):
        return ("fantasy", "ambience", "amb_locations")
    if pack in ("Sounds of Nature Forests", "Sounds of Nature Water", "Sounds of Natures Winter"):
        return ("universal", "ambience", "amb_nature_weather")
    if pack == "Cinematic Atmos":
        return ("universal", "ambience", "amb_dark_horror_drones")
    if pack == "SciFi Atmos":
        return ("off_genre", "ambience", "off_genre_scifi_cyber")
    if pack in ("Cinematic Hits Vol 1", "Cinematic Hits Vol 2"):
        if subpack in ("Atmos", "Atmospheres"):
            return ("universal", "ambience", "amb_dark_horror_drones")
        return ("universal", "stinger", "stinger_cinematic_hits")
    if pack == "Combat SFX Vol 1 and 2":
        return ("fantasy", "sfx", "sfx_combat_weapons")
    if pack == "Magic Spells":
        return ("fantasy", "sfx", "sfx_magic_spells")
    if pack in ("Monsters and Beasts", "Undead SFX"):
        return ("fantasy", "sfx", "sfx_monsters_undead")
    if pack == "Hollywood Horror Vol 1 and 2":
        if subpack == "01 Atmos":
            return ("noir_coc", "ambience", "amb_dark_horror_drones")
        if subpack == "04 One Shots":
            return ("noir_coc", "sfx", "sfx_horror_suspense")
        if subpack == "05 High Intensity":
            return ("noir_coc", "music", "noir_action_chase")
        return ("noir_coc", "music", "noir_horror_dread")
    return ("universal", "music", "fantasy_general")


def _classify_big_phat(pack: str, fname: str) -> tuple[str, str, str]:
    pl = pack.lower()
    fl = fname.lower()

    if any(k in pl for k in ("sci-fi", "exosuit", "galactic", "corruptmachina", "replicant", "sinisterprotocol", "cosmicoblivion", "synthwave", "retrowave", "decayingfuture")):
        return ("off_genre", "music", "off_genre_scifi_cyber")
    if any(k in pl for k in ("racing", "nitrous", "arcade", "beatem_up", "gamemusicbundle")):
        return ("off_genre", "music", "off_genre_modern_pop_hiphop")
    if "chiptune" in pl:
        return ("off_genre", "music", "off_genre_retro_chiptune")
    if "heavymetal" in pl:
        return ("off_genre", "music", "off_genre_metal_rock")
    if any(k in pl for k in ("armouredstandoff", "armouredtitans", "ironcladassault", "titaniumgoliath", "titaniumrampage")):
        return ("off_genre", "music", "off_genre_scifi_cyber")
    if "lofi" in pl:
        if "noire" in fl or "noir" in fl:
            return ("noir_coc", "music", "noir_jazz_lounge")
        return ("off_genre", "music", "off_genre_modern_pop_hiphop")
    if "victoryfanfares" in pl or "defeatoutros" in pl:
        return ("fantasy", "stinger", "stinger_victory_defeat")
    if "ultimateambient" in pl:
        if any(k in fl for k in ("alien", "cyber", "sci-fi", "scifi", "space", "neon", "robot", "futur", "mech", "station")):
            return ("off_genre", "ambience", "off_genre_scifi_cyber")
        if any(k in fl for k in ("horror", "haunt", "crypt", "grave", "asylum", "abyss", "dark", "eerie", "ghost", "cursed", "dread", "dungeon", "monastery")):
            return ("universal", "ambience", "amb_dark_horror_drones")
        if any(k in fl for k in ("tavern", "inn", "village", "town", "city", "castle", "market", "temple", "cathedral", "library", "harbor", "port")):
            return ("fantasy", "ambience", "amb_locations")
        return ("universal", "ambience", "amb_nature_weather")
    if any(k in pl for k in ("horror", "damnedabyss")):
        return ("noir_coc", "music", "noir_horror_dread")
    if any(k in pl for k in ("survival", "dramaticbackground")):
        return ("noir_coc", "music", "noir_mystery_investigation")
    if "actionmusicbundle" in pl:
        if any(k in fl for k in ("cyber", "cyborg", "edm", "neon", "artificial", "mech", "gun", "shots fired", "frontline", "binary")):
            return ("off_genre", "music", "off_genre_scifi_cyber")
        return ("fantasy", "music", "fantasy_combat")
    if any(k in pl for k in ("dungeons", "abyssaleclipse", "accursedrealms", "shadowslayer", "brokenspirit")):
        return ("fantasy", "music", "fantasy_dungeon_dark")
    if any(k in pl for k in ("demonswrath", "goliathslayer", "wyvernslayer", "battlefield", "cinematiccombat", "shadowstrike", "phantomsamurai")):
        return ("fantasy", "music", "fantasy_boss_epic")
    if any(k in pl for k in ("medieval", "seafarerslegacy", "ancientlegacy", "spirithawk", "adventuregame", "strategygame")):
        return ("fantasy", "music", "fantasy_travel_adventure")
    if "rpgpiano" in pl:
        if "combat" in fl:
            return ("fantasy", "music", "fantasy_combat")
        return ("fantasy", "music", "fantasy_rest_emotional")
    if any(k in pl for k in ("rpgmusicbundle", "mmorpg", "darkesttides")):
        return ("fantasy", "music", "fantasy_general")
    return ("off_genre", "music", "off_genre_other")


def _refine_by_filename(setting: str, layer: str, situation: str, fname: str) -> tuple[str, str, str]:
    if setting == "off_genre" or layer in ("sfx", "stinger"):
        return setting, layer, situation
    fl = fname.lower()
    if layer == "music" and setting in ("fantasy", "universal"):
        if any(k in fl for k in ("boss", "titan", "dragon", "wyvern", "coloss", "goliath", "wrath", "reckoning", "final", "overlord", "slayer", "cataclysm")):
            return (setting, layer, "fantasy_boss_epic")
        if any(k in fl for k in ("battle", "combat", "fight", "war", "siege", "clash", "assault", "raid", "ambush", "skirmish", "blade", "sword", "arena", "charge")):
            return (setting, layer, "fantasy_combat")
        if any(k in fl for k in ("tavern", "inn", "ale", "bard", "village", "town", "market", "feast", "festival", "hearth", "pub", "guild", "banquet", "merry")):
            return (setting, layer, "fantasy_tavern_town")
        if any(k in fl for k in ("dungeon", "crypt", "catacomb", "cavern", "cave", "tomb", "underdark", "abyss", "shadow", "cursed", "necrom", "labyrinth", "ruin", "dark")):
            return (setting, layer, "fantasy_dungeon_dark")
        if any(k in fl for k in ("stealth", "sneak", "spy", "heist", "intrigue", "whisper", "stalk", "tension", "suspense", "creep")):
            return (setting, layer, "fantasy_stealth_tension")
        if any(k in fl for k in ("arcane", "magic", "mystic", "wizard", "witch", "astral", "ethereal", "fae", "fey", "ritual", "eldritch", "portal", "spell")):
            return (setting, layer, "fantasy_weird_arcane")
        if any(k in fl for k in ("camp", "rest", "lullaby", "peace", "seren", "mourning", "fallen", "sorrow", "lament", "goodbye", "memory", "gentle", "calm", "home")):
            return (setting, layer, "fantasy_rest_emotional")
    if layer == "ambience":
        if any(k in fl for k in ("rain", "storm", "thunder", "wind", "blizzard", "snow", "forest", "woods", "river", "ocean", "sea", "wave", "waterfall", "campfire", "fire", "bird", "night", "swamp")):
            return (setting, layer, "amb_nature_weather")
        if any(k in fl for k in ("tavern", "inn", "apothecary", "blacksmith", "market", "town", "village", "city", "castle", "cathedral", "library", "harbor", "dungeon", "prison", "abandoned", "crypt", "monastery")):
            return (setting, layer, "amb_locations")
    return setting, layer, situation


def _detect_variant(vendor: str, parts: tuple[str, ...], stem: str) -> str:
    if re.search(r"\bPreview\b", stem, re.I):
        return "preview"
    if re.search(r"\bCut\s*\d+\b", stem, re.I):
        return "cut"
    if re.search(r"\bIntensity\s*\d+\b", stem, re.I):
        return "intensity"
    if re.search(r"\b(LOOP|LOOPED|Loop)\b", stem, re.I) or "Loop" in parts[2:-1]:
        m = re.search(r"\s([A-Z])$", stem)
        if m and m.group(1) != "A":
            return "take_alt"
        return "loop"
    if re.search(r"\bMain\b", stem, re.I):
        return "main"
    if re.search(r"\b\d+\s*Minute\b", stem, re.I):
        return "timed"
    if re.search(r"\bNo\s*(Drums|Perc|Melody|Vocal|Roar)\b", stem, re.I):
        return "stem"
    m = re.search(r"\s([A-Z])$", stem)
    if m:
        return "take_a" if m.group(1) == "A" else "take_alt"
    if vendor == "IneedMusic" and ("Full" in parts[2:-1] or "Full" in stem):
        return "full_nonloop"
    return "plain"


def _track_id(rel_path: str) -> str:
    """Return a deterministic, URL-safe ID derived from the track's POSIX relative path."""
    return hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:16]


def _is_symlink_strict(path: str) -> bool | None:
    """Return True if path is a symlink, False if not, or None if it vanished.

    Non-ENOENT OSErrors (such as SMB EIO/ESTALE) propagate so the scan fails
    instead of silently admitting an unverified entry.
    """
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return stat.S_ISLNK(st.st_mode)


def scan_library(audio_root: Path) -> list[dict[str, Any]]:
    """Walk audio_root and return classified track records with POSIX rel_path."""
    records: list[dict[str, Any]] = []
    root_str = str(audio_root)
    audio_tags = _load_audio_tags()

    def _on_walk_error(err: OSError) -> None:
        raise err

    for dirpath, dirnames, filenames in os.walk(root_str, onerror=_on_walk_error):
        # Skip hidden dirs, symlinked dirs, vanished dirs, and soundboard code dir if colocated
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith(".") or d == "soundboard":
                continue
            is_link = _is_symlink_strict(os.path.join(dirpath, d))
            if is_link is False:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in AUDIO_EXTS:
                continue
            full = os.path.join(dirpath, fname)
            is_link = _is_symlink_strict(full)
            if is_link is not False:
                continue
            rel = os.path.relpath(full, root_str)
            if os.sep != "/":
                rel = rel.replace(os.sep, "/")
            parts = tuple(rel.split("/"))
            vendor = parts[1] if len(parts) > 1 else "Unknown"
            pack = parts[2] if len(parts) > 2 else "Unknown"
            subpack = parts[3] if len(parts) > 4 else ""
            stem = os.path.splitext(fname)[0]

            if vendor == "AudioAlchemy":
                if pack == "SFX-Packs":
                    setting, layer, situation = AUDIOALCHEMY_SFX.get(subpack, ("off_genre", "sfx", "off_genre_modern_sfx_ui"))
                    if subpack == "Cooking Sound FX Pack" and any(
                        k in stem.lower() for k in ("appliance", "microwave", "blender", "digital", "fridge", "toaster", "mixer", "electric")
                    ):
                        setting, layer, situation = ("off_genre", "sfx", "off_genre_modern_sfx_ui")
                    if re.search(r"\bLoop\b", stem, re.I) and subpack in (
                        "Environmental Ambiences Sound FX Pack Vol. 1",
                        "Crowds Sound FX Pack",
                        "Fire Sound FX Pack Vol. 1",
                        "Water Sound FX Pack Vol. 1",
                        "Seafaring Sound FX Pack",
                        "Horror & Suspense Sound FX Pack Vol. 2",
                    ):
                        layer = "ambience"
                        if subpack == "Horror & Suspense Sound FX Pack Vol. 2":
                            situation = "amb_dark_horror_drones"
                else:
                    setting, layer, situation = AUDIOALCHEMY_MUSIC.get(pack, ("off_genre", "music", "off_genre_other"))
            elif vendor == "Monument-Studios":
                setting, layer, situation = _classify_monument(pack, subpack)
            elif vendor == "Big-Phat-Music":
                setting, layer, situation = _classify_big_phat(pack, fname)
            elif vendor == "IneedMusic":
                setting, layer, situation = INEEDMUSIC.get(pack, ("off_genre", "music", "off_genre_other"))
            elif vendor == "Backing Track":
                setting, layer, situation = ("off_genre", "music", "off_genre_metal_rock")
            else:
                setting, layer, situation = ("universal", "music", "fantasy_general")

            variant = _detect_variant(vendor, parts, stem)
            tag_entry = audio_tags.get(rel)
            if tag_entry is not None:
                l_code, situation, score, intensity, dur_sec = tag_entry
                layer = _LAYER_DECODE.get(l_code, "music")
                setting = _setting_for_sandbox_cat(situation)
                label = SANDBOX_LABELS.get(situation, SITUATION_LABELS.get(situation, situation.replace("_", " ").title()))
                records.append({
                    "id": _track_id(rel),
                    "path": rel,
                    "vendor": vendor,
                    "pack": pack,
                    "subpack": subpack,
                    "title": stem,
                    "ext": ext.lstrip("."),
                    "setting": setting,
                    "layer": layer,
                    "situation": situation,
                    "situation_label": label,
                    "variant": variant,
                    "score": score,
                    "intensity": intensity,
                    "duration_sec": dur_sec,
                    "audio_verified": True,
                })
            else:
                setting, layer, situation = _refine_by_filename(setting, layer, situation, fname)
                records.append({
                    "id": _track_id(rel),
                    "path": rel,
                    "vendor": vendor,
                    "pack": pack,
                    "subpack": subpack,
                    "title": stem,
                    "ext": ext.lstrip("."),
                    "setting": setting,
                    "layer": layer,
                    "situation": situation,
                    "situation_label": SITUATION_LABELS.get(situation, situation.replace("_", " ").title()),
                    "variant": variant,
                    "score": 0.0,
                    "intensity": 0.5,
                    "duration_sec": 0,
                    "audio_verified": False,
                })

    loop_keys = set()
    for r in records:
        if r["variant"] == "loop":
            norm = re.sub(r"[\s\-_]*(LOOPED|LOOP|Loop)\b", "", r["title"], flags=re.I).strip(" -_")
            loop_keys.add((r["vendor"], r["pack"], norm.lower()))

    for r in records:
        if r.get("audio_verified"):
            r["tier"] = "off_genre" if r["setting"] == "off_genre" else "core"
            continue
        if r["setting"] == "off_genre":
            r["tier"] = "off_genre"
        elif r["variant"] in ("cut", "preview"):
            r["tier"] = "clutter"
        elif audio_tags:
            # When audio_tags index is active, unindexed variants/packs stay in alt
            r["tier"] = "alt"
        elif r["variant"] in ("intensity", "take_alt", "stem", "timed", "full_nonloop"):
            r["tier"] = "alt"
        else:
            norm = re.sub(r"[\s\-_]*(Full|Main)\b", "", r["title"], flags=re.I).strip(" -_")
            if r["variant"] == "plain" and (r["vendor"], r["pack"], norm.lower()) in loop_keys:
                r["tier"] = "alt"
            else:
                r["tier"] = "core"

    numbered_groups: dict[tuple[str, str, str, str], list[tuple[int, str, dict[str, Any]]]] = {}
    for r in records:
        if r["tier"] != "core":
            continue
        m = re.match(r"^(.+?)(?:[\s_-]+0*(\d+)|\s*\((\d+)\))$", r["title"])
        if m:
            base = (r["vendor"], r["pack"], r["subpack"], m.group(1).strip().lower())
            num = int(m.group(2) or m.group(3))
            numbered_groups.setdefault(base, []).append((num, r["title"], r))

    for group in numbered_groups.values():
        if len(group) <= 1:
            continue
        group.sort(key=lambda item: (item[0], item[1]))
        for _, _, rec in group[1:]:
            rec["tier"] = "alt"
            rec["variant"] = "numbered_alt"

    return records
