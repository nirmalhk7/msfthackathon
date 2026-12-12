"""Persistent stream ingestor: python -m ground.ingest"""
import asyncio
import contextlib
import json
import logging

import websockets

from . import config
from .client import ApiError, Client
from .store import Store

log = logging.getLogger("ingest")


class Ingestor:
    def __init__(self, store, client):
        self.store, self.client = store, client

    def on_hello(self, hello):
        epoch, seq = self.store.cursor()
        if epoch != hello["stream_epoch"] or hello["latest_seq"] < seq:
            log.warning("epoch %s -> %s; cursor reset", epoch, hello["stream_epoch"])
            # A regressed head inside one epoch number would collide with stored keys.
            if epoch == hello["stream_epoch"]:
                raise RuntimeError("sequence regressed without an epoch change; archive the DB and restart")
            self.store.reset_epoch(hello["stream_epoch"])

    def backfill(self):
        """Page the HTTP cursor until caught up; whatever was evicted is a permanent gap."""
        while True:
            epoch, seq = self.store.cursor()
            page = self.client.stream(seq)
            # The server stopped sending stream_epoch here around tick 2000; hello still carries it.
            if page.get("stream_epoch", epoch) != epoch:
                self.store.reset_epoch(page["stream_epoch"])
                continue
            first = page["min_available_seq"]
            if first is not None and first > seq + 1:
                self.store.add_gap(epoch, seq + 1, first - 1, "evicted")
            self.store.add_packets(epoch, page["packets"])
            if not page["has_more"]:
                return

    def on_packet(self, packet):
        epoch, seq = self.store.cursor()
        if packet["seq"] > seq + 1:
            self.backfill()
        self.store.add_packets(self.store.cursor()[0], [packet])

    async def run(self):
        delays, attempt = (0.5, 1, 2, 5), 0
        while True:
            try:
                ticket = await asyncio.to_thread(self.client.ws_ticket)
                _, seq = self.store.cursor()
                url = f"{config.WS_URL}?ticket={ticket}&after_seq={seq}"
                async with websockets.connect(url, max_size=2**24) as ws:
                    async for raw in ws:
                        msg = json.loads(self.client.redact(raw if isinstance(raw, str) else raw.decode()))
                        if msg["kind"] == "hello":
                            self.on_hello(msg)
                            self.backfill()
                            attempt = 0
                            log.info("connected at tick %s", msg["current_tick"])
                        elif msg["kind"] == "stream_lagged":
                            self.backfill()
                        else:
                            self.on_packet(msg)
            except (OSError, ApiError, websockets.WebSocketException) as err:
                log.warning("stream dropped: %s", type(err).__name__)
            except Exception:
                # A recorder that exits loses data for good, so log the fault and reconnect.
                log.exception("ingest fault")
            await asyncio.sleep(delays[min(attempt, 3)])
            attempt += 1

    async def poll_market(self, every=25):
        while True:
            with contextlib.suppress(Exception):
                self.store.add_market(await asyncio.to_thread(self.client.get, "/v1/market/macro"))
            await asyncio.sleep(every)


async def main():
    ingestor = Ingestor(Store(), Client())
    await asyncio.gather(ingestor.run(), ingestor.poll_market())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    asyncio.run(main())
