"""The only process that can spend. Plain code, no AI. Previews unless SWARM_LIVE=1."""
import json
import logging
import time

from ground.daemon import Daemon, Halt, digest

from . import settings

log = logging.getLogger("executor")


def refuse_reason(bb, plan):
    """Why this plan may not run, or None. Every rule is checked again here, whatever the agents wrote."""
    said = bb.one("SELECT * FROM sw_decisions WHERE plan_id=? ORDER BY id DESC LIMIT 1", plan["id"])
    mission = json.loads(plan["mission"])
    if not said or said["decision"] != "approve":
        return "the owner has not approved it"
    if not said["digest"] == plan["digest"] == digest(mission):
        return "the action list changed after approval"
    if time.time() - plan["at"] > settings.PLAN_TTL_S:
        return "the plan is too old; prices and debris have moved"
    if not mission["max_spend_usd"] <= plan["cap_usd"] <= settings.MAX_PLAN_USD:
        return "over the spend cap for one plan"
    used = bb.one("SELECT COALESCE(SUM(cap_usd),0) c FROM sw_plans WHERE live=1 AND id<>?", plan["id"])["c"]
    if used + plan["cap_usd"] > settings.TOTAL_CAP_USD:
        return f"over the total spend cap (${used:,.0f} already committed)"
    if settings.LIVE and (bb.cash() or 0) < plan["cap_usd"]:
        return "we do not have enough cash"
    return None


def standing_approval(bb):
    """With SWARM_AUTO_APPROVE=1 the owner has approved in advance; every check in refuse_reason still applies."""
    plan = bb.one("SELECT * FROM sw_plans WHERE status='waiting' ORDER BY id LIMIT 1")
    if not settings.AUTO_APPROVE or bb.store.get("swarm:paused") or not plan:
        return
    if time.time() - plan["at"] < settings.VETO_S:
        return
    bb.add("decisions", plan_id=plan["id"], digest=plan["digest"], decision="approve",
           note="automatic: the owner turned on standing approval")
    bb.run("UPDATE sw_plans SET status='approved' WHERE id=?", plan["id"])


def preview(mission):
    return [{"step": s["name"], "up_to_usd": s["spend"],
             "actions": [{k: v for k, v in a.items() if k != "source"} for a in s["actions"]]} for s in mission["steps"]]


def tell(bb, plan_id, title, body):
    bb.add("messages", kind="execution", plan_id=plan_id, title_en=title, body_en=body)


def step(bb, make_client):
    """Advance one approved plan. Returns True when something happened."""
    standing_approval(bb)
    plan = bb.one("SELECT * FROM sw_plans WHERE status IN ('approved','executing') ORDER BY id LIMIT 1")
    if not plan or (plan["status"] == "approved" and bb.store.get("swarm:paused")):
        return False            # a pause never interrupts a flight that has started
    pid, mission = plan["id"], json.loads(plan["mission"])
    if plan["status"] == "approved":
        reason = refuse_reason(bb, plan)
        if reason:
            bb.run("UPDATE sw_plans SET status='refused' WHERE id=?", pid)
            tell(bb, pid, "Plan refused", f"Plan {pid} was not run: {reason}.")
            return True
        if not settings.LIVE:
            log.info("PREVIEW plan %s\n%s", pid, json.dumps(preview(mission), indent=1))
            bb.run("UPDATE sw_plans SET status='previewed' WHERE id=?", pid)
            tell(bb, pid, "Preview finished", f"Plan {pid} was checked and previewed. Live mode is off, so nothing was sent or spent.")
            return True
        bb.store.put(f"approval:{mission['id']}", {"digest": plan["digest"], "max_spend_usd": plan["cap_usd"]})
        bb.run("UPDATE sw_plans SET status='executing', live=1 WHERE id=?", pid)
    try:
        status = Daemon(bb.store, make_client(), mission, live=True).tick()
    except Halt as err:
        bb.run("UPDATE sw_plans SET status='halted' WHERE id=?", pid)
        tell(bb, pid, "Execution stopped", f"Plan {pid} stopped and needs a person: {err}")
        return True
    if status is None:
        bb.run("UPDATE sw_plans SET status='done' WHERE id=?", pid)
        tell(bb, pid, "Plan finished", f"Plan {pid} finished; every step has a receipt.")
    else:
        log.info("plan %s %s", pid, status)
    return True
