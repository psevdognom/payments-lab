from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from infrastructure.rate_limit import RateLimitResult, RateLimitService


class RateLimitTests(SimpleTestCase):
    @patch("infrastructure.rate_limit.randint")
    def test_expiry_jitter_stays_within_both_bounds(self, randint):
        client = Mock()
        script = client.register_script.return_value
        service = RateLimitService(client=client)
        for jitter in (0, 6):
            with self.subTest(jitter=jitter):
                randint.return_value = jitter
                script.return_value = (1, 60 + jitter)

                self.assertEqual(
                    service.check("counter"), RateLimitResult(True, 100, 99, 0)
                )
                randint.assert_called_with(0, 6)
                script.assert_called_with(keys=["counter"], args=[60 + jitter])
