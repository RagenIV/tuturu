import http.client
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path

from tuturu.fetch import OUTAGE_PAUSE, FetchError, Fetcher


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes):
        super().__init__(body)
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeNetwork:
    """Отдаёт заранее заданные ответы и запоминает запросы."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(outcome.encode("utf-8"))


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", None, None)


class FetcherTest(unittest.TestCase):
    def make(self, network, **kwargs):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        fetcher = Fetcher(
            Path(self.tmp.name) / "cache.sqlite",
            opener=network, sleep=self.clock.sleep, clock=self.clock.clock, **kwargs,
        )
        self.addCleanup(fetcher.close)
        return fetcher

    def test_second_fetch_comes_from_cache(self):
        network = FakeNetwork("ответ")
        fetcher = self.make(network)
        self.assertEqual(fetcher.fetch("http://x/a"), "ответ")
        self.assertEqual(fetcher.fetch("http://x/a"), "ответ")
        self.assertEqual(len(network.requests), 1)
        self.assertEqual(fetcher.stats["cache"], 1)

    def test_trim_is_applied_before_caching(self):
        fetcher = self.make(FakeNetwork("длинная страница"))
        self.assertEqual(fetcher.fetch("http://x/a", trim=lambda s: s[:7]), "длинная")
        self.assertEqual(fetcher.fetch("http://x/a"), "длинная")

    def test_requests_are_spaced(self):
        fetcher = self.make(FakeNetwork("1", "2"), min_interval=1.5)
        fetcher.fetch("http://x/1")
        fetcher.fetch("http://x/2")
        self.assertEqual(self.clock.sleeps, [1.5])

    def test_retries_on_503_then_succeeds(self):
        network = FakeNetwork(http_error(503), "ок")
        fetcher = self.make(network)
        self.assertEqual(fetcher.fetch("http://x/a"), "ок")
        self.assertEqual(fetcher.stats["retries"], 1)

    def test_without_patience_gives_up_after_retries(self):
        network = FakeNetwork(*[ConnectionError("нет сети")] * 5)
        with self.assertRaises(FetchError):
            self.make(network).fetch("http://x/a")
        self.assertEqual(len(network.requests), 5)

    def test_patience_waits_for_connection(self):
        broken = http.client.IncompleteRead(b"x", 10)
        network = FakeNetwork(*[broken] * 8, "ок")
        fetcher = self.make(network, patience=3600)
        self.assertEqual(fetcher.fetch("http://x/a"), "ок")
        self.assertEqual(self.clock.sleeps.count(OUTAGE_PAUSE), 4)

    def test_patience_is_limited_and_not_for_http_errors(self):
        fetcher = self.make(FakeNetwork(*[ConnectionError("нет сети")] * 200), patience=3600)
        with self.assertRaises(FetchError):
            fetcher.fetch("http://x/a")
        self.assertLess(self.clock.now, 2 * 3600)
        network = FakeNetwork(*[http_error(503)] * 5)
        with self.assertRaises(FetchError):
            self.make(network, patience=3600).fetch("http://x/a")
        self.assertEqual(len(network.requests), 5)

    def test_404_is_not_retried(self):
        network = FakeNetwork(http_error(404))
        fetcher = self.make(network)
        with self.assertRaises(FetchError):
            fetcher.fetch("http://x/a")
        self.assertEqual(len(network.requests), 1)

    def test_post_sends_empty_body(self):
        network = FakeNetwork("{}")
        self.make(network).fetch("http://x/api", method="POST")
        self.assertEqual(network.requests[0].get_method(), "POST")
        self.assertEqual(network.requests[0].data, b"")



class CaptchaTest(unittest.TestCase):
    def test_redirect_to_captcha_raises_blocked(self):
        from tuturu.fetch import BlockedError, _StopAtCaptcha
        import urllib.request
        req = urllib.request.Request("https://www.tutu.ru/view.php?np=x")
        with self.assertRaises(BlockedError):
            _StopAtCaptcha().redirect_request(
                req, None, 302, "Found", {}, "https://www.tutu.ru/captcha/etrain/?backurl=x")


if __name__ == "__main__":
    unittest.main()
