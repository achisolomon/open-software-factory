"""RF-17 (F-3): the owner's goal end to end. Two made-up projects go through prepare, validate, assemble, the KPI store,
retro-check trend and retro-digest, so a seam break between the fixes of 0.12.1 fails here. Offline: no model, no network."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from test_retro_meeting import SCRIPTS, TODAY, DAY, dispatch_row, load, reply

END = datetime.datetime.fromisoformat(f"{DAY}T10:00:00+00:00")
LEAD = "team-lead"
ROLES = ("software-developer", "software-architect", "security-engineer", "test-automation-engineer",
         "devops-engineer", "product-manager", "project-manager", "ux-ui-designer")
BAD_JSON, BAD_KPI = "product-manager", "ux-ui-designer"  # the two roles whose replies are refused
FREE_TEXT_BLOCK = "Blocked: touching the thing"


def when(days_back, hours=0):
    return (END - datetime.timedelta(days=days_back) + datetime.timedelta(hours=hours)).isoformat()


def make_scan(project, days, questions, attention, dispatches=None, hook_blocks=None):
    return {"project": str(project), "window": {"since": when(days), "until": when(0)}, "headline": {},
            "scorecard": {"questions": {"value": questions}, "attention_min": {"value": attention}},
            "hook_blocks": hook_blocks or {}, "dispatches": dispatches or {}}


class RetroGoalEndToEnd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.state = self.base / "state"
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state),
                                           "CLAUDE_PROJECTS_DIR": str(self.base / "no-sessions")})
        env.start()
        self.addCleanup(env.stop)
        self.meet, self.digest = load("retro-meeting"), load("retro-digest")
        self.store = self.meet.kpi_store
        self.root = self.plugin_root("plugin", ROLES)
        self.notes, self.shop = self.base / "acme-notes", self.base / "acme-shop"
        self.scans = [self.write_scan(self.notes, 3, 2, {
            "software-factory:software-developer": dispatch_row(3), "software-factory:software-architect": dispatch_row(2),
            "software-factory:security-engineer": dispatch_row(1), "software-factory:test-automation-engineer": dispatch_row(1),
            "software-factory:devops-engineer": dispatch_row(1), "other-plugin:software-developer": dispatch_row(100),
            "Explore": dispatch_row(7)}, {"shell-chain": 3, FREE_TEXT_BLOCK: 2}),
            self.write_scan(self.shop, 1, 1, {
                "software-developer": dispatch_row(4), "software-architect": dispatch_row(3), "product-manager": dispatch_row(2),
                "project-manager": dispatch_row(1), "ux-ui-designer": dispatch_row(1)}, {"shell-chain": 2})]
        self.seed_store()
        self.meeting = self.state / "retros" / DAY / "_meeting"

    # ---- fixture ----

    def plugin_root(self, name, roles):
        root = self.base / name
        (root / "agents").mkdir(parents=True)
        (root / "reference").mkdir()
        (root / "reference" / "handoff-contract.md").write_text("# C\n\n## Goal\n\nExcel on the KPIs. More text.\n")
        for stem in (LEAD, "retro", "triage-classifier", *roles):
            (root / "agents" / f"{stem}.md").write_text("---\nname: x\n---\n")
        return root

    def write_scan(self, project, questions, attention, dispatches, hook_blocks):
        project.mkdir()
        folder = self.state / "retros" / DAY / project.name
        folder.mkdir(parents=True)
        (folder / "due.json").write_text(json.dumps([str(project)]))
        path = folder / f"{project.name}.json"
        path.write_text(json.dumps(make_scan(project, 1, questions, attention, dispatches, hook_blocks)))
        return str(path)

    def stored(self, project, kind, days_back, span, questions, attention, at, drop_window=False):
        scan = make_scan(project, span, questions, attention)
        scan["window"] = {"since": when(days_back + span), "until": when(days_back)}
        record = dict(self.store.make_record(scan, kind), at=at)
        if drop_window:  # a 0.12.0 row has no window_days
            del record["window_days"]
        self.store.append(record)

    def seed_store(self):
        weekly, noon = "2026-12-05T09:00:00+00:00", "2026-12-05T08:00:00+00:00"
        for n, back, q, a in ((self.notes, 14, 60, 40), (self.notes, 7, 50, 35), (self.notes, 0, 30, 20),
                              (self.shop, 7, 20, 15), (self.shop, 0, 10, 10)):
            self.stored(n, "week", back, 7, q, a, weekly)
        self.stored(self.notes, "week", 6, 7, 999, 999, weekly, drop_window=True)  # must be ignored
        self.stored(self.notes, "daily", 0, 1, 3, 2, noon)
        self.stored(self.shop, "daily", 0, 1, 1, 1, noon)

    def quiet(self, fn, *args, **kw):
        """Run a meeting step in process: it prints nothing and warns of no corrupt store line (F-14)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = fn(*args, **kw)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn("skipped corrupt line", err.getvalue())
        return result

    def run_script(self, name, *args):
        done = subprocess.run([sys.executable, str(SCRIPTS / name), *args], capture_output=True, text=True, env=os.environ.copy())
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def prepare(self, meeting=None, root=None, scans=None):
        meeting = meeting or self.meeting
        return self.quiet(self.meet.prepare, DAY, scans or self.scans, root or self.root, meeting, today=TODAY)

    def reply_text(self, role, invalid=None):
        if invalid == "not-json":
            return "I think it went well"
        kpi = "no-such-kpi" if invalid == "bad-kpi" else "questions"
        return json.dumps(reply(improvement={"text": f"Name the facts file in every {role} brief.", "kpi": kpi, "expected": "down"}))

    def validate_all(self, roles=None, meeting=None):
        meeting = meeting or self.meeting
        for role in roles if roles is not None else (LEAD, *ROLES):
            invalid = {BAD_JSON: "not-json", BAD_KPI: "bad-kpi"}.get(role)
            self.quiet(self.meet.validate, meeting, role, self.reply_text(role, invalid))

    def assemble(self, meeting=None):
        meeting = meeting or self.meeting
        lead = f"## {self.meet.DISCUSSED}\nWe met.\n## {self.meet.ISSUES}\nBriefs miss the facts file.\n"
        (meeting / "work").mkdir(exist_ok=True)
        (meeting / "work" / "meeting.md").write_text(lead)
        return self.quiet(self.meet.assemble, DAY, meeting, lambda _path: True)

    def held(self):
        self.prepare()
        self.validate_all()
        return self.assemble()

    def json_in(self, *parts):
        return json.loads(self.meeting.joinpath(*parts).read_text())

    # ---- steps 1 and 2: prepare, validate ----

    def test_prepare_invites_the_lead_and_the_eight_roles_and_sums_scoped_and_bare_dispatches(self):
        self.prepare()
        invited = self.json_in("roles.json")["invited"]
        self.assertEqual(sorted(invited), sorted([LEAD, *ROLES]))
        for role in invited:
            self.assertTrue((self.meeting / "inputs" / f"{role}.json").is_file(), role)
        dispatched = {role: self.json_in("inputs", f"{role}.json")["dispatch"]["n"] for role in ROLES}
        self.assertEqual(dispatched, {"software-developer": 7, "software-architect": 5, "security-engineer": 1,
                                      "test-automation-engineer": 1, "devops-engineer": 1, "product-manager": 2,
                                      "project-manager": 1, "ux-ui-designer": 1})

    def test_prepare_takes_this_and_last_week_from_the_week_rows_not_from_the_daily_row_or_the_0_12_0_row(self):
        self.prepare()
        kpis = self.json_in("inputs", "software-developer.json")["kpis"]
        self.assertEqual((kpis["window"], kpis["this_until"], kpis["last_until"]), ("7 days", DAY, "2026-11-28"))
        self.assertEqual((kpis["this"]["attention"]["questions"], kpis["this"]["attention"]["attention_min"]), (40, 30))
        self.assertEqual((kpis["last"]["attention"]["questions"], kpis["last"]["attention"]["attention_min"]), (70, 50))
        self.assertEqual(self.json_in("kpis.json")["questions"], 4)  # today's scans, a different source than the week rows

    def test_hook_blocks_reach_the_lead_as_fixed_words_with_free_text_counted_as_other(self):
        self.prepare()
        blocks = self.json_in("inputs", f"{LEAD}.json")["team_lead"]["hook_blocks"]
        self.assertEqual(blocks, {"shell-chain": 5, "other": 2})

    def test_validate_accepts_seven_refuses_two_with_their_kind_and_refuses_the_scoped_name(self):
        self.prepare()
        kinds = {}
        for role in (LEAD, *ROLES):
            invalid = {BAD_JSON: "not-json", BAD_KPI: "bad-kpi"}.get(role)
            kinds[role] = self.quiet(self.meet.validate, self.meeting, role, self.reply_text(role, invalid))
        self.assertEqual({r: k for r, k in kinds.items() if k}, {BAD_JSON: "not-json", BAD_KPI: "bad-kpi"})
        self.assertEqual(sum(1 for k in kinds.values() if k is None), 7)
        with self.assertRaises(self.meet.MeetingError):  # RF-01: a reply is recorded under the bare role only
            self.meet.validate(self.meeting, "software-factory:software-developer", self.reply_text("software-developer"))

    # ---- step 3: assemble ----

    def test_assemble_hears_exactly_the_replies_on_disk_and_names_the_two_that_were_not(self):
        self.assertEqual(self.held(), ("partial", None))
        on_disk = sorted(p.stem for p in (self.meeting / "replies").glob("*.json") if "rejected" not in json.loads(p.read_text()))
        roles = self.json_in("roles.json")
        self.assertEqual((len(on_disk), sorted(roles["heard"])), (7, on_disk))
        self.assertEqual(sorted(map(tuple, roles["not_heard"])), [(BAD_JSON, "not-json"), (BAD_KPI, "bad-kpi")])
        self.assertEqual(roles["heard_active"], 6)  # the six heard roles that had a dispatch; the lead has none
        self.assertEqual(self.json_in("status.json"), {"state": "partial", "reason": None})
        heard_line = re.search(r"^Heard: (.*?)\. Not heard", (self.meeting / "minutes.md").read_text(), re.M).group(1)
        self.assertEqual(sorted(heard_line.split(", ")), on_disk)

    def test_a_meeting_with_only_the_lead_is_partial_with_no_roles(self):
        meeting = self.state / "retros" / DAY / "_meeting-lead-only"
        self.prepare(meeting=meeting)
        self.validate_all(roles=(LEAD,), meeting=meeting)
        self.assertEqual(self.assemble(meeting), ("partial", "no-roles"))
        self.assertEqual(json.loads((meeting / "status.json").read_text()), {"state": "partial", "reason": "no-roles"})

    # ---- step 4: trend ----

    def test_trend_on_the_week_scan_holds_the_seven_day_rows_only(self):
        for project, this, previous in ((self.notes, 30, [60, 50, 30]), (self.shop, 10, [20, 10])):
            folder = self.state / "retros" / DAY / project.name
            week = make_scan(project, 7, this, this)
            week["scorecard"].pop("attention_min")
            (folder / f"{project.name}-week.json").write_text(json.dumps(week))
            out = json.loads(self.run_script("retro-check", "trend", "--project", str(project), "--metrics",
                                             str(folder / f"{project.name}-week.json")))
            # the run's own week row is already stored, so it ends the list; the 0.12.0 row (999) and the daily row are absent
            self.assertEqual(out["questions"], {"this_week": this, "previous": previous, "plateau": False}, project.name)

    # ---- step 5: digest ----

    def test_digest_shows_the_daily_numbers_and_the_week_rows_do_not_count_as_a_day(self):
        self.held()
        snap = self.digest.load_periods(self.state, DAY)[1]
        self.assertEqual((snap["projects"], snap["groups"]["attention"]["questions"], snap["groups"]["attention"]["attention_min"]),
                         (2, 4, 3))
        self.assertEqual(snap["week"][0]["groups"]["attention"]["questions"], 40)
        built = self.run_script("retro-digest", "build", "--day", DAY).strip()
        self.assertEqual(built, str(self.state / "digest" / DAY / "digest.html"))
        self.assertTrue(Path(built).is_file())

    # ---- step 6: idempotence ----

    def test_assemble_again_changes_nothing_and_two_assembles_at_once_add_no_duplicate(self):
        self.held()
        files = [self.store.meetings_file(), self.store.store_file()]
        before = [f.read_bytes() for f in files]
        self.assertEqual(self.assemble(), ("partial", None))
        self.assertEqual([f.read_bytes() for f in files], before)
        barrier, failures = threading.Barrier(2), []

        def again():
            try:
                barrier.wait()
                self.meet.assemble(DAY, self.meeting, lambda _path: True)
            except Exception as err:  # collected so the test reports it from the main thread
                failures.append(err)

        threads = [threading.Thread(target=again) for _ in range(2)]
        out, err = io.StringIO(), io.StringIO()
        # redirect is process-wide, so it wraps the whole thread run, not each thread
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn("skipped corrupt line", err.getvalue())
        self.assertEqual(failures, [])
        self.assertEqual([f.read_bytes() for f in files], before)
        ids = [c["id"] for c in self.store.read_commitments()]
        self.assertEqual((len(ids), len(set(ids))), (7, 7))
        self.assertFalse([i for i in ids if i.endswith("-2")])

    def test_a_different_text_from_the_same_role_is_a_second_commitment(self):
        self.held()
        self.store.append_commitment(DAY, "software-developer", "A new promise.", "questions", "down", 4, "brain")
        self.assertEqual(sum(1 for c in self.store.read_commitments() if c["id"].endswith("software-developer-2")), 1)

    # ---- step 8: every roster role invited ----

    def test_a_roster_one_over_the_cap_invites_the_idle_ones_last_and_counts_the_active_roles_heard(self):
        cap = self.meet.MAX_ROLES
        names = [f"role-{n:02d}" for n in range(1, cap + 2)]
        root = self.plugin_root("roster", names)
        scan = self.base / "roster-scan.json"
        scan.write_text(json.dumps(make_scan(self.notes, 1, 3, 2, {"software-factory:role-05": dispatch_row(2)})))
        meeting = self.state / "retros" / DAY / "_meeting-roster"
        self.prepare(meeting=meeting, root=root, scans=[str(scan)])
        roles = json.loads((meeting / "roles.json").read_text())
        self.assertEqual(roles["invited"], [LEAD, "role-05", *[n for n in names if n != "role-05"][:cap - 1]])
        self.assertEqual(roles["not_heard"], [[names[-1], "over-cap"]])
        self.assertIsNone(json.loads((meeting / "inputs" / "role-01.json").read_text())["dispatch"])
        self.validate_all(roles=(LEAD, "role-05", "role-01"), meeting=meeting)
        self.assemble(meeting)
        self.assertEqual(json.loads((meeting / "roles.json").read_text())["heard_active"], 1)


if __name__ == "__main__":
    unittest.main()
