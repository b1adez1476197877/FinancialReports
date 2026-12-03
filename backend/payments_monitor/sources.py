import httpx

from .config import Settings
from .fsb import FsbSource
from .imf import ImfSource
from .source import CmpiSource, PublicationSource


ADAPTERS = {"bis": CmpiSource, "fsb": FsbSource, "imf": ImfSource}


def build_sources(settings: Settings, client: httpx.Client) -> list[PublicationSource]:
    return [ADAPTERS[config.adapter](settings, client, config) for config in settings.sources]
