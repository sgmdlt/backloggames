from dataclasses import dataclass


@dataclass
class Match:
    """A value found by searching an external site, with the title it matched."""
    name: str | None
    value: float
