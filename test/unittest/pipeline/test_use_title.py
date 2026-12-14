"""Owner title pick ("use title") and forced replace-when-equal, on the REAL scan of a 1964 TV special.

No ffmpeg needed: ripping is stubbed at Pipeline._rip_verify_stage and the library at library.build_library, so these
tests exercise the real planning, answer-file, validation and approval-policy code only.
"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import test_dashboard_issues as tdi  # noqa: E402  (same directory; modules, not classes, so nothing is collected twice)
import test_dashboard_server as tds  # noqa: E402
import test_pipeline as tp  # noqa: E402

from arm_pipeline import __main__ as cli_main  # noqa: E402
from arm_pipeline import operator as ops  # noqa: E402
from arm_pipeline import pipeline as pl  # noqa: E402
from arm_pipeline.config import Config  # noqa: E402
from arm_pipeline.dashboard import issues  # noqa: E402
from arm_pipeline.events import EventLog  # noqa: E402
from arm_pipeline.ledger import Ledger, Record  # noqa: E402
from arm_policy import decision, makemkv_scan, quality  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "policy", "fixtures", "rudolph_1964_bd_scan.txt")
FP = "378cffe24f96a175"
TITLE = "Rudolph the Red-Nosed Reindeer"
FOLDER = f"{TITLE} (1964)"
IDENT = {"title": TITLE, "year": 1964, "tmdb_id": 13382, "runtime_min": 52, "original_language": "en"}


def fixture_text():
    with open(FIXTURE, encoding="utf-8") as fh:
        return fh.read()


class RudolphTmdb:
    configured = True

    def __init__(self, details=True):
        self.details = details
        self.gets = []

    def identify(self, title, year, runtime):
        return decision.Identity(TITLE, 1964, 52, "en", 13382, "high")

    def _get(self, path, params):
        self.gets.append(path)
        if not self.details:
            raise RuntimeError("TMDb down")
        return {"runtime": 52, "original_language": "en"}


class StateCase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        r = self.td.name
        for d in ("movies", "scratch", "state"):
            os.makedirs(os.path.join(r, d))
        self.cfg = Config(movies_dir=os.path.join(r, "movies"), scratch_dir=os.path.join(r, "scratch"),
                          state_dir=os.path.join(r, "state"))
        self.led = Ledger(self.cfg.state_path)

    def write_scan(self, fp=FP):
        d = os.path.join(self.cfg.state_path, "scans")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, fp + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(fixture_text())

    def put_waiting(self, plan, fp=FP, state="awaiting_identity"):
        self.led.set_state(fp, state, "m", plan=plan)

    def answer_path(self, fp=FP):
        return os.path.join(self.cfg.state_path, "identify", fp + ".json")

    def answer(self, fp=FP):
        with open(self.answer_path(fp)) as fh:
            return json.load(fh)


# --------------------------------------------------------------------------- operator.use_title
class UseTitleOperatorTests(StateCase):
    def test_writes_the_identity_and_the_title(self):
        self.write_scan()
        self.put_waiting({"action": "ask", "identity": dict(IDENT)})
        r = ops.use_title(self.cfg, self.led, FP, 0)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.answer(), dict(IDENT, title_index=0))
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.answer_path())) if n.startswith(".tmp")], [])

    def test_replace_flag(self):
        self.write_scan()
        self.put_waiting({"action": "ask", "identity": dict(IDENT)})
        self.assertTrue(ops.use_title(self.cfg, self.led, FP, 1, replace=True)["ok"])
        self.assertEqual(self.answer(), dict(IDENT, title_index=1, decision="replace"))

    def test_old_plan_identity_without_tmdb_fields(self):
        self.write_scan()
        self.put_waiting({"action": "ask", "identity": {"title": TITLE, "year": 1964}})
        self.assertTrue(ops.use_title(self.cfg, self.led, FP, 0)["ok"])
        self.assertEqual(self.answer(), {"title": TITLE, "year": 1964, "title_index": 0})

    def test_refusals(self):
        self.write_scan()
        self.assertFalse(ops.use_title(self.cfg, self.led, "nothex", 0)["ok"])
        self.assertFalse(ops.use_title(self.cfg, self.led, FP, 0)["ok"])                       # unknown disc
        for st in ("awaiting_approval", "failed", "skipped", "ripping"):
            self.put_waiting({"action": "ask", "identity": dict(IDENT)}, state=st)
            self.assertFalse(ops.use_title(self.cfg, self.led, FP, 0)["ok"], st)
        for plan in ({"action": "ask"}, {"action": "ask", "identity": None},
                     {"action": "ask", "identity": {"title": TITLE}}, {"action": "ask", "identity": {"year": 1964}}):
            self.put_waiting(plan)
            self.assertFalse(ops.use_title(self.cfg, self.led, FP, 0)["ok"], plan)
        self.put_waiting({"action": "ask", "identity": dict(IDENT)})
        for bad in (True, False, None, "0", 0.0, 1.5, -1, 7, 99, [0], {"i": 0}):
            r = ops.use_title(self.cfg, self.led, FP, bad)
            self.assertFalse(r["ok"], repr(bad))
            self.assertIn("message", r)
        self.assertFalse(os.path.exists(self.answer_path()))

    def test_refused_without_the_stored_scan(self):
        self.put_waiting({"action": "ask", "identity": dict(IDENT)})
        r = ops.use_title(self.cfg, self.led, FP, 0)
        self.assertFalse(r["ok"])
        self.assertFalse(os.path.exists(self.answer_path()))


# --------------------------------------------------------------------------- pipeline
class UseTitlePipelineTests(StateCase):
    def setUp(self):
        super().setUp()
        self.slack, self.drive, self.log = tp.FakeSlack(), tp.FakeDrive(), []
        self.ripped = []
        self.lib = {}
        p1 = mock.patch.object(pl.Pipeline, "_rip_verify_stage",
                               lambda _self, fp, disc, plan, name, identity: self.ripped.append(plan) or "ripped")
        p2 = mock.patch.object(pl.library, "build_library", lambda cfg, title, year: self.lib)
        for p in (p1, p2):
            p.start()
            self.addCleanup(p.stop)

    def pipe(self, tmdb=None):
        return pl.Pipeline(self.cfg, notifier=self.slack, plex=tp.FakePlex(self.log), jelly=tp.FakeJelly(self.log),
                           tmdb=tmdb or RudolphTmdb(), drive=self.drive)

    def first_pass(self, p):
        self.write_scan()
        disc = makemkv_scan.parse_scan(fixture_text())
        self.led.put(Record(fingerprint=FP, state="scanning", label="RUDOLPH_UPB75", title=TITLE))
        return p._plan_and_run(FP, disc, identity_override=None)

    def test_first_pass_is_a_title_question_with_the_full_identity(self):
        p = self.pipe()
        self.assertEqual(self.first_pass(p), "awaiting-identity")
        rec = self.led.get(FP)
        self.assertEqual(rec.state, "awaiting_identity")
        self.assertEqual(rec.plan["action"], "ask")
        self.assertIn("ambiguous", " ".join(rec.plan["reasons"]))
        self.assertEqual(rec.plan["identity"], IDENT)
        self.assertIn("use-title", self.slack.joined())
        self.assertEqual(self.ripped, [])
        self.assertEqual(self.drive.ejects, 0)

    def test_owner_picks_title_0_and_it_is_ripped(self):
        p = self.pipe()
        self.first_pass(p)
        self.assertTrue(ops.use_title(self.cfg, self.led, FP, 0)["ok"])
        with mock.patch.object(pl.decision, "decide", wraps=decision.decide) as dec:
            self.assertEqual(p.resume_identity(self.led.get(FP), True), "ripped")
        kw = dec.call_args.kwargs
        self.assertEqual(kw.get("forced_title_index"), 0)
        ident = dec.call_args.args[1]
        self.assertEqual((ident.title, ident.year, ident.tmdb_id, ident.runtime_min, ident.original_language),
                         (TITLE, 1964, 13382, 52, "en"))
        plan = self.ripped[0]
        self.assertEqual((plan.action, plan.title_index), (decision.RIP_NEW, 0))
        self.assertIn("title 0 chosen by owner", plan.reasons)
        self.assertEqual(self.led.get(FP).plan["title_index"], 0)
        self.assertFalse(os.path.exists(self.answer_path()))

    def test_runtime_and_language_come_from_the_answer_when_tmdb_is_down(self):
        p = self.pipe(tmdb=RudolphTmdb(details=False))
        self.first_pass(p)
        self.assertTrue(ops.use_title(self.cfg, self.led, FP, 1)["ok"])
        with mock.patch.object(pl.decision, "decide", wraps=decision.decide) as dec:
            self.assertEqual(p.resume_identity(self.led.get(FP), True), "ripped")
        ident = dec.call_args.args[1]
        self.assertEqual((ident.runtime_min, ident.original_language), (52, "en"))
        self.assertEqual(self.ripped[0].title_index, 1)

    def test_bad_title_index_in_the_answer_file_is_ignored(self):
        p = self.pipe()
        self.first_pass(p)
        for bad in (True, "0", 99, -1, 1.0, None, [0]):
            with open(self.answer_path(), "w") as fh:
                json.dump(dict(IDENT, title_index=bad), fh)
            self.assertIsNone(p.resume_identity(self.led.get(FP), True), repr(bad))
            self.assertFalse(os.path.exists(self.answer_path()), repr(bad))
            self.assertEqual(self.led.get(FP).state, "awaiting_identity", repr(bad))
        self.assertEqual(self.ripped, [])
        self.assertIn("title", self.slack.msgs[-1])

    def test_identity_answer_without_title_index_behaves_as_before(self):
        p = self.pipe()
        self.first_pass(p)
        self.assertTrue(ops.identify(self.cfg, self.led, FP, TITLE, 1964, tmdb_id=13382)["ok"])
        with mock.patch.object(pl.decision, "decide", wraps=decision.decide) as dec:
            self.assertEqual(p.resume_identity(self.led.get(FP), True), "awaiting-identity")
        self.assertIsNone(dec.call_args.kwargs.get("forced_title_index"))

    # ---------------------------------------------------------------- F3: forced replace when equal
    def equal_library(self):
        disc = makemkv_scan.parse_scan(fixture_text())
        self.lib = {FOLDER: [(FOLDER + ".mkv", quality.from_disc_title(disc.titles[0]))]}

    def test_equal_existing_is_skipped_without_replace(self):
        self.equal_library()
        p = self.pipe()
        self.first_pass(p)
        self.assertTrue(ops.use_title(self.cfg, self.led, FP, 0)["ok"])
        self.assertEqual(p.resume_identity(self.led.get(FP), True), "skipped")
        self.assertEqual(self.led.get(FP).state, "skipped")
        self.assertEqual(self.ripped, [])

    def test_owner_replace_turns_an_equal_skip_into_a_replace_that_still_needs_approval(self):
        self.equal_library()
        for auto in (False, True):
            self.ripped.clear()
            self.cfg = Config(movies_dir=self.cfg.movies_dir, scratch_dir=self.cfg.scratch_dir,
                              state_dir=self.cfg.state_dir, auto_replace=auto)
            self.led = Ledger(self.cfg.state_path)
            p = self.pipe()
            self.first_pass(p)
            self.assertTrue(ops.use_title(self.cfg, self.led, FP, 0, replace=True)["ok"])
            self.assertEqual(p.resume_identity(self.led.get(FP), True), "ripped")
            plan = self.ripped[0]
            self.assertEqual(plan.action, decision.RIP_REPLACE, auto)
            self.assertTrue(plan.needs_approval, auto)
            self.assertEqual(plan.existing_file, FOLDER + ".mkv")
            self.assertEqual(plan.title_index, 0)
            self.assertIn("owner chose to replace despite: existing is equal on every tier", plan.reasons)
            self.assertTrue(self.led.get(FP).plan["needs_approval"])

    def test_replace_never_converts_a_skip_without_a_title_or_existing_file(self):
        p = self.pipe()
        self.first_pass(p)
        for skip in (decision.Plan(decision.SKIP, ["episodic/TV-style disc: x"]),
                     decision.Plan(decision.SKIP, ["x"], title_index=0),
                     decision.Plan(decision.SKIP, ["x"], existing_file="a.mkv")):
            self.led.set_state(FP, "awaiting_identity", "m")
            with open(self.answer_path(), "w") as fh:
                json.dump(dict(IDENT, decision="replace"), fh)
            with mock.patch.object(pl.decision, "decide", return_value=skip):
                self.assertEqual(p.resume_identity(self.led.get(FP), True), "skipped")
        self.assertEqual(self.ripped, [])


# --------------------------------------------------------------------------- CLI
class UseTitleCliTests(StateCase):
    def run_cli(self, *argv):
        with mock.patch.object(cli_main, "_load_env_file"), mock.patch.object(cli_main.Config, "from_env",
                                                                              return_value=self.cfg):
            return cli_main.main(list(argv))

    def test_cli(self):
        self.write_scan()
        self.put_waiting({"action": "ask", "identity": dict(IDENT)})
        self.assertEqual(self.run_cli("use-title", FP, "x"), 2)
        self.assertEqual(self.run_cli("use-title", FP, "9"), 2)
        self.assertEqual(self.run_cli("use-title", FP), 2)
        self.assertFalse(os.path.exists(self.answer_path()))
        self.assertEqual(self.run_cli("use-title", FP, "0"), 0)
        self.assertEqual(self.answer(), dict(IDENT, title_index=0))
        self.assertEqual(self.run_cli("use-title", FP, "1", "--replace"), 0)
        self.assertEqual(self.answer(), dict(IDENT, title_index=1, decision="replace"))


# --------------------------------------------------------------------------- dashboard
class UseTitleIssueTests(tdi.DashCase):
    def setUp(self):
        super().setUp()
        self.now = time.time()

    def run_issues(self):
        return issues.collect_issues(self.cfg, status=tdi.fake_status(self.now))

    def put(self, fp, state, age_s=0.0, **kw):
        return super().put(fp, state, age_s, now=self.now, **kw)

    def test_choose_title_offered_for_a_known_movie_question(self):
        self.put("a" * 16, "awaiting_identity", 10,
                 plan={"action": "ask", "identity": {"title": "X", "year": 2000}, "reasons": ["ambiguous"]})
        i = tdi.by_id(self.run_issues(), "identity-" + "a" * 16)
        acts = {a["id"]: a for a in i["actions"]}
        self.assertIn("use_title", acts)
        self.assertEqual(acts["use_title"]["needs_input"], "title")
        self.assertEqual(acts["use_title"]["path"], "/api/jobs/" + "a" * 16 + "/use_title")
        self.assertEqual(acts["use_title"]["label"], "Choose title")

    def test_not_offered_without_identity_or_for_identity_questions(self):
        self.put("b" * 16, "awaiting_identity", 10, plan={"action": "ask"})
        self.put("c" * 16, "awaiting_identity", 10,
                 plan={"action": "ask_identity", "identity": {"title": "X", "year": 2000}})
        iss = self.run_issues()
        for fp in ("b", "c"):
            self.assertNotIn("use_title", [a["id"] for a in tdi.by_id(iss, "identity-" + fp * 16)["actions"]], fp)


class UseTitleRouteTests(tds.Base):
    def post(self, h, path, body=None):
        return self.jreq("POST", path, body, headers=h)

    def setUp(self):
        super().setUp()
        d = os.path.join(self.cfg.state_path, "scans")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, tds.FP + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(fixture_text())

    def test_route(self):
        h = self.login()
        path = f"/api/jobs/{tds.FP}/use_title"
        self.assertEqual(self.post(h, path, {"title_index": 0})[0], 400)                    # not waiting
        self.ledger.set_state(tds.FP, "awaiting_identity", "m", plan={"action": "ask", "identity": dict(IDENT)})
        for bad in ({"title_index": "0"}, {"title_index": True}, {"title_index": 42}, {}):
            self.assertEqual(self.post(h, path, bad)[0], 400, bad)
        st, js, _ = self.post(h, path, {"title_index": 0, "replace": "yes"})              # only JSON true means replace
        self.assertEqual((st, js["ok"]), (200, True))
        with open(os.path.join(self.cfg.state_path, "identify", tds.FP + ".json")) as f:
            self.assertEqual(json.load(f), dict(IDENT, title_index=0))
        st, js, _ = self.post(h, path, {"title_index": 1, "replace": True})
        self.assertEqual(st, 200)
        with open(os.path.join(self.cfg.state_path, "identify", tds.FP + ".json")) as f:
            self.assertEqual(json.load(f), dict(IDENT, title_index=1, decision="replace"))
        evs = [e for e in EventLog(self.cfg.state_path).tail(100) if (e.get("data") or {}).get("action") == "use_title"]
        self.assertTrue(evs)
        self.assertTrue(any(e["data"].get("result") == "refused" for e in evs))
        self.assertTrue(any(e["data"].get("result") == "ok" for e in evs))

    def test_needs_login_and_csrf(self):
        self.ledger.set_state(tds.FP, "awaiting_identity", "m", plan={"action": "ask", "identity": dict(IDENT)})
        self.assertIn(self.post({}, f"/api/jobs/{tds.FP}/use_title", {"title_index": 0})[0], (401, 403))
        self.assertFalse(os.path.exists(os.path.join(self.cfg.state_path, "identify", tds.FP + ".json")))

    def test_bad_fp(self):
        h = self.login()
        self.assertEqual(self.post(h, "/api/jobs/0123456789abcdeg/use_title", {"title_index": 0})[0], 400)


class UseTitleStaticTests(unittest.TestCase):
    def test_app_has_a_title_panel(self):
        js_path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "arm_pipeline", "dashboard", "static", "app.js")
        with open(js_path, encoding="utf-8") as fh:
            js = fh.read()
        self.assertIn("needs_input === 'title'", js)
        self.assertIn("Replace the existing file even if it looks equal", js)
        self.assertIn("title_index", js)


if __name__ == "__main__":
    unittest.main()
