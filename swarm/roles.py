"""When each agent wakes up. Plain code checks for work first, so an idle swarm costs nothing."""
import json
import time

from . import agents, settings

BUSY = "('designing','testing','tested')"


async def scout(bb):
    last = bb.one("SELECT MAX(at) t FROM sw_runs WHERE role='scout'")["t"] or 0
    if not bb.snapshot("catalog") or time.time() - last < settings.SCOUT_EVERY_S:
        return False
    await agents.run_agent(bb, "scout", agents.SCOUT, agents.scout_tools(bb), "Scout all ten industries now.")
    return True


async def strategist(bb):
    if not bb.snapshot("catalog"):
        return False
    tools = agents.strategist_tools(bb)
    ready = bb.one("SELECT * FROM sw_goals WHERE status='tested' ORDER BY id LIMIT 1")
    if ready:
        before = bb.one("SELECT COALESCE(MAX(id),0) m FROM sw_messages")["m"]
        await agents.run_agent(bb, "strategist", agents.STRATEGIST, tools, (
            f"Goal {ready['id']} has finished testing. Read its results. If a design passed, propose the best one to the "
            "owner with propose_plan. If none passed, use report_to_owner to explain why, what would have to change, and "
            "what you recommend meanwhile. Do not set a new goal in this turn."))
        told = bb.one("SELECT COALESCE(MAX(id),0) m FROM sw_messages")["m"] > before
        bb.run("UPDATE sw_goals SET status=? WHERE id=? AND status='tested'", "reported" if told else "unreported",
               ready["id"])
        return True
    notes = bb.rows("SELECT id FROM sw_owner_notes WHERE used=0")
    fresh = bb.rows("SELECT id FROM sw_findings WHERE used=0")
    waiting = bb.one(f"SELECT 1 FROM sw_goals WHERE status IN {BUSY}")
    plan = bb.one("SELECT 1 FROM sw_plans WHERE status IN ('waiting','approved','executing')")
    if not notes and not fresh:
        return False
    prompt = ("Read the situation. "
              + ("Answer every new owner note with report_to_owner. " if notes else "")
              + ("Update your view of all ten industries with brief_industries, then send the owner one short message on "
                 "what stands out, including our cash and spacecraft. Do not send a separate message about designs. " if fresh else "")
              + ("A goal or plan is already in progress, so do not set another." if waiting or plan else
                 "Set one goal for the Designer if a satellite is worth designing now."))
    if await agents.run_agent(bb, "strategist", agents.STRATEGIST, tools, prompt):
        bb.run(f"UPDATE sw_owner_notes SET used=1 WHERE id IN ({','.join(str(n['id']) for n in notes) or 'NULL'})")
        bb.run(f"UPDATE sw_findings SET used=1 WHERE id IN ({','.join(str(f['id']) for f in fresh) or 'NULL'})")
    return True


async def designer(bb):
    goal = bb.one("SELECT * FROM sw_goals WHERE status='designing' ORDER BY id LIMIT 1")
    if not goal:
        return False
    await agents.run_agent(bb, "designer", agents.DESIGNER, agents.designer_tools(bb, goal),
                           f"Design round {goal['round']} of {settings.MAX_ROUNDS} for goal {goal['id']}.")
    made = bb.one("SELECT COUNT(*) n FROM sw_designs WHERE goal_id=? AND status='new'", goal["id"])["n"]
    bb.run("UPDATE sw_goals SET status=? WHERE id=?", "testing" if made else "tested", goal["id"])
    return True


async def tester(bb):
    goal = bb.one("SELECT * FROM sw_goals WHERE status='testing' ORDER BY id LIMIT 1")
    if not goal:
        return False
    await agents.run_agent(bb, "tester", agents.TESTER, agents.tester_tools(bb, goal),
                           f"Test every waiting design for goal {goal['id']}.")
    left = bb.one("SELECT COUNT(*) n FROM sw_designs WHERE goal_id=? AND status='new'", goal["id"])["n"]
    if left:
        fails = (bb.store.get(f"tester-fails:{goal['id']}") or 0) + 1
        bb.store.put(f"tester-fails:{goal['id']}", fails)
        if fails < 3:
            return True            # the next pass tests what is left
    passed = bb.one("SELECT COUNT(*) n FROM sw_designs WHERE goal_id=? AND status='passed'", goal["id"])["n"]
    if passed or left or goal["round"] >= settings.MAX_ROUNDS:
        bb.run("UPDATE sw_goals SET status='tested' WHERE id=?", goal["id"])
    else:
        bb.run("UPDATE sw_goals SET status='designing', round=round+1 WHERE id=?", goal["id"])
    return True


ROLES = {"scout": scout, "strategist": strategist, "designer": designer, "tester": tester}


def summary(bb):
    return json.dumps({t: bb.one(f"SELECT COUNT(*) n FROM sw_{t}")["n"] for t in
                       ("findings", "briefs", "goals", "designs", "tests", "plans", "messages")})
