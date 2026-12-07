from abc import ABC, abstractmethod
from dataclasses import dataclass

from . import crypto_gateway, gateway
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


class CryptoTopUpProvider(TopUpProvider):
    def submit(self, topup: TopUp) -> gateway.Result:
        return crypto_gateway.reconcile(topup, submit=True)

    def verify(self, topup: TopUp) -> gateway.Result:
        return crypto_gateway.reconcile(topup, submit=False)


_MOCK_CRYPTO = MockTopUpProvider("crypto")
_PROVIDERS: dict[str, TopUpProvider] = {code: MockTopUpProvider(code) for code in TOPUP_PROVIDER_LABELS if code != "crypto"}
_PROVIDERS["crypto"] = CryptoTopUpProvider()


def get_topup_provider(code: str, *, legacy_crypto=False) -> TopUpProvider:
    if code == "crypto" and legacy_crypto:
        return _MOCK_CRYPTO
    return _PROVIDERS[code]
