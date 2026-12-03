import httpx

from .atlantic import AtlanticSource
from .boj import BojSource
from .config import Settings
from .ecb import EcbSource
from .fed import FedSource
from .fpc import FpcSource
from .fsb import FsbSource
from .imf import ImfSource
from .paypers import PaypersSource
from .psr import PsrSource
from .pymnts import PymntsSource
from .source import CmpiSource, PublicationSource


ADAPTERS = {
    "bis": CmpiSource,
    "fsb": FsbSource,
    "imf": ImfSource,
    "ecb": EcbSource,
    "fed": FedSource,
    "boj": BojSource,
    "psr": PsrSource,
    "fpc": FpcSource,
    "atlantic": AtlanticSource,
    "paypers": PaypersSource,
    "pymnts": PymntsSource,
}


def build_sources(settings: Settings, client: httpx.Client) -> list[PublicationSource]:
    return [ADAPTERS[config.adapter](settings, client, config) for config in settings.sources]
