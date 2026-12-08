import httpx

from ..config import Settings
from .atlantic import AtlanticSource
from .base import PublicationSource
from .bernstein import BernsteinSource
from .bis import CmpiSource
from .boe import BoeSource
from .boj import BojSource
from .ecb import EcbSource
from .epc import EpcSource
from .fasb import FasbSource
from .fca import FcaSource
from .fed import FedSource
from .fpc import FpcSource
from .fsb import FsbSource
from .globalpayments import GlobalPaymentsSource
from .imf import ImfSource
from .mckinsey import McKinseySource
from .occ import OccSource
from .paypers import PaypersSource
from .psr import PsrSource
from .pymnts import PymntsSource
from .rba import RbaSource
from .senate_reports import SenateSource
from .swift import SwiftSource
from .wef import WefSource
from .world_bank import WorldBankSource
from .worldpay import WorldpaySource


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
    "world-bank": WorldBankSource,
    "swift": SwiftSource,
    "boe": BoeSource,
    "rba": RbaSource,
    "fca": FcaSource,
    "occ": OccSource,
    "senate-banking": SenateSource,
    "epc": EpcSource,
    "fasb": FasbSource,
    "wef": WefSource,
    "mckinsey": McKinseySource,
    "bernstein": BernsteinSource,
    "globalpayments": GlobalPaymentsSource,
    "worldpay": WorldpaySource,
}


def build_sources(settings: Settings, client: httpx.Client) -> list[PublicationSource]:
    return [ADAPTERS[config.adapter](settings, client, config) for config in settings.sources]
