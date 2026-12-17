"""Kiwi: log the decider's calls (tokens when the API reports them)."""

from time import perf_counter


def report(response, start):
    try:
        from kiwi import usage

        body = response.json() if response.content else {}
        usage.record("decide", "gpt-6-luna", body.get("usage"), (perf_counter() - start) * 1000, response.is_success)
    except Exception:
        pass
