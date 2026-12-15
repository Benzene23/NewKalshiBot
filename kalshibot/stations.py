"""Kalshi daily temperature series -> NWS climate station.

Every series settles on the NWS daily climate report (CLIxxx) for one station,
as named in each market's ``rules_primary``. Coordinates come from api.weather.gov.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Station:
    icao: str
    name: str
    lat: float
    lon: float
    tz: str


STATIONS = {
    "KNYC": Station("KNYC", "New York (Central Park)", 40.7833, -73.9667, "America/New_York"),
    "KLAX": Station("KLAX", "Los Angeles (LAX)", 33.9381, -118.3889, "America/Los_Angeles"),
    "KSFO": Station("KSFO", "San Francisco (SFO)", 37.6196, -122.3656, "America/Los_Angeles"),
    "KDEN": Station("KDEN", "Denver (DEN)", 39.8466, -104.6562, "America/Denver"),
    "KPHX": Station("KPHX", "Phoenix (PHX)", 33.4278, -112.0035, "America/Phoenix"),
    "KATL": Station("KATL", "Atlanta (ATL)", 33.6403, -84.4269, "America/New_York"),
    "KLAS": Station("KLAS", "Las Vegas (LAS)", 36.0719, -115.1634, "America/Los_Angeles"),
    "KSEA": Station("KSEA", "Seattle (SEA)", 47.4447, -122.3136, "America/Los_Angeles"),
    "KMIA": Station("KMIA", "Miami (MIA)", 25.7906, -80.3164, "America/New_York"),
    "KSAN": Station("KSAN", "San Diego (SAN)", 32.7336, -117.1831, "America/Los_Angeles"),
    "KAUS": Station("KAUS", "Austin (AUS)", 30.1830, -97.6799, "America/Chicago"),
    "KDFW": Station("KDFW", "Dallas (DFW)", 32.8974, -97.0220, "America/Chicago"),
    "KHOU": Station("KHOU", "Houston (Hobby)", 29.6375, -95.2825, "America/Chicago"),
    "KMDW": Station("KMDW", "Chicago (Midway)", 41.7842, -87.7553, "America/Chicago"),
    "KOKC": Station("KOKC", "Oklahoma City (OKC)", 35.3886, -97.6003, "America/Chicago"),
    "KPHL": Station("KPHL", "Philadelphia (PHL)", 39.8733, -75.2268, "America/New_York"),
    "KBOS": Station("KBOS", "Boston (BOS)", 42.3606, -71.0106, "America/New_York"),
    "KMSY": Station("KMSY", "New Orleans (MSY)", 29.9928, -90.2508, "America/Chicago"),
    "KSAT": Station("KSAT", "San Antonio (SAT)", 29.5328, -98.4636, "America/Chicago"),
    "KMSP": Station("KMSP", "Minneapolis (MSP)", 44.8831, -93.2289, "America/Chicago"),
    "KDCA": Station("KDCA", "Washington DC (DCA)", 38.8483, -77.0342, "America/New_York"),
    "KTTN": Station("KTTN", "Trenton (TTN)", 40.2764, -74.8164, "America/New_York"),
    "KEWR": Station("KEWR", "Newark (EWR)", 40.6825, -74.1694, "America/New_York"),
    "KSDF": Station("KSDF", "Louisville (SDF)", 38.1741, -85.7365, "America/Kentucky/Louisville"),
}

# series ticker -> (station icao, "high" | "low")
SERIES = {
    "KXHIGHNY": ("KNYC", "high"), "KXLOWTNYC": ("KNYC", "low"),
    "KXHIGHLAX": ("KLAX", "high"), "KXLOWTLAX": ("KLAX", "low"),
    "KXHIGHTSFO": ("KSFO", "high"), "KXLOWTSFO": ("KSFO", "low"),
    "KXHIGHDEN": ("KDEN", "high"), "KXLOWTDEN": ("KDEN", "low"),
    "KXHIGHTPHX": ("KPHX", "high"), "KXLOWTPHX": ("KPHX", "low"),
    "KXHIGHTATL": ("KATL", "high"), "KXLOWTATL": ("KATL", "low"),
    "KXHIGHTLV": ("KLAS", "high"), "KXLOWTLV": ("KLAS", "low"),
    "KXHIGHTSEA": ("KSEA", "high"), "KXLOWTSEA": ("KSEA", "low"),
    "KXHIGHMIA": ("KMIA", "high"), "KXLOWTMIA": ("KMIA", "low"),
    "KXHIGHTSAN": ("KSAN", "high"), "KXLOWTSAN": ("KSAN", "low"),
    "KXHIGHAUS": ("KAUS", "high"),
    "KXHIGHTDAL": ("KDFW", "high"), "KXLOWTDAL": ("KDFW", "low"),
    "KXHIGHTHOU": ("KHOU", "high"), "KXLOWTHOU": ("KHOU", "low"),
    "KXHIGHCHI": ("KMDW", "high"), "KXLOWTCHI": ("KMDW", "low"),
    "KXHIGHTOKC": ("KOKC", "high"), "KXLOWTOKC": ("KOKC", "low"),
    "KXHIGHPHIL": ("KPHL", "high"), "KXLOWTPHIL": ("KPHL", "low"),
    "KXHIGHTBOS": ("KBOS", "high"), "KXLOWTBOS": ("KBOS", "low"),
    "KXHIGHTNOLA": ("KMSY", "high"), "KXLOWTNOLA": ("KMSY", "low"),
    "KXHIGHTSATX": ("KSAT", "high"), "KXLOWTSATX": ("KSAT", "low"),
    "KXHIGHTMIN": ("KMSP", "high"), "KXLOWTMIN": ("KMSP", "low"),
    "KXHIGHTDC": ("KDCA", "high"), "KXLOWTDC": ("KDCA", "low"),
    "KXHIGHTTTN": ("KTTN", "high"), "KXLOWTTTN": ("KTTN", "low"),
    "KXHIGHTEWR": ("KEWR", "high"), "KXLOWTEWR": ("KEWR", "low"),
    "KXHIGHTSDF": ("KSDF", "high"), "KXLOWTSDF": ("KSDF", "low"),
}

# CLI code in rules_primary -> station, used to double-check the mapping at runtime.
CLI_TO_ICAO = {
    "CLINYC": "KNYC", "CLILAX": "KLAX", "CLISFO": "KSFO", "CLIDEN": "KDEN", "CLIPHX": "KPHX",
    "CLIATL": "KATL", "CLILAS": "KLAS", "CLISEA": "KSEA", "CLIMIA": "KMIA", "CLISAN": "KSAN",
    "CLIAUS": "KAUS", "CLIDFW": "KDFW", "CLIHOU": "KHOU", "CLIMDW": "KMDW", "CLIOKC": "KOKC",
    "CLIPHL": "KPHL", "CLIBOS": "KBOS", "CLIMSY": "KMSY", "CLISAT": "KSAT", "CLIMSP": "KMSP",
    "CLIDCA": "KDCA", "CLITTN": "KTTN", "CLIEWR": "KEWR", "CLISDF": "KSDF",
}
