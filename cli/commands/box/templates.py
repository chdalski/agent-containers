"""agent-containers box templates."""

from ...common import info
from ._box import templates


def list_templates(_args) -> None:
    for name, description in templates().items():
        info(f"{name:12} {description}")
