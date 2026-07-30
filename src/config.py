"""Config loading. Refuses to run with an unfilled contact email (brief Appendix B)."""
from __future__ import annotations

import pathlib

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PLACEHOLDER_EMAIL = "FILL_ME_IN@example.com"


class Config(dict):
    @property
    def user_agent(self) -> str:
        return (
            f"GovDataProof/0.1 (research demo; contact: {self['contact_email']}; "
            f"polite crawl ~1 req/{self['rate_limit_seconds']}s)"
        )

    @property
    def cache_dir(self) -> pathlib.Path:
        return REPO_ROOT / self["cache_dir"]

    @property
    def db_path(self) -> pathlib.Path:
        return REPO_ROOT / self["db_path"]


def load(path: pathlib.Path | None = None) -> Config:
    path = path or (REPO_ROOT / "config.yaml")
    cfg = Config(yaml.safe_load(path.read_text()))
    email = cfg.get("contact_email", "")
    if not email or email == PLACEHOLDER_EMAIL:
        raise SystemExit(
            "config.yaml: contact_email is still the placeholder. "
            "The crawl refuses to start without an honest contact address."
        )
    return cfg
