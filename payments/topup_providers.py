from abc import ABC, abstractmethod
from dataclasses import dataclass

from . import gateway
from .models import TopUp
from .provider_codes import TOPUP_PROVIDER_LABELS


class TopUpProvider(ABC):
    @abstractmethod
    def submit(self, topup: TopUp) -> gateway.Result:
        raise NotImplementedError

    @abstractmethod
    def verify(self, topup: TopUp) -> gateway.Result:
        raise NotImplementedError


@dataclass(frozen=True)
class MockTopUpProvider(TopUpProvider):
    code: str

    def submit(self, topup: TopUp) -> gateway.Result:
        return gateway.Result("submitted", gateway.submit_topup(topup, provider=self.code))

    def verify(self, topup: TopUp) -> gateway.Result:
        return gateway.verify_topup(topup, provider=self.code)


_PROVIDERS: dict[str, TopUpProvider] = {code: MockTopUpProvider(code) for code in TOPUP_PROVIDER_LABELS}


def get_topup_provider(code: str) -> TopUpProvider:
    return _PROVIDERS[code]
