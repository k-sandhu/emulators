"""Company presets exposed through the emulator data plugin contract."""

from __future__ import annotations

import tomllib
from functools import partial
from importlib.resources import files

from .generator import CompanyProfile, build_company

_TUPLE_FIELDS = ("department_weights", "client_suffixes", "activities", "document_kinds")


def parse_profiles(source: str) -> dict[str, CompanyProfile]:
    """Read company definitions from TOML into immutable profiles."""
    catalog = tomllib.loads(source)
    profiles = {}
    for key, settings in catalog.items():
        if not isinstance(settings, dict):
            raise ValueError(f"Expected a company table for {key}")
        for field in _TUPLE_FIELDS:
            values = settings.get(field)
            if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
                raise ValueError(f"Company {key} requires an array of strings for {field}")
            settings[field] = tuple(values)
        try:
            profiles[key] = CompanyProfile(key=key, **settings)
        except TypeError as exc:
            raise ValueError(f"Invalid company profile {key}: {exc}") from exc
    return profiles


PROFILES = parse_profiles(files(__package__).joinpath("profiles.toml").read_text(encoding="utf-8"))

advisory = partial(build_company, PROFILES["birchline-advisory"])
freight_small = partial(build_company, PROFILES["harbor-freight-small"])
freight_regional = partial(build_company, PROFILES["harbor-freight-regional"])
software_growth = partial(build_company, PROFILES["meridian-software-growth"])
software_enterprise = partial(build_company, PROFILES["meridian-software-enterprise"])
retail = partial(build_company, PROFILES["copperleaf-retail"])
manufacturing = partial(build_company, PROFILES["foundry-manufacturing"])
health_network = partial(build_company, PROFILES["lakeshore-health-admin"])
education = partial(build_company, PROFILES["riverspan-college"])
nonprofit = partial(build_company, PROFILES["juniper-nonprofit"])
