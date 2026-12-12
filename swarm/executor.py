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
    return None


def preview(mission):
    return [{"step": s["name"], "up_to_usd": s["spend"],
             "actions": [{k: v for k, v in a.items() if k != "source"} for a in s["actions"]]} for s in mission["steps"]]


def tell(bb, plan_id, en, zh, title_en, title_zh):
    bb.add("messages", kind="execution", plan_id=plan_id, title_en=title_en, title_zh=title_zh, body_en=en, body_zh=zh)


def step(bb, make_client):
    """Advance one approved plan. Returns True when something happened."""
    plan = bb.one("SELECT * FROM sw_plans WHERE status IN ('approved','executing') ORDER BY id LIMIT 1")
    if not plan:
        return False
    pid, mission = plan["id"], json.loads(plan["mission"])
    if plan["status"] == "approved":
        reason = refuse_reason(bb, plan)
        if reason:
            bb.run("UPDATE sw_plans SET status='refused' WHERE id=?", pid)
            tell(bb, pid, f"Plan {pid} was not run: {reason}.", f"方案 {pid} 没有执行。原因：{reason}。",
                 "Plan refused", "方案被拒绝执行")
            return True
        if not settings.LIVE:
            log.info("PREVIEW plan %s\n%s", pid, json.dumps(preview(mission), indent=1))
            bb.run("UPDATE sw_plans SET status='previewed' WHERE id=?", pid)
            tell(bb, pid, f"Plan {pid} was checked and previewed. Live mode is off, so nothing was sent or spent.",
                 f"方案 {pid} 已检查并预演。实际执行模式没有打开，所以没有发送任何操作，也没有花钱。",
                 "Preview finished", "预演完成")
            return True
        bb.store.put(f"approval:{mission['id']}", {"digest": plan["digest"], "max_spend_usd": plan["cap_usd"]})
        bb.run("UPDATE sw_plans SET status='executing', live=1 WHERE id=?", pid)
    try:
        status = Daemon(bb.store, make_client(), mission, live=True).tick()
    except Halt as err:
        bb.run("UPDATE sw_plans SET status='halted' WHERE id=?", pid)
        tell(bb, pid, f"Plan {pid} stopped and needs a person: {err}", f"方案 {pid} 已停止，需要人工处理：{err}",
             "Execution stopped", "执行已停止")
        return True
    if status is None:
        bb.run("UPDATE sw_plans SET status='done' WHERE id=?", pid)
        tell(bb, pid, f"Plan {pid} finished; every step has a receipt.", f"方案 {pid} 已完成，每一步都有回执。",
             "Plan finished", "方案已完成")
    else:
        log.info("plan %s %s", pid, status)
    return True
