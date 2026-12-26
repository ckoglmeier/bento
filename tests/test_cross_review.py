"""Offline integration checks. Never start real agents or touch the user's workspace."""
import contextlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

KB = Path(__file__).resolve().parents[1] / "kb"

FAKE = r'''
import json, os, pathlib, sys, time
path = pathlib.Path(__file__).parent
cfg = json.loads((path / 'scenario').read_text())
prompt = sys.stdin.read()
agent = pathlib.Path(sys.argv[0]).name
with (path / 'calls').open('a') as log:
    print(json.dumps([agent, sys.argv[1:], sorted(os.environ), prompt, os.getcwd()]), file=log)
if cfg.get("sleep"):
    time.sleep(cfg["sleep"])
if cfg.get("fail"):
    print('UNSAFE-DIAGNOSTIC',file=sys.stderr)
    sys.exit(7)
answer = json.dumps(cfg['vote'])
if 'raw' in cfg:
    answer = cfg['raw']
if agent == 'claude':
    print(json.dumps(dict(**({"structured_output":cfg["structured"]} if "structured" in cfg else {}),result=answer, subtype='success',is_error=False,
                          modelUsage={"claude-opus-fixture":{}},total_cost_usd=0.08)))
else:
    for alert in cfg.get('warnings', []):
        print(json.dumps(dict(type='item.completed',item=dict(type='error',message=alert))))
    print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text=answer))))
    print(json.dumps(dict(type=cfg.get('end','turn.completed'))))
'''


class BoardFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bento-xr-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'working'
        self.repo.mkdir()
        self.home = self.root / 'board'
        self.env = dict(HOME=str(self.root), TMPDIR=str(self.root), BENTO_HOME=str(self.home),
                        PATH=str(self.root)+os.pathsep+os.defpath, DEVELOPER_DIR=os.environ.get("DEVELOPER_DIR",""),
                        ANTHROPIC_API_KEY='mock', OPENAI_API_KEY='mock', UNRELATED_ENV='other')
        if sys.platform=="darwin" and os.path.isdir("/Library/Developer/CommandLineTools"):
            self.env["DEVELOPER_DIR"]="/Library/Developer/CommandLineTools"
        if not self.env["DEVELOPER_DIR"]:
            self.env.pop("DEVELOPER_DIR")
        self.log = self.root / 'calls'
        for name in ("claude", "codex"):
            f = self.root / name
            f.write_text("#!"+sys.executable+"\n"+FAKE)
            f.chmod(0o700)
        self.scenario()
        self.git("init","-q","-b","main")
        self.git("config","user.name","Bento Test Fixture")
        self.git("config","user.email","fixture@example.invalid")
        (self.repo/"app.py").write_text("value=1\n")
        self.git("add","app.py")
        self.git("commit","-qm","base")
        self.base = self.git("rev-parse","HEAD")
        (self.repo/"app.py").write_text("value=2\n")
        self.git("commit","-qam","feature")
        self.sha = self.git("rev-parse","HEAD")
        self.kb("init",str(self.home),"--owner","sam")
        self.kb("connect","--name","testapp")
        self.addCleanup(self.check_cleanup)

    def check_cleanup(self):
        self.assertFalse(list(self.root.glob("bento-cross-*"))+list(self.root.glob("bento-review-*")))
        self.assertFalse(list(self.home.glob(".kb-cross-*.lock")))
        for call in self.calls():
            self.assertFalse(Path(call[4]).exists())

    def scenario(self, vote=None, **options):
        answer = dict(decision="approve", risk="clear", tests_sufficient=True, summary="Matches the goal.", findings=[])
        answer.update(vote or {})
        (self.root/"scenario").write_text(json.dumps(dict(vote=answer,**options)))

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def git(self,*args):
        return subprocess.check_output(["git",*args],cwd=self.repo,env=self.env,text=True).strip()

    def kb(self,*args,rc=0):
        p=subprocess.run([sys.executable,str(KB),*args],cwd=self.repo,capture_output=True,text=True,
                         env=self.env,timeout=12)
        self.assertEqual(p.returncode,rc,p.stdout+p.stderr)
        return (p.stdout+p.stderr).strip()

    def new(self,who='codex',title='Double the value',kind='implementation'):
        card=self.kb('add',title,'-p','testapp','--to','next','--as',who,'--kind',kind,
                     '--done-when','Value equals two.').split()[1]
        self.kb('claim',card,'--as',who,'--also')
        self.kb('test-plan',card)
        doc=self.home/self.read(card)['fields']['test plan']
        with doc.open('a') as f:
            f.write('\n| Read value | Run test | Two | Pass |\n')
        return card

    def read(self,card):
        return json.loads(self.kb('show',card,'--json'))

    def advice(self,c,who="codex"):
        return ["cross-review",c,"--as",who,"--file","app.py","--tested","Verified two."]

    def approve(self,c,who="codex"):
        return ["cross-review",c,"--as",who,"--base",self.base,"--approve",self.sha,"--tested","Verified two."]

    @contextlib.contextmanager
    def running(self,cmd):
        p=subprocess.Popen([sys.executable,str(KB),*cmd],env=self.env,cwd=self.repo,
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            for _ in range(120):
                if self.calls(): break
                if p.poll() is not None: self.fail(str(p.communicate()))
                time.sleep(.025)
            self.assertTrue(self.calls())
            yield p
        finally:
            # Let the foreground command reap its child even on failed assertions.
            try:
                p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                p.send_signal(2)
                p.communicate(timeout=5)


class ReviewDisplay(BoardFixture):
    def test_effective_limit_in_rules(self):
        config=self.home/"bento.json"
        settings=json.loads(config.read_text())
        for limit,expected in [(None,10),(1,1),(3,3),(0,0),(-1,10),("3",10)]:
            with self.subTest(limit=limit):
                settings.setdefault("review",{})["limit"]=limit
                if limit is None:
                    del settings["review"]["limit"]
                config.write_text(json.dumps(settings))
                before=config.read_bytes()
                line=next(row for row in self.kb("rules").splitlines() if "review.limit" in row)
                self.assertIn("The Review limit is "+(str(expected) if expected else "off"),line)
                self.assertNotIn("10 epics",line)
                self.assertEqual(before,config.read_bytes())

    def test_rules_match_live_claim_limits(self):
        config=self.home/"bento.json"
        settings=json.loads(config.read_text())
        self.kb("add","One waiting","--to","review")
        c=self.kb("add","One ready","--to","next","--done-when","Check the total.").split()[1]
        for limit in (1,0):
            settings.setdefault("review",{})["limit"]=limit
            config.write_text(json.dumps(settings))
            self.assertIn("The Review limit is "+("1 per project" if limit else "off"),self.kb("rules"))
            msg=self.kb("claim",c,"--as","codex","--manual",rc=1 if limit else 0)
            self.assertIn("the limit is 1" if limit else "Claimed by codex",msg)
            self.assertEqual(self.read(c)["column"],"Next" if limit else "Doing")
        self.assertFalse(self.calls())

    def test_changes_are_visible_across_kinds_and_holds(self):
        for kind in ("testing","release"):
            with self.subTest(kind=kind):
                c=self.kb("add","Check the batch","--kind",kind,"--to","review").split()[1]
                self.kb("set",c,"cross-review","Codex · Changes requested · abcdef123456")
                self.kb("set",c,"cross-review id","e"*64)
                self.kb("note",c,"Cross-review changes on abcdef123456"+"b"*28+" (fixture). Fix it.","--as","codex")
                self.assertIn("requested changes",self.read(c)["review_reason"])
                self.kb("flag",c,"Owner-only detail")
                reason=self.read(c)["review_reason"]
                self.assertIn("requested changes",reason)
                self.assertIn("owner",reason)
                self.assertNotIn("Owner-only detail",reason)

    def test_assignment_and_advice_are_distinct(self):
        c=self.new()
        self.kb("review",c,"--as","codex","--tested","Two.","--link","check.md")
        self.assertIn("No independent review",self.read(c)["review_reason"])
        self.kb("set",c,"routed reviewer","claude")
        self.assertIn("assigned",self.read(c)["review_reason"])
        self.assertEqual(self.calls(),[])
        self.kb("set",c,"routed reviewer","")
        self.kb(*self.advice(c))
        before=(self.home/"BOARD.md").read_bytes()
        card=self.read(c)
        self.assertIn("Advisory",card["review_reason"])
        self.assertIn(card["review_reason"],self.kb("show",c))
        rows=json.loads(self.kb("list","--json"))["columns"]
        self.assertEqual(card,next(x for col in rows for x in col["cards"] if x["id"]==c))
        self.assertEqual(before,(self.home/"BOARD.md").read_bytes())
        self.assertEqual(len(self.calls()),1)
        self.kb("flag",c,"Owner-only detail")
        held=self.read(c)
        self.assertIn("owner",held["review_reason"])
        self.assertNotIn("Owner-only detail",held["review_reason"])
        self.kb("accept",c)
        self.assertFalse(self.read(c).get("review_reason"))

    def test_acceptance_closes_the_request_and_preserves_the_report(self):
        c=self.new()
        self.scenario(dict(decision="hold",findings=["Confirm the total."]))
        self.kb(*self.approve(c),rc=2)
        held=self.read(c)
        self.assertTrue(held["review_recorded"])
        self.assertFalse(held["review_closed"])
        self.assertIn("Owner review",held["fields"]["cross-review"])
        self.kb("accept",c)
        closed=self.read(c)
        self.assertEqual(closed["column"],"Done")
        self.assertTrue(closed["review_closed"])
        self.assertIsNone(closed["review_reason"])
        self.assertTrue(closed["review_recorded"])
        self.assertNotIn("flagged",closed["fields"])
        self.assertIn("Confirm the total.",closed["body"])
        for name in ("cross-review","cross-review id"):
            self.assertEqual(closed["fields"][name],held["fields"][name])
        self.kb("move",c,"review")
        reopened=self.read(c)
        self.assertFalse(reopened["review_closed"])
        self.assertIn("owner",reopened["review_reason"])
        self.assertEqual(len(self.calls()),1)

    def test_saved_review_evidence_and_recovery(self):
        c=self.kb("add","Check the draft","--to","review").split()[1]
        self.kb("set",c,"cross-review","Codex · Approved · abcdef123456")
        old=self.read(c)
        self.assertFalse(old["review_recorded"])
        self.assertIn("Incomplete",old["review_reason"])
        for value in ("x", "a"*64):
            with self.subTest(value=value):
                self.kb("set",c,"cross-review id",value)
                record=self.read(c)
                self.assertFalse(record["review_recorded"])
                self.assertIn("Incomplete",record["review_reason"])
                self.assertIn("Incomplete",self.kb("show",c))
        self.kb("note",c,"Cross-review approve on abcdef123456"+"b"*28+" (fixture). Good.","--as","codex")
        self.assertFalse(self.read(c)["review_recorded"])  # Advice alone cannot establish joint approval.
        self.kb("set",c,"cross-review","Codex ·  · abcdef123456")
        self.assertFalse(self.read(c)["review_recorded"])
        self.kb("set",c,"run stage","Interrupted")
        self.assertIn("interrupted",self.read(c)["review_reason"])
        self.kb("flag",c,"Inspect this run")
        held=self.read(c)
        self.assertIn("owner",held["review_reason"])
        self.assertIn("interrupted",held["review_reason"])
        self.assertNotIn("Inspect this run",held["review_reason"])
        self.assertEqual(self.calls(),[])

    def test_review_id_and_latest_decision_must_match(self):
        c=self.new()
        self.kb(*self.approve(c))
        card=self.read(c)
        self.assertTrue(card["review_recorded"])
        stamp=card["fields"]["cross-review id"]
        self.kb("set",c,"cross-review id","f"*64)
        self.assertFalse(self.read(c)["review_recorded"])
        self.kb("set",c,"cross-review id",stamp)
        self.assertTrue(self.read(c)["review_recorded"])
        self.kb("note",c,"Cross-review changes on "+self.sha+" (fixture). Revise.","--as","claude")
        self.assertFalse(self.read(c)["review_recorded"])

    def test_legacy_report_requires_matching_author_and_version(self):
        c=self.kb("add","Check the old draft","--to","review").split()[1]
        self.kb("set",c,"cross-review","Codex · No issues found · "+self.sha[:12])
        self.kb("set",c,"cross-review id","e"*64)
        for who,version,expected in (("claude",self.sha,False),("codex",self.base,False),("codex",self.sha,True)):
            self.kb("note",c,"Cross-review approve on "+version+" (fixture). Good.","--as",who)
            self.assertEqual(self.read(c)["review_recorded"],expected)
        self.kb("set",c,"cross-review id","x")
        self.assertFalse(self.read(c)["review_recorded"])
        self.assertEqual(self.calls(),[])

    def test_ambiguous_records_do_not_imply_approval(self):
        app=runpy.run_path(str(KB))
        card=app["Card"]("T1","Check the report")
        def reason(column,fields):
            return app["review_reason"](column,fields,app["review_record"](fields,card))
        data={"routed reviewer":"codex","run mode":"review","cross-review":"Codex · Approved · abcdef123456"}
        self.assertIn("assigned",reason("Review",data))
        self.assertIsNone(reason("Doing",data))
        self.assertIn("Release",reason("Review",{"kind":"release"}))
        self.assertIn("Only implementation",reason("Review",{"kind":"writing"}))
        data["cross-review id"]="d"*64
        self.assertNotIn("Both agents",reason("Review",data))
        for incomplete in ("Codex · Approved · ", " · Approved · abcdef123456",
                           "Codex ·  · abcdef123456", "Codex · Approved ·  "):
            data["cross-review"]=incomplete
            self.assertIn("assigned",reason("Review",data))
        data["cross-review"]="Codex · Changes requested · abcdef123456"
        self.assertIn("assigned",reason("Review",data))
        version="abcdef123456"+"b"*28
        card.note("Cross-review changes on "+version+" (fixture). Revise.","codex")
        self.assertIn("changes",reason("Review",data))
        data["cross-review hold"]="Sensitive note"
        self.assertIn("owner",reason("Review",data))
        self.assertNotIn("Sensitive note",reason("Review",data))
        self.assertIsNone(reason("Done",data))
        del data["cross-review hold"]
        data.update({"cross-review":"Codex · Owner review · abcdef123456",
                     "local candidate":"refs/bento/runs/T1/0123456789ab",
                     "flagged":app["REVIEW_MODE_HOLD"]})
        card.note("Builder sign-off after tests (fixture) on "+version+". Good.","claude")
        card.note("Cross-review hold on "+version+" (fixture). Good.","codex")
        self.assertNotIn("Both agents",reason("Review",data))
        data["local candidate"]="refs/bento/runs/T1/abcdef123456"
        self.assertIn("Both agents",reason("Review",data))


class CrossReview(BoardFixture):
    def test_rejected_votes_have_safe_reasons_and_never_fall_back(self):
        c=self.new()
        valid=dict(decision="approve",risk="clear",tests_sufficient=True,summary="Valid result",findings=[])
        for invalid,reason in [
                (dict(extra="PRIVATE-CANARY"),"wrong fields"),
                (dict(risk="PRIVATE-CANARY"),"field type"),
                (dict(findings=["PRIVATE-CANARY"]*5),"more than four"),
                (dict(summary=""),"missing summary"),
                (dict(summary="PRIVATE-CANARY"*50),"too long"),
                (dict(summary="Bearer "+"PRIVATE-CANARY"*3),"possible credentials"),
                (dict(findings=["PRIVATE-CANARY"]),"approval conflicts"),
                (dict(tests_sufficient=False),"approval conflicts")]:
            self.scenario(structured=dict(valid,**invalid))
            answer=self.kb(*self.advice(c),rc=1)
            self.assertIn(reason,answer)
            self.assertNotIn("PRIVATE-CANARY",answer)
        self.assertEqual(8,len(self.calls()))
        self.assertNotIn("cross-review",self.read(c)["fields"])
        self.assertNotIn("PRIVATE-CANARY",(self.home/"BOARD.md").read_text())

    def test_opus_schema_and_no_invalid_fallback(self):
        c=self.new()
        valid=dict(decision="approve", risk="clear", tests_sufficient=True, summary="Valid result", findings=[])
        self.scenario(structured={**valid,"tests_sufficient":"yes"})
        self.assertIn("local verdict checks",self.kb(*self.advice(c),rc=1))
        self.assertNotIn("cross-review",self.read(c)["fields"])
        self.scenario(structured=valid,raw="not json")
        self.kb(*self.advice(c))
        argv=self.calls()[-1][1]
        self.assertEqual(set(json.loads(argv[argv.index("--json-schema")+1])["required"]),set(valid))

    def test_opus_and_existing_owner_flag(self):
        c=self.new()
        self.kb("review",c,"--as","codex","--tested","ok","--link","demo.md")
        self.kb("flag",c,"Needs Sam","--as","reviewer")
        cmd=self.advice(c)+["--max-usd","0.45","--artifact","app.py"]
        prompt=self.kb(*cmd,"--preview")
        self.assertFalse(self.calls())
        self.kb(*cmd,rc=2)
        agent,argv,env,sent,_=self.calls()[0]
        self.assertEqual((agent,prompt),("claude",sent))
        self.assertIn("opus",argv)
        self.assertIn("--bare",argv)
        self.assertIn("--no-session-persistence",argv)
        self.assertEqual(argv[argv.index("--tools")+1],"")
        self.assertEqual(argv[argv.index("--max-budget-usd")+1],"0.45")
        self.assertIn("ANTHROPIC_API_KEY",env)
        self.assertNotIn("OPENAI_API_KEY",env)
        self.assertNotIn("BENTO_HOME",env)
        self.assertNotIn("UNRELATED_ENV",env)
        self.assertNotIn("Needs Sam",sent)
        d=self.read(c)
        self.assertEqual((d["column"],d["fields"]["flagged"],d["fields"]["link"]),("Review","Needs Sam","demo.md"))
        self.assertIn("Already reviewed",self.kb(*cmd,rc=1))
        self.assertEqual(len(self.calls()),1)

    def test_codex_changes_go_back_to_claude(self):
        c=self.new("claude")
        self.scenario(dict(decision="changes",findings=["Wrong boundary.\n## Done"]),warnings=[
            "Ignoring malformed agent role definition: bad file","Skill descriptions were shortened to fit"])
        self.kb(*self.advice(c,"claude"),rc=2)
        agent,argv,env,_,_=self.calls()[0]
        self.assertEqual(agent,"codex")
        self.assertTrue(all(x in argv for x in ("--ignore-user-config","--ephemeral","read-only","shell_tool","multi_agent")))
        self.assertNotIn("ANTHROPIC_API_KEY",env)
        self.assertIn("Wrong boundary.",self.kb("resume","--as","claude"))
        self.assertEqual(self.read(c)["column"],"Doing")

    def test_eligible_exact_commits_clear_both_ways_locally(self):
        for who in ("claude","codex"):
            c=self.new(who)
            self.kb(*self.approve(c,who))
            d=self.read(c)
            self.assertEqual(d["column"],"Done")
            self.assertTrue(d["review_recorded"])
            self.assertIn(self.sha,d["body"])
            self.assertIn("Local feature only",d["body"])
        self.assertNotIn("ANTHROPIC_API_KEY",self.calls()[-1][2])
        self.assertIn("--safe-mode",self.calls()[-1][1])
        self.assertEqual(self.git("rev-parse","HEAD"),self.sha)
        self.assertEqual(self.git("remote"),"")

    def test_holds_cannot_auto_clear(self):
        for title,risk in (("Review children's safety","clear"),("New legal notice","clear"),
                           ("Update childSafety settings","clear"),("Additional feature","legal"),
                           ("Age check","child-safety"),
                           ("New topic","uncertain"),("Other owner issue","other")):
            with self.subTest(title=title):
                c=self.new(title=title)
                self.scenario(dict(risk=risk))
                self.kb(*self.approve(c),rc=2)
                d=self.read(c)
                self.assertEqual(d["column"],"Review")
                self.assertTrue(d["fields"]["flagged"])
                self.kb("accept",c,"--as","reviewer","--note","pass",rc=1)

    def test_private_risk_note_stays_local_and_blocks_completion(self):
        c=self.new()
        self.kb("note",c,"Legal advice needed on the pilot.","--as","sam")
        self.kb(*self.approve(c),rc=2)
        self.assertTrue(self.read(c)["fields"]["flagged"])
        self.assertNotIn("Legal advice",self.calls()[0][3])

    def test_resume_contains_only_the_latest_review(self):
        c=self.new("claude")
        self.scenario(dict(decision="changes",findings=["Old issue."]))
        self.kb(*self.advice(c,"claude"),rc=2)
        self.scenario()
        self.kb(*self.advice(c,"claude"),"--focus","Recheck with extra evidence")
        resumed=self.kb("resume","--as","claude")
        self.assertIn("Matches the goal.",resumed)
        self.assertNotIn("Old issue.",resumed)

    def test_board_matches_individual_reviews_and_decisions(self):
        one,two,other=self.new(),self.new("claude"),self.new()
        self.kb("decide","Both cards","--implies",one+","+two,"--as","sam")
        self.kb("decide","Most recent","--implies",one,"--as","sam")
        self.kb(*self.advice(one))
        board=json.loads(self.kb("list","--json"))
        cards={c["id"]:c for col in board["columns"] for c in col["cards"]}
        for ref in (one,two,other):
            self.assertEqual(cards[ref],self.read(ref))
        self.assertEqual([d["text"] for d in cards[one]["decisions"]],["Most recent","Both cards"])
        self.assertEqual(cards[other]["decisions"],[])

    def test_moved_card_displays_decisions_recorded_under_its_old_id(self):
        old=self.new()
        self.kb("decide","Keep the checkpoint","--implies",old,"--as","sam")
        path=self.home/"DECISIONS.md"
        original=path.read_text()
        self.kb("set",old,"project","other","--as","sam")
        # Simulate an older decision imported after renumbering.
        path.write_text(original)
        shown=self.read(old)
        self.assertNotEqual(old,shown["id"])
        board=json.loads(self.kb("list","--json"))
        card=next(c for col in board["columns"] for c in col["cards"] if c["id"]==shown["id"])
        self.assertEqual(card["decisions"],shown["decisions"])
        self.assertEqual(card["decisions"][0]["text"],"Keep the checkpoint")

    def test_wrong_review_and_incomplete_inputs(self):
        c=self.new()
        for flags in (["--by","codex"],["--as","claude"],["--file","../other"],
                      ["--file","key.pem"],["--approve",self.sha],["--max-usd","-1"]):
            self.kb(*self.advice(c),*flags,rc=1)
        self.kb(*self.approve(c),"--approve",self.base,rc=1)
        (self.repo/".env").write_text("PRIVATE=true\n")
        (self.repo/"link").symlink_to(self.repo/".env")
        for name in (".env","link"):
            self.kb(*self.advice(c),"--file",name,rc=1)
        self.kb(*self.approve(c),rc=1)
        (self.repo/"app.py").write_text("token"+"=must-not-leave\n")
        self.kb(*self.advice(c),rc=1)
        self.assertFalse(self.calls())

    def test_release_and_file_reviews_never_clear(self):
        c=self.new()
        self.kb(*self.advice(c))
        self.assertEqual(self.read(c)["column"],"Doing")
        self.kb("set",c,"kind","release","--as","codex")
        self.kb(*self.approve(c),rc=1)
        self.assertEqual(self.read(c)["column"],"Doing")

    def test_builder_switch_preserves_context_and_changes_reviewer(self):
        for previous, current in (("codex","claude"), ("claude","codex")):
            c=self.new(previous)
            self.kb("note",c,"Snapshot "+self.sha+" and one check left.","--as",previous)
            self.kb("handoff",c,"--to",current,"--as",previous)
            self.assertEqual(self.read(c)["column"],"Next")
            self.kb("claim",c,"--as",current,"--also")
            self.assertIn(self.sha,self.read(c)["body"])
            self.kb(*self.advice(c,previous),rc=1)
            self.kb(*self.advice(c,current))
            self.assertEqual(self.calls()[-1][0],previous)
            self.assertEqual(self.read(c)["column"],"Doing")

    def test_failed_calls_provide_no_vote(self):
        c=self.new("claude")
        before=self.read(c)
        for case in [dict(fail=True),dict(raw="not json"),dict(end="turn.failed"),
                     dict(vote={"risk":"maybe"}),dict(vote={"tests_sufficient":False}),
                     dict(warnings=["execution failed"]),dict(vote={"findings":["Blocking bug"]})]:
            self.scenario(**case)
            output=self.kb(*self.approve(c,"claude"),rc=1)
            self.assertNotIn("UNSAFE-DIAGNOSTIC",output)
        self.assertEqual(before,self.read(c))

    def test_concurrency_and_stale_version(self):
        c=self.new()
        self.scenario(sleep=1)
        cmd=self.approve(c)
        with self.running(cmd) as p:
            locks=list(self.home.glob(".kb-cross-*.lock"))
            self.assertEqual(len(locks),1)
            self.assertEqual(locks[0].stat().st_mode & 0o777,0o600)
            self.assertIn("running",self.kb(*cmd,rc=1))
            self.kb("note",c,"Stop for a change","--as","sam")
            self.assertIn("card changed",p.communicate(timeout=5)[1])
        self.assertEqual(self.read(c)["column"],"Doing")
        self.assertEqual(len(self.calls()),1)

    def test_file_changes_in_flight_are_discarded(self):
        c=self.new()
        self.scenario(sleep=.65)
        with self.running(self.advice(c)) as p:
            (self.repo/"app.py").write_text("value=4\n")
            self.assertIn("inputs changed",p.communicate(timeout=5)[1])
        self.assertNotIn("cross-review",self.read(c)["fields"])

    def test_timeout_reaps_provider_and_cleans_up(self):
        module=runpy.run_path(str(KB),run_name="cross_test")
        self.scenario(sleep=10)
        with patch.dict(os.environ,self.env,clear=True):
            with self.assertRaises(subprocess.TimeoutExpired):
                module["cross_run"]("codex",None,"fictional test",timeout=.35)
        self.assertEqual(len(self.calls()),1)


    def test_partial_evidence_and_changes_do_not_clear(self):
        c=self.new()
        doc=self.home/self.read(c)['fields']['test plan']
        doc.write_text(doc.read_text().replace("| Pass |","| Pending |"))
        self.kb(*self.approve(c),rc=2)
        self.assertEqual(self.read(c)["column"],"Review")
        self.assertIn("incomplete tests",self.read(c)["fields"]["flagged"])
        c=self.new("claude")
        self.scenario(dict(decision="changes",findings=["Wrong unit."]))
        self.kb(*self.approve(c,"claude"),rc=2)
        self.assertEqual(self.read(c)["column"],"Doing")
        self.kb("review",c,"--as","claude","--tested","verified","--link","private.md")
        self.assertTrue(self.read(c)["fields"].get("flagged"))

    def test_full_review_with_no_repeat_remote_or_implicit_delivery(self):
        c=self.new()
        self.kb(*self.approve(c))
        self.assertEqual(self.read(c)["column"],"Done")
        self.kb(*self.approve(c),rc=1)
        self.assertEqual(len(self.calls()),1)
        self.assertNotIn("push", self.read(c)["fields"].get("cross-review",""))
        events=[json.loads(line) for line in (self.home/"EVENTS.log").read_text().splitlines()]
        self.assertEqual([e['to'] for e in events if e['id']==c and 'to' in e and e['to'] in ("Review","Done")],["Done"])

    def test_binary_detection_uses_git_metadata(self):
        c=self.new()
        path=self.repo/"app.py"
        path.write_text("# Binary files are ignored.\nvalue=2\n")
        self.git("commit","-qam","text describing binaries")
        cmd=["cross-review",c,"--as","codex","--base",self.base,"--tested","Passed.","--preview"]
        self.assertIn("Binary files are ignored",self.kb(*cmd))
        path.write_bytes(b"binary\0fixture")
        self.git("commit","-qam","binary input")
        self.assertIn("text-only",self.kb(*cmd,rc=1))
        self.assertFalse(self.calls())

    def test_stale_commit_and_wrong_checkout(self):
        c=self.new()
        cmd=self.approve(c)
        self.kb(*cmd,"--root",str(self.root),rc=1)
        self.assertFalse(self.calls())
        self.scenario(sleep=.85)
        with self.running(cmd) as p:
            (self.repo/'app.py').write_text("value=3\n")
            self.git("commit","-qam","another revision")
            self.assertIn("full commit ID",p.communicate(timeout=5)[1])
        self.assertEqual(self.read(c)["column"],"Doing")

    def test_preview_names_only_the_requested_input(self):
        c=self.new()
        (self.repo/"bundle.html").write_text("Unsent build contents")
        (self.repo/"unrelated.md").write_text("Unrelated text")
        preview=self.kb(*self.advice(c),"--artifact","bundle.html","--preview")
        self.assertIn("artifact_sha256",preview)
        self.assertIn("value=2",preview)
        self.assertNotIn("Unsent build contents",preview)
        self.assertNotIn("Unrelated text",preview)
        self.assertFalse(self.calls())



if __name__ == "__main__":
    unittest.main()
