"""python -m swarm <role>    one long-running process per role
   python -m swarm once      one full loop in this process, then stop: scout, goal, design, test, report
"""
import asyncio
import logging
import os
import sys
import time

from . import settings
from .agents import OverBudget
from .blackboard import Blackboard

log = logging.getLogger("swarm")


async def agent_loop(role):
    from .roles import ROLES
    bb = Blackboard()
    while True:
        try:
            worked = await ROLES[role](bb)
        except OverBudget as err:
            log.warning("%s", err)
            await asyncio.sleep(300)
            continue
        except Exception:
            log.exception("%s turn failed", role)
            worked = False
            await asyncio.sleep(30)
        await asyncio.sleep(1 if worked else settings.POLL_S)


async def once():
    from . import feeds
    from .roles import ROLES, summary
    bb = Blackboard()
    log.info("public data: %s", feeds.refresh(bb))
    bb.run("UPDATE sw_findings SET used=1")
    settings.SCOUT_EVERY_S = 0
    await ROLES["scout"](bb)
    for _ in range(3 + 2 * settings.MAX_ROUNDS):
        if not any([await ROLES[r](bb) for r in ("strategist", "designer", "tester")]):
            break
    log.info("totals %s, Claude cost 24 h $%.2f", summary(bb), bb.claude_cost_24h())


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("claude_agent_sdk").setLevel(logging.WARNING)
    role = sys.argv[1] if len(sys.argv) == 2 else ""
    if role in settings.AGENT_ROLES or role == "once":
        # Agents never need these, so they are gone before any Claude process starts.
        for name in settings.SECRETS_AGENTS_MUST_NOT_SEE:
            os.environ.pop(name, None)
        asyncio.run(once() if role == "once" else agent_loop(role))
    elif role == "feeds":
        from . import feeds
        feeds.loop(Blackboard())
    elif role == "console":
        from . import console
        console.serve()
    elif role == "executor":
        from ground.client import Client

        from . import executor
        bb = Blackboard()
        while True:
            executor.step(bb, Client)
            time.sleep(1)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
