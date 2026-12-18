"""Which data providers exist, what each one offers, and the order the user prefers.

Nothing here is tied to a device. A provider declares its capabilities; the user (or the
environment) lists the providers they actually have, in priority order. Merging activities and
resolving wellness then follow that order, so swapping a Helio Strap for a Whoop, or adding
intervals.icu, is configuration, not code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

WELLNESS_METRICS = ("sleep", "resting_hr", "hrv", "steps", "stress", "atl", "ctl", "tsb", "trimp",
                    "sport_load", "recovery_factor", "vo2max")


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    label: str
    activities: bool = False
    wellness: frozenset[str] = field(default_factory=frozenset)
    laps: bool = False
    power_streams: bool = False
    # Data that passed through this provider from Strava cannot be used for analysis by
    # third parties (Strava API agreement), so it is never imported from here.
    blocks_strava_sourced: bool = False
    # Computed by trAIner itself from the user's activities: always available, nothing to connect.
    computed: bool = False
    notes: str = ""


CATALOG: dict[str, ProviderSpec] = {
    "garmin": ProviderSpec(
        "garmin", "Garmin Connect", activities=True,
        wellness=frozenset({"sleep", "resting_hr", "steps", "vo2max"}), laps=True, power_streams=True),
    "zepp": ProviderSpec(
        "zepp", "Zepp (Amazfit)", activities=True,
        wellness=frozenset({"sleep", "resting_hr", "steps", "stress", "atl", "ctl", "tsb", "trimp",
                            "sport_load", "recovery_factor"})),
    "intervals": ProviderSpec(
        "intervals", "intervals.icu", activities=True,
        wellness=frozenset({"sleep", "resting_hr", "hrv", "steps", "atl", "ctl", "tsb", "vo2max"}),
        laps=True, power_streams=True, blocks_strava_sourced=True),
    "trainer": ProviderSpec(
        "trainer", "trAIner (cálculo propio)", wellness=frozenset({"atl", "ctl", "tsb"}), computed=True,
        notes="TSS por potencia y FTP o hrTSS por FC; CTL/ATL/TSB calculados con las actividades."),
    "strava": ProviderSpec(
        "strava", "Strava", activities=True,
        notes="Solo resumen de actividad; sus términos limitan el análisis con IA."),
}

DEFAULT_ACTIVITY_ORDER = ("garmin", "intervals", "zepp", "strava")
# Wellness defaults keep today's behaviour (Zepp first for the strap worn all day).
DEFAULT_WELLNESS_ORDER = ("zepp", "garmin", "intervals")
# Training-load metrics use their own order: values from different providers are on different
# scales (intervals.icu computes CTL from every activity; Zepp from what the strap sees), so the
# first available provider is used for all three and they are never mixed.
LOAD_METRICS = ("atl", "ctl", "tsb")
# trAIner's own computation sits between: same TSS scale as intervals.icu, so it is the fallback
# for users without intervals.icu, and Zepp's own scale is only used if nothing else works.
DEFAULT_LOAD_ORDER = ("intervals", "trainer", "zepp")


def _order(raw: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if not raw:
        return default
    names = []
    for item in raw.split(","):
        name = item.strip().lower()
        if name in CATALOG and name not in names:
            names.append(name)
    return tuple(names) or default


def activity_order(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    return tuple(name for name in _order(env.get("ACTIVITY_PROVIDERS"), DEFAULT_ACTIVITY_ORDER)
                 if CATALOG[name].activities)


def wellness_order(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    return tuple(name for name in _order(env.get("WELLNESS_PROVIDERS"), DEFAULT_WELLNESS_ORDER)
                 if CATALOG[name].wellness)


def load_order(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    return tuple(name for name in _order(env.get("LOAD_METRICS_PROVIDERS"), DEFAULT_LOAD_ORDER)
                 if set(LOAD_METRICS) <= CATALOG[name].wellness)


def wellness_policy(order: tuple[str, ...], loads: tuple[str, ...] | None = None) -> dict[str, tuple[str, ...]]:
    """For each metric, the providers that offer it, in the user's order."""
    policy = {}
    for metric in WELLNESS_METRICS:
        candidates = (loads if loads is not None else DEFAULT_LOAD_ORDER) if metric in LOAD_METRICS else order
        sources = tuple(name for name in candidates if metric in CATALOG[name].wellness
                        and (metric not in LOAD_METRICS or name in order or CATALOG[name].computed))
        if sources:
            policy[metric] = sources
    return policy


def capabilities(order: tuple[str, ...]) -> dict[str, dict[str, object]]:
    """What the configured providers can offer, for the coach and the web."""
    return {name: {"label": CATALOG[name].label, "activities": CATALOG[name].activities,
                   "wellness": sorted(CATALOG[name].wellness), "laps": CATALOG[name].laps,
                   "power_streams": CATALOG[name].power_streams}
            for name in order if name in CATALOG}
