import httpx

from .boj import BojSource
from .config import Settings
from .ecb import EcbSource
from .fed import FedSource
from .fsb import FsbSource
from .imf import ImfSource
from .psr import PsrSource
from .source import CmpiSource, PublicationSource


ADAPTERS = {
    "bis": CmpiSource,
    "fsb": FsbSource,
    "imf": ImfSource,
    "ecb": EcbSource,
    "fed": FedSource,
    "boj": BojSource,
    "psr": PsrSource,
}


def build_sources(settings: Settings, client: httpx.Client) -> list[PublicationSource]:
    return [ADAPTERS[config.adapter](settings, client, config) for config in settings.sources]
