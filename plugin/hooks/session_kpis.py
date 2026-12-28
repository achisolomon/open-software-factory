"""SessionStart (startup, resume) and SessionEnd hook: write the KPIs of every session that changed, in the background.

Starts scripts/session-kpis, which appends to <state>/kpi/sessions.jsonl. Runs only when the user turned the daily retro
on (<state>/retro-auto), and never inside a headless retro run. Prints nothing and never blocks the session.
"""

import os
import subprocess
import sys


def main():
    try:
        import overlay
        state = overlay.state_dir()
        if os.environ.get("RETRO_HEADLESS") or not (state / overlay.AUTO_FILE).is_file():
            return 0
        subprocess.Popen([sys.executable, str(overlay.PLUGIN_ROOT / "scripts" / "session-kpis")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(state), start_new_session=True)
    except Exception:  # never block a session over a KPI row
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
