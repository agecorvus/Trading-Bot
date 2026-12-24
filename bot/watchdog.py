"""Watchdog: when panel.salud() reports a stopped or hung bot, restart that service (at most 3 times per 6 h per bot)
and leave an incident file with the log tail, so a human or an AI agent can diagnose what a restart did not fix.

    problems -> fix(problems, state)   returns a list of human-readable actions taken
Never touches anything but the systemd user service of the affected bot. Never edits code or config.
"""
import os
import re
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INC = os.path.join(ROOT, "trader", "state", "incidents")
MAX_RESTARTS = 3
WINDOW = 6 * 3600
KNOWN = {"trading-bot", "crypto-bot", "trend-bot", "coordinator-bot"}


def ignored():
    """Services listed (one per line) in trader/state/watchdog-ignore are left alone, e.g. a bot you stopped on purpose."""
    try:
        with open(os.path.join(ROOT, "trader", "state", "watchdog-ignore"), encoding="utf-8") as fh:
            return {x.strip() for x in fh if x.strip()}
    except OSError:
        return set()


def service_of(problem):
    m = re.match(r"([a-z-]+):", problem)
    return m.group(1) if m and m.group(1) in KNOWN else None


def _tail(path, n=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except OSError:
        return "(no log)"


def incident(service, problem, restarted):
    os.makedirs(INC, exist_ok=True)
    short = service.replace("-bot", "").replace("trading", "bot")
    name = os.path.join(INC, "%s-%s.md" % (time.strftime("%Y%m%d-%H%M%S"), service))
    with open(name, "w", encoding="utf-8") as fh:
        fh.write("# Incident: %s\n\n- problem: %s\n- restarted by watchdog: %s\n\n## log tail\n```\n%s```\n\n## stderr tail\n```\n%s```\n"
                 % (service, problem, restarted, _tail(os.path.join(ROOT, "logs", short + ".log")),
                    _tail(os.path.join(ROOT, "logs", short + "-stderr.log"), 20)))
    return name


def fix(problems, state, now=None, runner=subprocess.run):
    now = now or time.time()
    hist = state.setdefault("restarts", {})
    actions = []
    for p in problems:
        svc = service_of(p)
        if not svc or svc in ignored():
            continue
        recent = [t for t in hist.get(svc, []) if now - t < WINDOW]
        if len(recent) >= MAX_RESTARTS:
            incident(svc, p, False)
            actions.append("%s: %d restarts in 6 h did not fix it; incident file written, needs a human/agent" % (svc, len(recent)))
            hist[svc] = recent
            continue
        runner(["systemctl", "--user", "restart", svc + ".service"], capture_output=True, text=True)
        recent.append(now)
        hist[svc] = recent
        incident(svc, p, True)
        actions.append("%s restarted (%s)" % (svc, p.split(": ", 1)[-1]))
    return actions
