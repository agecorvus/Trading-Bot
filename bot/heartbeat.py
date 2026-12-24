"""Heartbeat files: each bot touches one every loop turn, so a hung bot (alive in systemd but stuck) is detectable
even when it has nothing to log. Used by panel.salud() and the coordinator's watchdog."""
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(ROOT, "trader", "state")


def _path(name):
    return os.path.join(DIR, "heartbeat-%s" % name)


def beat(name):
    try:
        os.makedirs(DIR, exist_ok=True)
        with open(_path(name), "w") as fh:
            fh.write(str(int(time.time())))
    except OSError:
        pass


def age_min(name, now=None):
    """Minutes since the last beat, or None if the bot never beat."""
    try:
        return ((now or time.time()) - os.path.getmtime(_path(name))) / 60
    except OSError:
        return None
