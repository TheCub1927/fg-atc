"""Run asyncio code on simulated time: sleeps finish instantly and time.monotonic() agrees."""
import asyncio
import time


def run(coro):
    loop = asyncio.SelectorEventLoop()
    now = [0.0]
    select = loop._selector.select

    def jump(timeout=None):
        if timeout:
            now[0] += timeout
        return select(0)

    loop._selector.select = jump
    loop.time = lambda: now[0]
    real, time.monotonic = time.monotonic, loop.time
    try:
        return loop.run_until_complete(coro)
    finally:
        time.monotonic = real
        loop.close()
