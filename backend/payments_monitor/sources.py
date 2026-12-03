import httpx

from .atlantic import AtlanticSource
from .bernstein import BernsteinSource
from .boj import BojSource
from .central_reports import BoeSource, OccSource, RbaSource, WorldBankSource
from .config import Settings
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
from .paypers import PaypersSource
from .psr import PsrSource
from .pymnts import PymntsSource
from .senate_reports import SenateSource
from .source import CmpiSource, PublicationSource
from .swift import SwiftSource
from .wef import WefSource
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
