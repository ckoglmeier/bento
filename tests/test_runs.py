"""End-to-end CLI fixtures. Both providers and all account data are disposable."""
import contextlib
import json
import pty
import subprocess
import os
from pathlib import Path
import runpy
import sys
import unittest

if __package__:
    from .test_cross_review import BoardFixture, KB
    from .test_routing import LIMITS
else:
    from test_cross_review import BoardFixture, KB
    from test_routing import LIMITS

WORKER = r'''
if prompt.startswith("Implement the goal"):
    if cfg.get("revoke"):
        pathlib.Path(cfg["revoke"]).unlink()
    new = "value=3\n"
    if cfg.get("repair") and '"feedback": null' in prompt:
        new = "value=4\n"
    if cfg.get("repair") and '"feedback": null' not in prompt:
        before = "value=4\n"
    else:
        before = "value=2\n"
    if cfg.get("repeat_changes"):
        if '"feedback": null' in prompt:
            new="value=4\n"
        else:
            before="value=4\n"
    if cfg.get("two_repairs"):
        if '"feedback": null' in prompt:
            new="value=1\n"
        elif "Use value three." in prompt:
            before="value=4\n"
        else:
            before="value=1\n"
            new="value=4\n"
    if cfg.get("new"):
        before=""
    answer=json.dumps({"edits":[{"path":cfg.get("edit","app.py"),"before":before,"after":new}]})
elif prompt.startswith("Perform one independent"):
    if (cfg.get("request_change") or cfg.get("two_repairs")) and "value=4" in prompt:
        answer=json.dumps(dict(cfg["vote"],decision="changes",findings=["Use value three."]))
    if cfg.get("stale"):
        pathlib.Path(cfg["stale"]).write_text("value=9\n")
    if cfg.get("board_edit"):
        f=pathlib.Path(cfg["board_edit"])
        f.write_text(f.read_text().replace("Independent review","Paused by owner"))
elif prompt.startswith("You are the builder"):
    answer=json.dumps(dict(cfg["vote"],risk="clear",decision="approve",findings=[]))
    if cfg.get("builder_changes"):
        answer=json.dumps(dict(cfg["vote"],decision="changes",findings=["Further revision required."]))
    if cfg.get("builder_hold"):
        answer=json.dumps(dict(cfg["vote"],risk="other",decision="hold",findings=["Needs owner."]))
'''

TEST = """import unittest
import app
class Check(unittest.TestCase):
    def test_value(self):
        self.assertEqual(app.value,3)
"""

MAC = sys.platform=="darwin" and Path("/usr/bin/sandbox-exec").exists()


class Runs(BoardFixture):
    def setUp(self):
        super().setUp()
        for name in ("claude","codex"):
            f=self.root/name
            f.write_text(f.read_text().replace("prompt = sys.stdin.read()",LIMITS+"\nprompt = sys.stdin.read()")
                         .replace("if 'raw' in cfg:",WORKER+"\nif 'raw' in cfg:"))
        (self.home/".kb-routing-enabled").write_text("1\n")
        if MAC:
            self.confirm("apply")
        self.target=self.repo/"app.py"
        self.check=self.repo/"test_app.py"
        self.check.write_text(TEST)

    def confirm(self, mode, reply=None, rc=0):
        master, slave = pty.openpty()
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(os.close, master)
            cleanup.callback(os.close, slave)
            os.write(master, ((reply or mode)+"\n").encode())
            p = subprocess.run([sys.executable,str(KB),"route","--runs",mode],cwd=self.repo,
                               stdin=slave, stderr=slave, stdout=subprocess.PIPE,
                               env=self.env, timeout=12, text=True)
            self.assertEqual(p.returncode,rc,p.stdout)

    def add(self,*more,goal="Set the value to three.",queue=True):
        return self.kb("add","Change value","--as","codex","--done-when",goal,
                       *(["--to","next"] if queue else []),*more).split()[1]

    def request(self,card,who="codex",*more,rc=0,edit="app.py"):
        return self.kb("run",card,"--as",who,"--also","--edit",edit,"--test","test_app.py",
                       "--json",*more,rc=rc)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_direct_both_directions(self):
        self.env["CODEX_THREAD_ID"]="origin-codex"
        self.scenario(codex_used=62,claude_used=12)
        c=self.add(queue=False)
        self.git("add","test_app.py")
        self.assertIn("staged", self.request(c,"codex","--asked","Please implement",rc=1).lower())
        self.git("restore","--staged","test_app.py")
        (self.repo/"unrelated").write_text("do not include")
        self.git("add","unrelated")
        result=json.loads(self.request(c,"codex","--asked","Please implement"))
        self.assertEqual(result["column"],"Done")
        self.assertEqual(result["sender"],"codex")
        self.assertEqual(self.read(c)["fields"]["run stage"],"Applied locally")
        self.assertEqual(self.git("rev-parse","HEAD"),self.sha)
        self.assertEqual(self.git("diff","--cached","--name-only"),"unrelated")
        self.assertEqual(self.git("show",result["ref"]+":app.py"),"value=3")
        self.assertEqual(self.git("rev-parse",result["ref"]),result["version"])
        self.assertEqual(self.target.read_text(),"value=3\n")
        self.assertEqual([x[0] for x in self.calls()],["claude","claude","codex"])
        for _,_,env,prompt,_ in self.calls():
            self.assertFalse(set(env)&{"ANTHROPIC_API_KEY","OPENAI_API_KEY","UNRELATED_ENV"})
            self.assertNotIn("Please implement",prompt)
            self.assertNotIn("do not include",prompt)
        self.assertEqual(self.calls()[1][3].splitlines()[-1],self.calls()[2][3].splitlines()[-1])
        self.request(c,rc=1)
        self.assertEqual(3,len(self.calls()))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_claude_entry_and_pin(self):
        self.env["CLAUDE_CODE_SESSION_ID"]="origin-claude"
        self.scenario(codex_used=60,claude_used=10)
        c=self.add("--for","codex")
        result=json.loads(self.request(c,"claude"))
        self.assertEqual(result["sender"],"claude")
        self.assertEqual([x[0] for x in self.calls()],["codex","codex","claude"])
        self.assertEqual(result["column"],"Done")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_repair_from_review(self):
        self.check.write_text(TEST.replace("self.assertEqual(app.value,3)","self.assertGreater(app.value,2)"))
        self.scenario(repair=True,request_change=True)
        c=self.add()
        result=json.loads(self.request(c))
        self.assertEqual(result["column"],"Done")
        self.assertEqual(len(self.calls()),6)
        self.assertIn("Use value three.",self.calls()[3][3])
        self.assertNotEqual(self.calls()[2][3],self.calls()[5][3])
        self.assertEqual(self.target.read_text(),"value=3\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_test_failure_repair_then_exhaustion(self):
        self.scenario(repair=True)
        self.assertEqual(json.loads(self.request(self.add()))["column"],"Done")
        self.assertEqual(len(self.calls()),4)
        self.assertIn("test_value",self.calls()[1][3])
        self.target.write_text("value=2\n")
        self.check.write_text(TEST.replace("app.value,3","app.value,9"))
        c=self.add()
        self.request(c,rc=1)
        self.assertEqual(len(self.calls()),6)
        self.assertEqual("Next",self.read(c)["column"])
        self.assertEqual(self.target.read_text(),"value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_new_file_and_hold(self):
        self.check.write_text(TEST.replace("import app","import extra as app"))
        self.scenario(new=True,edit="extra.py")
        c=self.add(goal="Handle child safety and legal questions.")
        result=json.loads(self.request(c,edit="extra.py",rc=2))
        self.assertEqual(result["column"],"Review")
        self.assertTrue(self.read(c)["fields"]["flagged"])
        self.assertFalse((self.repo/"extra.py").exists())

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_reviewer_hold(self):
        self.scenario(vote=dict(decision="hold",risk="uncertain"))
        c=self.add()
        self.request(c,rc=2)
        self.assertEqual(self.read(c)["column"],"Review")
        self.assertIn("owner",self.read(c)["review_reason"])
        self.assertEqual(self.target.read_text(),"value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_new_file(self):
        self.check.write_text(TEST.replace("import app","import extra as app"))
        self.scenario(new=True,edit="extra.py")
        result=json.loads(self.request(self.add(),edit="extra.py"))
        self.assertEqual(result["column"],"Done")
        self.assertEqual((self.repo/"extra.py").read_text(),"value=3\n")
        self.assertEqual((self.repo/"extra.py").stat().st_mode & 0o777,self.check.stat().st_mode & 0o777)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_changed_checkout_and_board(self):
        for config in (dict(stale=str(self.target)),dict(board_edit=str(self.home/"BOARD.md"))):
            self.target.write_text("value=2\n")
            self.scenario(**config)
            c=self.add()
            self.request(c,rc=1)
            self.assertNotEqual(self.read(c)["column"],"Done")
            self.assertEqual(self.target.read_text(),"value=9\n" if "stale" in config else "value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_independent_return_after_local_fix(self):
        self.check.write_text(TEST.replace("self.assertEqual(app.value,3)","self.assertGreater(app.value,2)"))
        self.scenario(two_repairs=True)
        c=self.add()
        result=json.loads(self.request(c))
        self.assertEqual(result["column"],"Done")
        self.assertEqual(len(self.calls()),7)
        self.assertIn("Use value three.",self.calls()[4][3])
        self.assertEqual(self.target.read_text(),"value=3\n")
        report=(self.home/self.read(c)["fields"]["test plan"]).read_text()
        for status in ["1. Fail","2. Pass","3. Pass"]:
            self.assertIn(status,report)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_invalid_provider_and_scope(self):
        for cfg in (dict(edit="test_app.py"),dict(raw="bad"),dict(fail=True)):
            self.scenario(**cfg)
            c=self.add()
            self.request(c,rc=1)
            self.assertEqual(self.read(c)["column"],"Next")
            self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertEqual(len(self.calls()),3)

    def test_gates_before_sending(self):
        self.env["CODEX_THREAD_ID"]="codex-session"
        c=self.add()
        self.request(c,"claude",rc=1)
        self.request(c,"codex","--root",str(self.root),rc=1)
        self.request(c,edit="../escape",rc=1)
        self.request(c,edit="test_app.py",rc=1)
        (self.repo/"link").symlink_to(self.target)
        self.request(c,edit="link",rc=1)
        self.request(self.add("--needs",c),rc=1)
        self.request(self.add("--kind","release"),rc=1)
        self.request(self.add("--for","sam"),rc=1)
        self.request(self.add(queue=False),rc=1)
        self.scenario(codex_used=95,claude_used=10)
        self.request(c,rc=1)
        self.scenario(method="api_key")
        self.request(c,rc=1)
        self.scenario()
        self.target.write_text("local edits")
        self.request(c,rc=1)
        self.target.write_text("value=2\n")
        self.check.write_text("api_key=" + repr("synthetic-canary-" + "x"*20))
        refusal=self.request(c,rc=1)
        if MAC:
            self.assertIn("Selected file is sensitive",refusal)
            self.assertNotIn("synthetic-canary",refusal)
        self.check.unlink()
        self.request(c,rc=1)
        self.kb("claim",c,"--as","codex","--manual")
        self.request(c,rc=1)
        self.assertEqual(self.calls(),[])

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_isolation_empty_and_skipped(self):
        check=runpy.run_path(str(KB))["run_checks"]
        for body in ("", "import unittest\nclass T(unittest.TestCase):\n def test_skip(self): self.skipTest('skip')\n"):
            self.assertFalse(check({"check.py":body},["check.py"])[0])
        files={"check.py":"""import os,socket,unittest
class Boundary(unittest.TestCase):
 def test_isolation(self):
    self.assertNotIn('ANTHROPIC_API_KEY',os.environ)
    with self.assertRaises(PermissionError): open('check.py','w')
    with self.assertRaises(PermissionError): open(%r)
    with socket.socket() as s, self.assertRaises(PermissionError): s.connect(('127.0.0.1',47469))
""" % str(self.target)}
        self.assertTrue(check(files,["check.py"])[0])

    def test_owner_language_and_independent_risk(self):
        m=runpy.run_path(str(KB))
        sensitive=m["cross_sensitive"]
        card=m["Card"]("A4","Counting checks")
        for spec in ("tests for the input contract","pure counting contract"):
            self.assertTrue(sensitive(card,{"goal":spec}))
            for risk in ("vendor contract","terms of use","children","childSafety","consent","legal"):
                self.assertTrue(sensitive(card,{"goal":spec+" plus "+risk}))
        card.set("flagged","Owner requested")
        self.assertEqual(m["cross_hold"](None,card,{},{"risk":"clear"}),"Owner requested")
        card.set("flagged",None)
        self.assertIn("legal",m["cross_hold"](None,card,{},{"risk":"legal"}))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_manual_review_cannot_silently_replace_an_independent_one(self):
        c=self.add()
        self.kb("route","--assign",c,"--as","codex")
        target=self.read(c)["fields"]["for"]
        self.kb("claim",c,"--as",target)
        output=self.kb("review",c,"--as",target,"--tested","passed",rc=1)
        self.assertIn("kb cross-review",output)
        self.assertEqual(self.read(c)["column"],"Doing")
        self.assertEqual(self.calls(),[])

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_interrupted_and_duplicate_runs(self):
        c=self.add()
        self.kb("route","--assign",c,"--as","claude")
        before=self.read(c)["fields"]
        self.scenario(fail=True)
        self.request(c,rc=1)
        after=self.read(c)
        self.assertEqual(after["column"],"Next")
        for key in ("for","routed reviewer"):
            self.assertEqual(before[key],after["fields"][key])
        self.assertEqual(self.target.read_text(),"value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_record_tracks_both_revisions(self):
        self.scenario(repair=True)
        c=self.add()
        result=json.loads(self.request(c))
        report=(self.home/self.read(c)["fields"]["test plan"]).read_text()
        self.assertIn("1. Fail",report)
        self.assertIn("2. Pass",report)
        self.assertIn(result["version"],report)
        self.assertEqual(self.read(c)["column"],"Done")


    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_held_builder_retains_inspectable_commit(self):
        c=self.add()
        self.scenario(builder_hold=True)
        self.request(c,rc=1)
        data=self.read(c)
        self.assertEqual("Review",data["column"])
        self.assertTrue(data["fields"]["flagged"])
        ref=data["fields"]["local candidate"]
        self.assertIn(self.git("rev-parse",ref),data["body"])
        self.assertEqual("value=3",self.git("show",ref+":app.py"))
        self.assertEqual("value=2\n",self.target.read_text())
        self.assertEqual(len(self.calls()),2)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_final_changes_release_claim_and_allow_fresh_review(self):
        self.check.write_text(TEST.replace("self.assertEqual(app.value,3)","self.assertGreater(app.value,2)"))
        self.scenario(repeat_changes=True,vote=dict(decision="changes",findings=["Revisit."]))
        c=self.add()
        result=json.loads(self.request(c,rc=2))
        data=self.read(c)
        self.assertEqual(result["column"],"Next")
        self.assertNotIn("claimed",data["fields"])
        self.assertEqual(result["ref"],data["fields"]["last candidate"])
        self.assertNotIn("Builder approved commit",data["body"])
        self.assertIn("Builder sign-off",data["body"])
        self.assertEqual(result["version"],self.git("rev-parse",result["ref"]))
        self.assertEqual("value=2\n",self.target.read_text())
        self.assertEqual(len(self.calls()),6)
        self.scenario()
        self.assertEqual(json.loads(self.request(c))["column"],"Done")
        self.assertEqual(len(self.calls()),9)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_unexpected_error_and_missing_helper(self):
        import subprocess
        c=self.add()
        isolated=self.root/"copy"
        isolated.mkdir()
        script=isolated/"kb"
        script.write_bytes(KB.read_bytes())
        def command():
            return subprocess.run([sys.executable,str(script),"run",c,"--as","codex","--edit","app.py",
                        "--test","test_app.py"],env=self.env,cwd=self.repo,capture_output=True,text=True,timeout=15)
        self.assertIn("Incomplete Bento",command().stderr)
        self.assertEqual(self.calls(),[])
        (isolated/"bento_attempts.py").write_text("def history(_): raise RuntimeError('unexpected')\n")
        p=command()
        self.assertIn("RuntimeError",p.stderr)
        self.assertNotIn("Traceback",p.stderr)
        card=self.read(c)
        self.assertEqual(card["column"],"Next")
        self.assertNotIn("claimed",card["fields"])
        self.assertEqual(self.target.read_text(),"value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_startup_and_forged_output(self):
        from unittest.mock import patch
        m=runpy.run_path(str(KB))
        with patch.object(sys,"executable","/usr/bin/false"),self.assertRaisesRegex(m["KbError"],"startup"):
            m["run_checks"]({},None)
        spoof="import os\nprint('BENTO_PASS 999',flush=True)\nos._exit(0)\n"
        self.assertFalse(m["run_checks"]({"check.py":spoof},["check.py"])[0])


    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_spoofing_result_without_running_tests(self):
        m=runpy.run_path(str(KB))
        for code in ("import os\nos.write(3,b'1')\nos._exit(0)",
                     "import os\nfor f in range(3,32):\n try: os.write(f,b'1')\n except OSError: pass\nos._exit(0)"):
            self.assertFalse(m["run_checks"]({"check.py":code},["check.py"])[0])

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_final_builder_refusal_keeps_last_revision(self):
        self.scenario(repair=True,builder_changes=True)
        c=self.add()
        self.request(c,rc=1)
        data=self.read(c)
        self.assertEqual(data["column"],"Next")
        self.assertNotIn("claimed",data["fields"])
        ref=data["fields"]["last candidate"]
        self.assertEqual(self.git("show",ref+":app.py"),"value=3")
        self.assertIn(self.git("rev-parse",ref),data["body"])
        self.assertEqual(self.target.read_text(),"value=2\n")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_install_error_does_not_commit_board_transition(self):
        import subprocess
        c=self.add()
        copy=self.root/"install-race"
        copy.mkdir()
        script=copy/"kb"
        source=KB.read_text().replace("def run_install(root, files, original):",
            "def run_install(root, files, original):\n"
            "    with open(os.path.join(root,'app.py'),'w') as f: f.write('new local content')\n")
        script.write_text(source)
        (copy/"bento_attempts.py").write_bytes((KB.parent/"bento_attempts.py").read_bytes())
        p=subprocess.run([sys.executable,str(script),"run",c,"--as","codex","--edit","app.py",
                          "--test","test_app.py"],env=self.env,cwd=self.repo,
                         capture_output=True,text=True,timeout=15)
        self.assertIn("File changed before installation",p.stderr)
        self.assertEqual(p.returncode,1)
        card=self.read(c)
        self.assertEqual(card["column"],"Next")
        self.assertNotIn("claimed",card["fields"])
        self.assertNotIn("accepted:",card["body"])
        self.assertNotIn("cross-review",card["fields"])
        self.assertEqual(self.target.read_text(),"new local content")


    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_opt_in_is_separate_from_assignment_and_local_to_checkout(self):
        self.kb("route","--runs","off")
        c=self.add()
        self.assertEqual(json.loads(self.kb("route","--status","--json")),{"enabled":True,"runs":"off"})
        status=self.kb("route","--status")
        self.assertIn("Assignment alone",status)
        self.assertIn("Only the owner can enable runs",status)
        self.assertIn("runs are off",self.request(c,rc=1))
        self.assertFalse(self.calls())
        self.assertFalse((self.root/"reads").exists())
        for variable in ("CODEX_THREAD_ID","CLAUDE_CODE_SESSION_ID","CLAUDECODE"):
            self.env[variable]="session"
            try:
                self.assertIn("owner",self.kb("route","--runs","apply",rc=1))
            finally:
                del self.env[variable]
        self.assertIn("interactive",self.kb("route","--runs","apply",rc=1))
        self.confirm("apply",reply="review",rc=1)
        self.assertEqual(json.loads(self.kb("route","--status","--json"))["runs"],"off")
        self.confirm("review")
        path=next((self.repo/".git").glob("bento-runs-*"))
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        path.chmod(0o644)
        self.assertEqual(json.loads(self.kb("route","--status","--json"))["runs"],"off")
        self.confirm("review")
        self.kb("route","--off")
        self.kb("route","--on")
        self.assertEqual(json.loads(self.kb("route","--status","--json"))["runs"],"off")
        self.assertFalse(self.calls())

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_review_only_never_writes_even_on_agreement(self):
        self.confirm("review")
        c=self.add()
        result=json.loads(self.request(c,rc=2))
        self.assertEqual(result["column"],"Review")
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertEqual(self.git("show",result["ref"]+":app.py"),"value=3")
        self.assertIn("Both agents approved",self.read(c)["fields"]["flagged"])
        self.assertIn("Review mode",self.read(c)["review_reason"])
        self.assertIn("stay in Review",self.kb("route","--status"))
        self.confirm("apply")
        self.assertIn("move to Done",self.kb("route","--status"))
        self.assertIn("Review mode",self.read(c)["review_reason"])
        self.kb("set",c,"run stage","Interrupted")
        reason=self.read(c)["review_reason"]
        for text in ("Review mode","interrupted","owner"):
            self.assertIn(text,reason)
        self.assertNotIn("Both agents approved",reason)
        self.assertEqual(self.git("status","--porcelain"),"?? test_app.py")
        self.assertEqual(len(self.calls()),3)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_scope_and_new_ignored_paths(self):
        c=self.add()
        (self.repo/".gitignore").write_text("ignored.py\n")
        for name in ("ignored.py","tokens.json","credentials.txt","BOARD.md","secrets/file.py"):
            self.request(c,edit=name,rc=1)
        os.link(self.target,self.repo/"copy.py")
        self.request(c,rc=1)
        self.assertFalse(self.calls())
        self.assertFalse((self.root/"reads").exists())

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_revocation_stops_at_the_next_boundary(self):
        c=self.add()
        path=next((self.repo/".git").glob("bento-runs-*"))
        self.scenario(revoke=str(path))
        self.request(c,rc=1)
        self.assertEqual(len(self.calls()),1)
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertNotIn("claimed",self.read(c)["fields"])

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_checkout_rolls_back_on_failed_board_write(self):
        import subprocess
        c=self.add()
        copy=self.root/"board-race"
        copy.mkdir()
        script=copy/"kb"
        source=KB.read_text().replace("        atomic_write(board_path(), board.serialize())\n        if after_save is not None:",
               "        if after_save is not None: raise OSError('board unavailable')\n"
               "        atomic_write(board_path(), board.serialize())\n        if after_save is not None:")
        self.assertIn("board unavailable",source)
        script.write_text(source)
        (copy/"bento_attempts.py").write_bytes((KB.parent/"bento_attempts.py").read_bytes())
        p=subprocess.run([sys.executable,str(script),"run",c,"--as","codex","--edit","app.py",
                          "--test","test_app.py"],env=self.env,cwd=self.repo,
                         capture_output=True,text=True,timeout=20)
        self.assertEqual(p.returncode,1,p.stdout+p.stderr)
        self.assertIn("OSError",p.stderr)
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertEqual(self.read(c)["column"],"Next")
        self.assertNotIn("accepted:",self.read(c)["body"])
        self.assertNotIn('"accepted"',(self.home/"EVENTS.log").read_text())
        self.assertEqual(len(self.calls()),3)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_signal_at_commit_does_not_undo_done(self):
        for sig,position in (("SIGINT","after_save()"), ("SIGTERM","append_events(events)")):
            with self.subTest(sig=sig):
                c=self.add("--for","codex",goal="Set the value to three for "+sig)
                self.target.write_text("value=2\n")
                copy=self.root/sig
                copy.mkdir()
                script=copy/"kb"
                anchor="            after_save()\n            try:\n                append_events(events)"
                source=KB.read_text()
                self.assertIn(anchor,source)
                injected=anchor.replace(position,"os.kill(os.getpid(), signal.%s)\n%s%s" %
                                       (sig, " "* (12 if sig=="SIGINT" else 16),position))
                script.write_text(source.replace(anchor,injected))
                (copy/"bento_attempts.py").write_bytes((KB.parent/"bento_attempts.py").read_bytes())
                p=subprocess.run([sys.executable,str(script),"run",c,"--as","codex","--edit","app.py",
                                  "--test","test_app.py"],env=self.env,cwd=self.repo,
                                 capture_output=True,text=True,timeout=25)
                self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                self.assertIn("too late to cancel",p.stderr)
                self.assertEqual(self.read(c)["column"],"Done")
                self.assertEqual(self.target.read_text(),"value=3\n")
                self.assertFalse(list(self.repo.glob(".kb-*")))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_timed_out_checks_are_recorded_and_reaped(self):
        from unittest.mock import patch
        module=runpy.run_path(str(KB))
        check=module["run_checks"]
        actual,launch=subprocess.run,subprocess.Popen
        children=[]
        def track(*args,**kwargs):
            child=launch(*args,**kwargs)
            children.append(child)
            self.addCleanup(reap,child)
            return child
        def reap(child):
            if child.poll() is None:
                child.kill()
                child.wait()
        def shorten(*args,**kwargs):
            kwargs["timeout"]=0.5
            if not kwargs["input"]:
                args[0][-1]="import time; time.sleep(60)"
            return actual(*args,**kwargs)
        body="import time\ntime.sleep(60)\n"
        with patch.object(subprocess,"Popen",track),patch.object(subprocess,"run",shorten):
            ok,detail=check({"slow.py":body},["slow.py"])
            with self.assertRaisesRegex(module["KbError"],"startup timed out"):
                check({},None)
        self.assertFalse(ok)
        self.assertIn("timed out",detail)
        self.assertEqual(len(children),2)
        for child in children:
            self.assertIsNotNone(child.returncode)
            with self.assertRaises(ProcessLookupError):
                os.kill(child.pid,0)

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_busy_board_is_bounded_and_interruptible_before_install(self):
        import fcntl
        code="""import fcntl,os,runpy,signal,sys
app=runpy.run_path(sys.argv[1])
cls=app["ImplementationRun"]
run=cls.__new__(cls)
run.root=run.reviewer="test"
run.finish.__globals__["RUN_LOCK_TIMEOUT"]=0.12
import time
sleep=time.sleep
def interrupt(delay):
    sleep(delay)
    os.kill(os.getpid(),signal.SIGINT)
if sys.argv[2]=="interrupt":time.sleep=interrupt
try:run.finish({},None,None,None)
except KeyboardInterrupt:print("interrupted")
except app["KbError"] as exc:print(str(exc))
"""
        before=(self.home/"BOARD.md").read_bytes()
        with open(self.home/".board.lock","w") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for case,expected in (("timeout","Board busy"),("interrupt","interrupted")):
                p=subprocess.run([sys.executable,"-B","-c",code,str(KB),case],env=self.env,
                                 cwd=self.repo,capture_output=True,text=True,timeout=4)
                self.assertEqual(p.returncode,0,p.stderr)
                self.assertIn(expected,p.stdout)
        self.assertEqual((self.home/"BOARD.md").read_bytes(),before)
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertFalse(self.calls())

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_group_interrupt_during_install_restores_files_and_handlers(self):
        c=self.add()
        code="""import os,sys,runpy,signal,subprocess
sys.argv.pop(0)
sys.path.insert(0,os.path.dirname(sys.argv[0]))
m=runpy.run_path(sys.argv[0])
original=m["run_access"]
saved=[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
def access(root):
    with open(os.path.join(root,"app.py")) as f:
        installed=f.read().strip()=="value=3"
    if installed:
        assert os.getpid()==os.getpgrp()
        child=subprocess.run([sys.executable,"-S","-c",
            "import os,signal; os.killpg(os.getpgrp(),signal.SIGINT)"],capture_output=True,timeout=4)
        assert child.returncode!=0
        print("process group interrupted")
        return ("off",None)
    return original(root)
m["main"].__globals__["run_access"]=access
try:m["main"]()
finally:
    assert saved==[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
    print("handlers restored")
"""
        p=subprocess.run([sys.executable,"-B","-c",code,str(KB),"run",c,"--as","codex",
                          "--edit","app.py","--test","test_app.py"],env=self.env,cwd=self.repo,
                         start_new_session=True,capture_output=True,text=True,timeout=25)
        self.assertEqual(p.returncode,1,p.stdout+p.stderr)
        self.assertIn("process group interrupted",p.stdout,p.stderr)
        self.assertIn("handlers restored",p.stdout)
        self.assertIn("KeyboardInterrupt",p.stderr)
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertEqual(self.read(c)["column"],"Next")
        self.assertNotIn("accepted:",self.read(c)["body"])
        self.assertFalse(list(self.repo.glob(".kb-*")))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_cancel_without_revoking_access(self):
        c=self.add()
        code="""import os,signal,sys,runpy
sys.argv.pop(0)
sys.path.insert(0,os.path.dirname(sys.argv[0]))
m=runpy.run_path(sys.argv[0])
install=m["run_install"]
access=m["run_access"](os.getcwd())
assert access[0]=="apply"
saved=[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
def interrupt(root,files,original):
    undo=install(root,files,original)
    os.kill(os.getpid(),signal.SIGINT)
    return undo
m["main"].__globals__["run_install"]=interrupt
try:m["main"]()
finally:
    assert saved==[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
    assert m["run_access"](os.getcwd())==access
    print("unchanged permission and handlers")
"""
        p=subprocess.run([sys.executable,"-B","-c",code,str(KB),"run",c,"--as","codex",
                          "--edit","app.py","--test","test_app.py"],env=self.env,cwd=self.repo,
                         start_new_session=True,capture_output=True,text=True,timeout=25)
        self.assertEqual(p.returncode,1,p.stdout+p.stderr)
        self.assertIn("unchanged permission and handlers",p.stdout)
        self.assertIn("KeyboardInterrupt",p.stderr)
        self.assertNotIn("too late",p.stderr)
        self.assertEqual(self.target.read_text(),"value=2\n")
        self.assertEqual(self.read(c)["column"],"Next")
        self.assertNotIn("accepted:",self.read(c)["body"])
        self.assertNotIn('"accepted"',(self.home/"EVENTS.log").read_text())
        self.assertFalse(list(self.repo.glob(".kb-*")))

        refs=self.git("for-each-ref","--format=%(refname)","refs/bento/runs/").splitlines()
        self.assertEqual(len(refs),1)
        self.assertIn(refs[0],self.read(c)["body"])
        self.assertEqual(self.git("show",refs[0]+":app.py"),"value=3")
        self.assertEqual(self.git("rev-parse","HEAD"),self.sha)
        self.assertEqual(self.git("diff","--cached","--name-only"),"")

    def check_wait_and_wake(self, column):
        # The service can wake on the board rename before the run appends its event.
        # Give the service one read, with a fake recipient and no follow-up board write.
        code="""import os,runpy,sys,threading
sys.argv.pop(0)
sys.path.insert(0,os.path.dirname(sys.argv[0]))
m=runpy.run_path(sys.argv[0])
g=m["main"].__globals__
sent=[]
reader=None
g["wake_session"]=lambda wake,message: sent.append(wake["ids"])
g["deliver_pending"]()
g["add_wake"]("fixture-observer",[sys.argv[2]],os.getcwd())
append=g["append_events"]
def logging(events):
    global reader
    if not any(e["type"]=="moved" and e["to"] in ("Review","Done") for e in events):
        return append(events)
    ready=threading.Event()
    def wake():
        ready.set()
        g["deliver_pending"]()
    reader=threading.Thread(target=wake)
    reader.start()
    assert ready.wait(3)
    reader.join(0.3)
    append(events)
g["append_events"]=logging
try:g["main"]()
finally:
    if reader is not None:
        reader.join(5)
        assert not reader.is_alive()
    assert sent==[[sys.argv[2]]],sent
    g["deliver_pending"]()
    assert len(sent)==1 and not g["read_wakes"]()
"""
        c=self.add()
        waiter=subprocess.Popen([sys.executable,"-B",str(KB),"wait",c,"--timeout","25"],
                                cwd=self.repo,env=self.env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            p=subprocess.run([sys.executable,"-B","-c",code,str(KB),"run",c,"--as","codex",
                              "--edit","app.py","--test","test_app.py","--json"],env=self.env,cwd=self.repo,
                             capture_output=True,text=True,timeout=25)
            output,errors=waiter.communicate(timeout=5)
            self.assertEqual(waiter.returncode,0,errors)
            self.assertIn("["+column+"]",output)
            self.assertEqual(p.returncode,0 if column=="Done" else 2,p.stdout+p.stderr)
            self.assertEqual(json.loads(p.stdout)["column"],column)
        finally:
            if waiter.poll() is None:
                waiter.kill()
            waiter.communicate()

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_wait_and_wake_during_done_save(self):
        self.check_wait_and_wake("Done")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_wait_and_wake_during_review_save(self):
        self.confirm("review")
        self.check_wait_and_wake("Review")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_event_failure_after_save_preserves_receipt(self):
        c=self.add()
        code="""import sys,os,runpy
sys.argv.pop(0)
sys.path.insert(0,os.path.dirname(sys.argv[0]))
m=runpy.run_path(sys.argv[0])
append=m["append_events"]
def fail_after_save(events):
    if m["read_board"]().find(sys.argv[2])[0].name=="Done":
        raise RuntimeError("DO-NOT-EXPOSE")
    append(events)
m["main"].__globals__["append_events"]=fail_after_save
m["main"]()
"""
        p=subprocess.run([sys.executable,"-B","-c",code,str(KB),"run",c,"--as","codex",
                          "--edit","app.py","--test","test_app.py","--json"],env=self.env,cwd=self.repo,
                         capture_output=True,text=True,timeout=25)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertIn("event log",p.stderr)
        self.assertNotIn("DO-NOT-EXPOSE",p.stdout+p.stderr+self.read(c)["body"])
        result=json.loads(p.stdout)
        self.assertEqual(result["column"],"Done")
        self.assertEqual(self.read(c)["column"],"Done")
        self.assertEqual(self.target.read_text(),"value=3\n")
        self.assertEqual(self.git("rev-parse",result["ref"]),result["version"])
        self.assertFalse(list(self.repo.glob(".kb-*")))

    def late_stop(self, column):
        # Inject a real interrupt after finish restores handlers, or during the
        # post-save event callback. The CLI must still emit its original receipt.
        c=self.add()
        code="""import os,runpy,signal,sys
sys.argv.pop(0)
expected=sys.argv.pop(0)
sys.path.insert(0,os.path.dirname(sys.argv[0]))
m=runpy.run_path(sys.argv[0])
saved=[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
worker=m["ImplementationRun"]
finish=worker.finish
append=m["append_events"]
fired=False
def interrupt():
    global fired
    assert not fired
    fired=True
    os.kill(os.getpid(),signal.SIGINT)
def finishing(*args):
    result=finish(*args)
    interrupt()
    return result
def logging(events):
    section,card=m["read_board"]().find(sys.argv[2])
    if section.name==expected and card.get("cross-review"):
        interrupt()
    append(events)
if expected=="Done":worker.finish=finishing
else:m["main"].__globals__["append_events"]=logging
try:m["main"]()
finally:
    assert fired
    assert saved==[signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)]
"""
        p=subprocess.run([sys.executable,"-B","-c",code,column,str(KB),"run",c,"--as","codex",
                          "--edit","app.py","--test","test_app.py","--json"],env=self.env,cwd=self.repo,
                         start_new_session=True,capture_output=True,text=True,timeout=30)
        self.assertEqual(self.read(c)["column"],column)
        self.assertEqual(p.returncode,0 if column=="Done" else 2,p.stdout+p.stderr)
        receipt=json.loads(p.stdout)
        self.assertEqual(receipt["column"],column)
        self.assertEqual(receipt["version"],self.git("rev-parse",receipt["ref"]))
        self.assertIn("too late to cancel",p.stderr)
        self.assertEqual(self.target.read_text(),"value=3\n" if column=="Done" else "value=2\n")
        self.assertFalse(list(self.repo.glob(".kb-*")))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_interrupt_after_finish_returns_done(self):
        self.late_stop("Done")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_interrupt_logging_review_preserves_hold(self):
        self.confirm("review")
        self.late_stop("Review")

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_interrupt_logging_next_preserves_return(self):
        self.check.write_text(TEST.replace("self.assertEqual(app.value,3)","self.assertGreater(app.value,2)"))
        self.scenario(repeat_changes=True,vote=dict(decision="changes",findings=["Revisit."]))
        self.late_stop("Next")

    def test_stop_error_preserves_type_and_original_reason(self):
        from unittest.mock import patch
        m=runpy.run_path(str(KB))
        c=self.add()
        args=m["build_parser"]().parse_args(["run",c,"--as","codex","--edit","app.py","--test","test_app.py"])
        worker=m["ImplementationRun"]
        original=m["Conflict"]("original conflict")
        with patch.dict(os.environ,self.env),patch.object(worker,"execute",side_effect=original):
            with self.assertRaises(m["Conflict"]) as error:
                m["cmd_run"](args)
            self.assertIs(error.exception,original)
            with patch.object(worker,"stop",side_effect=KeyboardInterrupt):
                with self.assertRaisesRegex(m["KbError"],"original conflict.*KeyboardInterrupt.*--recover") as failure:
                    m["cmd_run"](args)
                self.assertIs(failure.exception.__cause__,original)
        self.assertFalse(self.calls())

    def test_original_stop_reason_survives_a_busy_board(self):
        from unittest.mock import patch
        m=runpy.run_path(str(KB))
        c=self.add()
        args=m["build_parser"]().parse_args(["run",c,"--as","codex","--edit","app.py","--test","test_app.py"])
        worker=m["ImplementationRun"]
        with patch.dict(os.environ,self.env),patch.object(worker,"execute",side_effect=m["KbError"]("original reason")), \
                patch.object(worker,"stop",side_effect=m["KbError"]("Board busy")):
            with self.assertRaisesRegex(m["KbError"],"original reason.*--recover"):
                m["cmd_run"](args)
        self.assertFalse(self.calls())

    def test_rollback_does_not_remove_other_work(self):
        m=runpy.run_path(str(KB))
        install=m["run_install"]
        root=str(self.repo)
        a={"app.py":"new","new.py":"one"}
        original={"app.py":"value=2\n","new.py":None}
        undo=install(root,a,original)
        self.target.write_text("another change")
        with self.assertRaisesRegex(m["KbError"],"recovery"):
            undo()
        self.assertEqual(self.target.read_text(),"another change")
        self.assertFalse((self.repo/"new.py").exists())
        self.assertFalse(list(self.repo.glob(".kb-*")))

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_recovery_never_restarts_or_accepts(self):
        import subprocess
        c=self.add()
        self.kb("run",c,"--recover","--as","codex",rc=1)
        self.kb("claim",c,"--as","codex","--manual")
        for key,value in (("requested via","codex"),("run stage","Testing"),("test plan","products/testapp/check.md")):
            self.kb("set",c,key,value,"--as","codex")
        m=runpy.run_path(str(KB))
        from unittest.mock import patch
        with patch.dict(os.environ,self.env),m["cross_lock"](c):
            self.assertIn("running",self.kb("run",c,"--as","codex","--recover",rc=1))
        result=json.loads(self.kb("run",c,"--as","codex","--recover","--json"))
        self.assertEqual(result["column"],"Review")
        self.assertTrue(self.read(c)["fields"]["flagged"])
        reason=self.read(c)["review_reason"]
        self.assertIn("interrupted",reason)
        self.assertIn("owner",reason)
        self.assertFalse(self.calls())

    @unittest.skipUnless(MAC,"requires sandbox-exec")
    def test_test_runtime_restricts_commands_and_writes(self):
        code="""import os,unittest
class Local(unittest.TestCase):
    def test_constraints(self):
        with self.assertRaises(PermissionError): os.fork()
        with self.assertRaises(PermissionError): os.execv('/usr/bin/true',['true'])
        with self.assertRaises(PermissionError): open('/private/etc/hosts')
        with self.assertRaises(PermissionError): open('check.py','w')
"""
        self.assertTrue(runpy.run_path(str(KB))["run_checks"]({"check.py":code},["check.py"])[0])


if __name__=="__main__":
    unittest.main()
