"""Everything configurable comes from the environment, so the same image runs every role."""
import os


def num(name, default):
    return float(os.environ.get(name, default))


MODEL = os.environ.get("SWARM_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("SWARM_EFFORT", "low")
TURN_BUDGET_USD = num("SWARM_TURN_BUDGET_USD", 0.75)      # Claude cost cap for one agent turn
DAILY_BUDGET_USD = num("SWARM_DAILY_BUDGET_USD", 20)      # Claude cost cap for the whole swarm, last 24 h
SCOUT_EVERY_S = num("SWARM_SCOUT_EVERY_S", 600)
POLL_S = num("SWARM_POLL_S", 5)
MAX_ROUNDS = int(num("SWARM_MAX_ROUNDS", 3))              # Designer/Tester rounds per goal

LIVE = os.environ.get("SWARM_LIVE") == "1"                # off: the Executor only previews
AUTO_APPROVE = os.environ.get("SWARM_AUTO_APPROVE") == "1"  # on: a plan that passed every test needs no click
VETO_S = num("SWARM_VETO_S", 120)                          # time the owner has to reject before an automatic start
MAX_PLAN_USD = num("SWARM_MAX_PLAN_USD", 500_000)         # in-game dollars, one plan
TOTAL_CAP_USD = num("SWARM_TOTAL_CAP_USD", 500_000)       # in-game dollars, all live plans together
PLAN_TTL_S = num("SWARM_PLAN_TTL_S", 1800)                # prices and debris move, so approvals expire

CONSOLE_HOST = os.environ.get("SWARM_CONSOLE_HOST", "127.0.0.1")
CONSOLE_PORT = int(num("SWARM_CONSOLE_PORT", 8080))
OWNER_KEY = os.environ.get("SWARM_OWNER_KEY", "")         # required to approve, reject or comment

AGENT_ROLES = ("scout", "strategist", "designer", "tester")
SECRETS_AGENTS_MUST_NOT_SEE = ("SPACERACE_API_TOKEN", "SWARM_OWNER_KEY")
