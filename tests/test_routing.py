"""Run with python3 -B tests/test_routing.py. Provider traffic is entirely simulated."""
import concurrent.futures
import datetime
import fcntl
import json
import os
import runpy
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

if __package__:
    from .test_cross_review import BoardFixture, KB
else:
    from test_cross_review import BoardFixture, KB


LIMITS = r'''
if any(x in sys.argv for x in ("auth", "/usage", "app-server")):
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY", "UNRELATED_ENV"} & set(os.environ)
    with (path/'reads').open('a') as log:
        print(sys.argv[1:],file=log)
    operation = "usage" if "/usage" in sys.argv else "auth" if "auth" in sys.argv else "app-server"
    if operation=="usage":
        assert sys.argv[-2:]==["--","/usage"] and os.isatty(0)
        assert os.environ["CLAUDE_CODE_SKIP_PROMPT_HISTORY"]=="1"
        assert sys.argv[sys.argv.index("--tools")+1]==""
        assert sys.argv[sys.argv.index("--setting-sources")+1]==""
        if cfg.get("trust"):
            print("Do you trust this folder?",flush=True)
            sys.exit(0)
    if cfg.get("hang")==operation:
        (path/"probe-pid").write_text(str(os.getpid()))
        time.sleep(9)
    if "auth" in sys.argv:
        print(json.dumps(dict(loggedIn=True,authMethod=cfg.get("method","claude.ai"),
                              subscriptionType="max",apiProvider="firstParty")))
    elif "/usage" in sys.argv:
        assert "--safe-mode" in sys.argv and "--strict-mcp-config" in sys.argv
        print("Current week (all models) %s%% used" % cfg.get("claude_used",14))
        print("Current week (Fable) 98% used")
        print("Usage credits are off", flush=True)
    else:
        for line in sys.stdin:
            row=json.loads(line)
            method=row["method"]
            if method=="initialized":
                continue
            if method=="initialize":
                result={}
            elif method=="account/read":
                result={"account":{"type":cfg.get("account","chatgpt")}}
            else:
                assert method=="account/rateLimits/read"
                result={"rateLimitsByLimitId":{"codex":{"primary":{"usedPercent":cfg.get("codex_used",19),
                        "windowDurationMins":10080,"resetsAt":int(time.time())+7200}}}}
            print(json.dumps(dict(id=row["id"],result=result)),flush=True)
    sys.exit(0)
'''


class Routing(BoardFixture):
    def setUp(self):
        super().setUp()
        for name in ("claude","codex"):
            f=self.root/name
            f.write_text(f.read_text().replace("prompt = sys.stdin.read()", LIMITS+"\nprompt = sys.stdin.read()"))
        self.env["ANTHROPIC_BASE_URL"]="https://disabled.invalid"
        self.flag=self.home/".kb-routing-enabled"
        self.cache=self.home/".kb-capacity.json"
        self.board=self.home/"BOARD.md"
        self.addCleanup(self.check_limits_cleanup)

    def check_limits_cleanup(self):
        self.assertEqual(list(self.root.glob("bento-limits-*"))+list(self.home.glob(".kb-limits-*")),[])

    def limits(self,codex,claude,age=0):
        now=int(time.time())
        def row(n):
            return [{"remaining":n, "reset":now+7200, "minutes":10080}]
        self.cache.write_text(json.dumps({"at":now-age, "limits":{"codex":row(codex),"claude":row(claude)}}))
        self.flag.write_text("1\n")

    def add(self,title="Demo",*extra):
        return self.kb("add",title,"-p","testapp","--to","next","--done-when","It works.",
                       "--as","codex",*extra).split()[1]

    def test_subscription_reads_cache_and_off(self):
        before=self.board.read_bytes()
        result=json.loads(self.kb("route","--on","--as","codex","--json"))
        self.assertTrue(result["enabled"])
        self.assertEqual(result["remaining"],{"codex":81,"claude":86})
        self.assertTrue(result["review_ready"])
        self.assertEqual(result["builder"],"codex")
        self.assertEqual(self.cache.stat().st_mode & 0o777,0o600)
        saved=json.loads(self.cache.read_text())
        self.assertEqual(set(saved),{"at","limits"})
        for windows in saved["limits"].values():
            self.assertEqual(set(windows[0]),{"remaining","reset","minutes"})
        reads=(self.root/"reads").read_text()
        self.assertEqual(len(reads.splitlines()),3)
        self.assertIn("Claude builds",self.kb("route","--as","claude"))
        self.assertEqual(reads,(self.root/"reads").read_text())
        self.kb("route","--off")
        self.assertFalse(self.flag.exists())
        self.assertEqual(before,self.board.read_bytes())
        self.assertEqual(self.calls(),[])

    def test_invalid_credentials_and_expired_or_corrupt_cache(self):
        for cfg in (dict(method="api_key"),dict(account="apiKey")):
            self.scenario(**cfg)
            self.assertIn("Verify both",self.kb("route","--on",rc=1))
            self.assertFalse(self.flag.exists())
            self.assertIsNone(json.loads(self.kb("route","--json"))["builder"])
        self.scenario()
        for value,age in ((5,360),(False,0),(190,0)):
            self.limits(value,3,age)
            self.assertEqual(json.loads(self.kb("route","--json"))["remaining"]["codex"],81)
        self.assertEqual(self.calls(),[])

    def test_preview_queue_and_recipient_claim_both_directions(self):
        for who,other,counts in (("claude","codex",(80,30)),("codex","claude",(24,82))):
            self.limits(*counts)
            card=self.add(who)
            before=self.board.read_bytes()
            result=json.loads(self.kb("next","--as",who,"--json"))
            self.assertEqual(result["route"]["builder"],other)
            self.assertEqual(result["route"]["reviewer"],who)
            self.assertEqual(before,self.board.read_bytes())
            self.assertIn("Queued",self.kb("claim",card,"--as",who,"--also",rc=2))
            data=self.read(card)
            self.assertEqual(data["column"],"Next")
            self.assertEqual(data["fields"]["for"],other)
            self.assertNotIn("claimed",data["fields"])
            self.kb("claim",card,"--as",who,"--also",rc=1)
            self.kb("claim",card,"--as",other,"--also")
            data=self.read(card)
            self.assertEqual(data["column"],"Doing")
            self.assertEqual(data["fields"]["routed reviewer"],who)
        self.assertEqual(self.calls(),[])

    def test_preserve_pins_direct_requests_and_non_feature_work(self):
        self.limits(20,90)
        for extra,flag in ((["--for","codex"],[]),(["--kind","release"],[]),([],["--manual"]),
                           (["--kind","writing"],["--asked","Make the change"])):
            card=self.add("Pinned",*extra)
            self.kb("claim",card,"--as","codex","--also",*flag)
            self.assertNotIn("routed reviewer",self.read(card)["fields"])
            self.kb("route","--assign",card,rc=1)
        direct=self.add()
        self.assertIn("kb run",self.kb("claim",direct,"--as","codex","--asked","Build",rc=1))
        self.assertEqual("Next",self.read(direct)["column"])
        self.kb("route","--off")
        card=self.add()
        self.kb("claim",card,"--as","codex","--also")
        self.assertNotIn("routed reviewer",self.read(card)["fields"])

    def test_wait_and_recheck_on_queued_pickup(self):
        self.limits(7,3)
        card=self.add()
        before=self.board.read_bytes()
        self.assertIn("Wait",self.kb("claim",card,"--as","codex",rc=1))
        self.assertEqual(before,self.board.read_bytes())
        self.limits(80,6)
        choice=json.loads(self.kb("route","--assign",card,"--json"))
        self.assertFalse(choice["review_ready"])
        self.kb("route","--assign",card,rc=1)
        self.limits(3,82)
        self.assertIn("Queued",self.kb("claim",card,"--as","codex",rc=2))
        self.assertEqual(self.read(card)["column"],"Next")
        self.assertEqual(self.read(card)["fields"]["for"],"claude")
        self.assertEqual(self.read(card)["fields"]["routed reviewer"],"codex")
        self.kb("handoff",card,"--to","claude","--as","codex")
        self.assertNotIn("routed reviewer",self.read(card)["fields"])

    def test_no_reassigning_ineligible_cards_or_half_claims(self):
        self.limits(27,88)
        pinned=self.add("Pin","--for","codex")
        release=self.add("Publish","--kind","release")
        blocked=self.add("Dependency")
        self.kb("block",blocked,"Missing check")
        free=self.add("Free")
        before=self.board.read_bytes()
        for card in (pinned,release,blocked):
            self.kb("route","--assign",card,rc=1)
        self.kb("claim",free,pinned,"--as","codex",rc=1)
        self.assertEqual(before,self.board.read_bytes())
        self.kb("route","--assign",free)
        self.kb("set",free,"for","any","--as","codex")
        self.assertNotIn("routed reviewer",self.read(free)["fields"])

    def test_external_review_is_advice_until_explicitly_qualified(self):
        card=self.new()
        self.limits(80,83)
        good=dict(decision="approve",risk="clear",tests_sufficient=True,summary="Correct",findings=[])
        with patch.dict(os.environ,self.env,clear=True):
            k=runpy.run_path(str(KB),run_name="adapter_test")
            k["DEFAULT_REVIEWERS"]["codex"]="third"
            k["REVIEW_BACKENDS"]["third"]=dict(label="Fixture",family="other",unmetered=True,
                                                  available=lambda:90,review=lambda *_:good)
            args=k["build_parser"]().parse_args(self.approve(card)+["--root",str(self.repo)])
            with patch("builtins.print"),self.assertRaises(SystemExit) as stop:
                k["cmd_cross_review"](args)
            self.assertEqual(stop.exception.code,2)
        data=self.read(card)
        self.assertEqual(data["column"],"Review")
        self.assertIn("advisory",data["fields"]["flagged"])
        self.assertFalse(self.calls())

    def test_exact_approval_both_ways_no_api_keys(self):
        self.limits(78,80)
        for who,other in (("claude","codex"),("codex","claude")):
            card=self.new(who)
            self.assertEqual(self.read(card)["fields"]["routed reviewer"],other)
            self.kb(*self.approve(card,who))
            self.assertEqual(self.read(card)["column"],"Done")
            agent,argv,env,_,_=self.calls()[-1]
            self.assertEqual(agent,other)
            self.assertFalse({"ANTHROPIC_API_KEY","OPENAI_API_KEY","ANTHROPIC_BASE_URL"} & set(env))
            if agent=="claude":
                self.assertIn("--safe-mode",argv)
                self.assertNotIn("--bare",argv)

    def test_review_waits_without_sending_or_accepting(self):
        self.limits(75,12)
        card=self.new()
        self.scenario(claude_used=96)
        cmd=self.approve(card)
        self.kb(*cmd,"--preview")
        self.assertFalse((self.root/"reads").exists())
        self.assertIn("waiting",self.kb(*cmd,rc=1))
        self.kb("route","--off")
        self.assertIn("subscription-only",self.kb(*cmd,"--max-usd","0.10",rc=1))
        self.assertEqual(self.calls(),[])
        self.scenario(fail=True)
        self.kb(*cmd,rc=1)
        self.assertEqual(len(self.calls()),1)
        self.assertNotIn("cross-review",self.read(card)["fields"])
        self.assertEqual(self.read(card)["column"],"Doing")
        self.kb("handoff",card,"--to","claude","--as","codex")
        self.assertNotIn("routed reviewer",self.read(card)["fields"])

    def reads(self):
        log=self.root/"reads"
        return log.read_text().splitlines() if log.exists() else []

    def test_next_is_cache_only_even_if_missing_invalid_or_stale(self):
        self.flag.write_text("1\n")
        card=self.add()
        original=self.board.read_bytes()
        for state in ("absent","invalid","expired","fresh"):
            if state=="invalid":
                self.cache.write_text("not json")
            elif state in ("expired","fresh"):
                self.limits(85,35,age=350 if state=="expired" else 0)
            prev=self.cache.read_bytes() if self.cache.exists() else None
            view=json.loads(self.kb("next","--as","claude","--json"))
            self.assertEqual(view["next"]["id"],card)
            self.assertEqual(view["route"]["builder"],"codex" if state=="fresh" else None)
            self.assertEqual(self.reads(),[])
            self.assertEqual(self.cache.read_bytes() if self.cache.exists() else None,prev)
            self.assertEqual(self.board.read_bytes(),original)
        self.assertFalse((self.home/".kb-capacity.lock").exists())

    def test_failed_provider_backoff_is_independent_and_refresh_bypasses_it(self):
        card=self.add()
        self.flag.write_text("1\n")
        self.scenario(account="apiKey")
        for _ in range(2):
            self.assertIn("Wait for Codex",self.kb("claim",card,"--as","claude",rc=1))
            self.kb("next","--as","claude")
        self.assertEqual(len(self.reads()),3)
        data=json.loads(self.cache.read_text())
        self.assertEqual(data["limits"]["codex"],[])
        claude_time=data["at"]["claude"]
        data["at"]["codex"]-=31
        self.cache.write_text(json.dumps(data))
        self.kb("claim",card,"--as","claude",rc=1)
        self.assertEqual(len(self.reads()),4)
        self.assertIn("app-server",self.reads()[-1])
        self.assertEqual(json.loads(self.cache.read_text())["at"]["claude"],claude_time)
        self.scenario()
        self.kb("route","--refresh")
        self.assertEqual(len(self.reads()),7)
        self.kb("claim",card,"--as","claude")
        self.assertEqual(len(self.reads()),7)
        self.assertEqual(self.read(card)["column"],"Doing")

    def test_legacy_cache_and_past_reset_refresh_only_affected_provider(self):
        self.limits(60,75)
        self.kb("route")
        self.assertEqual(self.reads(),[])
        data=json.loads(self.cache.read_text())
        data["limits"]["claude"][0]["reset"]=int(time.time())-5
        self.cache.write_text(json.dumps(data))
        view=json.loads(self.kb("route","--json"))
        self.assertEqual(view["remaining"],{"codex":60,"claude":86})
        self.assertEqual(len(self.reads()),2)
        self.assertNotIn("app-server"," ".join(self.reads()))

    def test_concurrent_misses_share_one_read(self):
        self.scenario(account="apiKey")
        def read(_):
            return json.loads(self.kb("route","--json"))["remaining"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(read,range(3))),[{"codex":None,"claude":86}]*3)
        self.assertEqual(len(self.reads()),3)

    def test_manual_and_routed_review_check_only_the_reviewer(self):
        for manual in (True,False):
            for builder,reviewer in (("codex","claude"),("claude","codex")):
                if manual:
                    self.kb("route","--off")
                else:
                    self.limits(80,82)
                card=self.new(builder)
                self.limits(80,82)
                # Make the builder CLI unusable. Neither its sign-in nor its usage should be read.
                self.scenario(account="apiKey" if builder=="codex" else "chatgpt",
                              method="api_key" if builder=="claude" else "claude.ai")
                before=len(self.reads())
                cache=self.cache.read_bytes()
                self.kb(*self.advice(card,builder))
                rows=self.reads()[before:]
                self.assertEqual(len(rows),2 if reviewer=="claude" else 1)
                self.assertEqual("app-server" in str(rows),reviewer=="codex")
                self.assertEqual("/usage" in str(rows),reviewer=="claude")
                self.assertEqual(self.calls()[-1][0],reviewer)
                self.assertEqual(cache,self.cache.read_bytes())

    def test_review_ignores_builder_lock_and_rechecks_low_or_missing_reviewer(self):
        self.limits(75,82)
        card=self.new("claude")
        with (self.home/".kb-capacity.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for cfg in (dict(account="apiKey"),dict(codex_used=95)):
                self.scenario(**cfg)
                self.assertIn("waiting",self.kb(*self.advice(card,"claude"),rc=1))
                self.assertFalse(self.calls())
        self.assertEqual(len(self.reads()),2)
        self.assertTrue(all("app-server" in row for row in self.reads()))
        self.assertNotIn("cross-review",self.read(card)["fields"])

    def test_newly_eligible_builder_can_pick_up_an_automatic_queue(self):
        for explicit in (True,False):
            self.limits(85,30)
            card=self.add()
            self.kb("claim",card,"--as","claude","--also",rc=2)
            self.limits(5,80)
            before=self.board.read_bytes()
            preview=json.loads(self.kb("next","--as","claude","--json"))
            self.assertEqual(preview["next"]["id"],card)
            self.assertEqual(preview["route"]["builder"],"claude")
            self.assertEqual(before,self.board.read_bytes())
            self.kb("claim",*([card] if explicit else []),"--as","claude","--also")
            state=self.read(card)
            self.assertEqual(state["column"],"Doing")
            self.assertEqual(state["fields"]["for"],"claude")
            self.assertEqual(state["fields"]["routed reviewer"],"codex")
            self.limits(89,4)
            self.kb("route","--assign",card,rc=1)
            self.assertEqual(self.read(card),state)

    def test_explicit_requeue_respects_pins_handoffs_dependencies_and_threshold(self):
        self.limits(91,24)
        card=self.add("Auto")
        pinned=self.add("Pinned","--for","codex")
        handoff=self.add("Handoff")
        blocked=self.add("Blocked")
        for c in (card,handoff,blocked):
            self.kb("route","--assign",c)
        self.kb("handoff",handoff,"--to","codex","--as","claude")
        self.kb("block",blocked,"Waiting")
        self.limits(15,97)
        self.kb("route","--assign",card,rc=1)
        self.kb("claim",card,"--as","claude",rc=1)
        self.limits(5,6)
        self.kb("route","--assign",card,rc=1)
        self.limits(5,97)
        before=self.board.read_bytes()
        for c in (pinned,handoff,blocked):
            self.kb("route","--assign",c,rc=1)
            self.kb("claim",c,"--as","claude",rc=1)
        self.assertEqual(before,self.board.read_bytes())
        self.kb("route","--assign",card)
        self.assertEqual(self.read(card)["fields"]["for"],"claude")
        self.assertEqual(self.read(card)["fields"]["routed reviewer"],"codex")

    def test_unknown_capacity_never_steals_a_queued_card(self):
        self.limits(82,23)
        card=self.add()
        self.kb("route","--assign",card)
        before=self.board.read_bytes()
        self.scenario(account="apiKey")
        self.kb("route","--refresh")
        for who in ("codex","claude"):
            self.kb("claim",card,"--as",who,rc=1)
        self.assertEqual(before,self.board.read_bytes())
        self.kb("route","--off")
        self.kb("claim",card,"--as","claude",rc=1)
        self.assertEqual(before,self.board.read_bytes())

    def test_concurrent_requeue_cannot_duplicate_or_steal_work(self):
        self.limits(80,20)
        card=self.add()
        self.kb("route","--assign",card)
        self.limits(3,78)
        def attempt(who):
            return subprocess.run([sys.executable,str(KB),"claim",card,"--as",who],cwd=self.repo,
                                  env=self.env,capture_output=True,timeout=10).returncode
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            codes=list(pool.map(attempt,("codex","claude")))
        self.assertIn(codes,([2,0],[1,0]))
        state=self.read(card)
        self.assertEqual(state["column"],"Doing")
        self.assertEqual(state["fields"]["routed reviewer"],"codex")
        self.assertTrue(state["fields"]["claimed"].startswith("claude "))


    def test_usage_trust_screen_and_hung_probes_stop_without_a_vote(self):
        with patch.dict(os.environ,self.env,clear=True):
            k=runpy.run_path(str(KB),run_name="probe_test")
            self.scenario(trust=True)
            self.assertEqual(k["read_claude"](timeout=1),[])
            for name,operation in (("codex","app-server"),("claude","usage")):
                self.scenario(hang=operation)
                with self.subTest(provider=name):
                    if name=="codex":
                        with self.assertRaises(ValueError):
                            k["read_codex"](timeout=.65)
                    else:
                        self.assertEqual(k["read_claude"](timeout=.65),[])
                    pid=int((self.root/"probe-pid").read_text())
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid,0)
            self.assertFalse(self.calls())

    def test_missing_workspace_stops_before_usage_or_lock_creation(self):
        missing=self.root/"uninitialized"
        self.env["BENTO_HOME"]=str(missing)
        self.assertIn("Initialize",self.kb("route","--refresh",rc=1))
        self.assertIn("No workspace",self.kb("claim","--as","claude",rc=1))
        self.assertFalse(missing.exists())
        self.assertFalse(self.reads())

    def test_preview_skips_healthy_automatic_assignment_at_build_floor(self):
        self.limits(80,20)
        card=self.add()
        self.kb("route","--assign",card)
        before=self.board.read_bytes()
        for remaining in (80,15):
            self.limits(remaining,91)
            view=json.loads(self.kb("next","--as","claude","--json"))
            self.assertIsNone(view["next"])
            self.assertNotIn("route",view)
            self.assertEqual(self.board.read_bytes(),before)
        self.limits(14,91)
        view=json.loads(self.kb("next","--as","claude","--json"))
        self.assertEqual(view["next"]["id"],card)
        self.assertEqual(view["route"]["builder"],"claude")
        self.assertEqual(self.board.read_bytes(),before)
        self.assertFalse(self.reads())

    def test_hung_claude_auth_is_reaped_before_review(self):
        self.limits(81,80)
        card=self.new("codex")
        self.scenario(hang="auth")
        self.assertIn("waiting",self.kb(*self.advice(card,"codex"),rc=1))
        self.assertEqual(len(self.reads()),1)
        self.assertIn("auth",self.reads()[0])
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root/"probe-pid").read_text()),0)
        self.assertFalse(self.calls())
        self.assertNotIn("cross-review",self.read(card)["fields"])


    def test_simultaneous_claims_have_one_builder(self):
        self.limits(80,82)
        card=self.add()
        def claim(who):
            return subprocess.run([sys.executable,str(KB),"claim",card,"--as",who],cwd=self.repo,
                                  env=self.env,capture_output=True,timeout=10).returncode
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(claim,("claude","codex"))),[0,1])
        data=self.read(card)
        self.assertEqual(data["column"],"Doing")
        self.assertNotEqual(data["fields"]["claimed"].split()[0],data["fields"]["routed reviewer"])


class Policy(unittest.TestCase):
    def setUp(self):
        self.k=runpy.run_path(str(KB),run_name="routing_test")

    def test_active_windows_resets_and_headroom(self):
        window=self.k["window"]
        now=int(time.time())
        limits={"codex":[window(20,10080,now+500),window(85,300,now+100)],"claude":[window(90,10080)]}
        choose=self.k["choose_route"]
        self.assertEqual(choose(limits,"claude")["builder"],"codex")
        self.assertTrue(choose(limits)["review_ready"])
        limits["claude"]=[window(77,300,now+120)]
        self.assertEqual(choose(limits)["builder"],"codex")
        self.assertEqual(choose(limits,"claude")["builder"],"claude")
        limits["codex"][1]["reset"]=now-1
        self.assertIsNone(choose(limits)["builder"])
        limits["codex"]=[]
        self.assertIsNone(choose(limits)["builder"])

    def test_cli_formats_and_caps(self):
        parse=self.k["claude_windows"]
        raw=b"Current session 92% used\nCurrent week (all models) \x1b[31m14% used\nCurrent week (Fable) 98% used\nUsage credits are off"
        self.assertEqual([w["remaining"] for w in parse(raw)],[8,86])
        for fragment in (b"Current week 8% used",b"Current week (all models) 8% used",b"98% of activity"):
            self.assertEqual(parse(fragment),[])
        self.assertEqual(parse(raw.replace(b"credits are off",b"credits are on")),[])
        self.assertEqual(parse(raw.replace(b"92%",b"?")),[])
        with self.assertRaises(ValueError):
            parse(raw.replace(b"14%",b"140%"))
        caps=self.k["codex_windows"]
        self.assertEqual(caps({"rateLimits":{"spendControlReached":True}})[0]["remaining"],0)
        self.assertEqual(caps({"rateLimits":{"primary":None,"secondary":None}}),[])
        with self.assertRaises(ValueError):
            caps({"rateLimitsByLimitId":{"other":{}}})

    def test_recorded_usage_labels_and_clock_rollovers(self):
        # Normalized excerpts from Claude Code 2.1.308 /usage. Values and dates
        # are fixture data, unrelated screen content and account details omitted.
        now=datetime.datetime(2026,12,28,19,45)
        raw=(b"0 input, 0 output\\r\\nCurrent week (all models) 16% used Resets Jan 2 at 8pm "
             b"Current week (Fable) 0% used Resets Jan 2 at 8pm Usage credits are off")
        with patch.object(time,"time",return_value=now.timestamp()):
            weekly=self.k["claude_windows"](raw,now)
            self.assertEqual(weekly,[dict(remaining=84,minutes=10080,
                                          reset=int(datetime.datetime(2027,1,2,20).timestamp()))])
            session=b"Current session 73% used Resets 12:15am "
            both=self.k["claude_windows"](session+raw,now)
            self.assertEqual(both[0]["reset"],int(datetime.datetime(2026,12,29,0,15).timestamp()))
            self.assertEqual(self.k["available"]({"claude":both},"claude"),27)
        parse=self.k["claude_reset"]
        for text,expected in (("Resets 8:15 pm",now.replace(hour=20,minute=15)),
                              ("Resets 12pm",datetime.datetime(2026,12,29,12)),
                              ("Resets Jan 20 at 8pm",None),("Resets Dec 32 at 2am",None),
                              ("Resets later",None),("Session 8pm",None)):
            self.assertEqual(parse(text,now),int(expected.timestamp()) if expected else None,text)

    def test_preview_skips_future_provider_callbacks(self):
        k=self.k
        k["REVIEW_BACKENDS"]["third"]=dict(label="Test",family="other",unmetered=True,
                                              available=lambda:self.fail("preview contacted reviewer"))
        k["DEFAULT_REVIEWERS"]["codex"]="third"
        limits={"codex":[k["window"](10,10080)],"claude":[k["window"](80,10080)]}
        choice=k["choose_route"](limits,"codex",preview=True)
        self.assertEqual(choice["reviewer"],"third")
        self.assertFalse(choice["review_ready"])

    def test_trusted_reviewer_extension(self):
        k=self.k
        good=dict(decision="approve",risk="clear",tests_sufficient=True,summary="Passed",findings=[])
        seen=[]
        adapter=dict(family="third",label="Fixture",available=lambda:70,unmetered=True,
                     review=lambda prompt,timeout:seen.append((prompt,timeout)) or good)
        k["REVIEW_BACKENDS"]["fixture"]=adapter
        k["DEFAULT_REVIEWERS"]["codex"]="fixture"
        self.assertEqual(k["independent_reviewer"]("codex"),"fixture")
        self.assertEqual(k["review_capacity"]({},"fixture"),70)
        self.assertEqual(k["cross_run"]("fixture",None,"sample",4),(good,"fixture",None))
        self.assertEqual(seen,[("sample",4)])
        adapter["family"]="codex"
        with self.assertRaises(k["KbError"]):
            k["independent_reviewer"]("codex")
        adapter["unmetered"]=False
        self.assertIsNone(k["review_capacity"]({},"fixture"))
        with self.assertRaises(k["KbError"]):
            k["cross_run"]("fixture",None,"sample")
        self.assertEqual(len(seen),1)
        adapter.update(unmetered=True,review=lambda *_:{"approve":True})
        with self.assertRaises(k["KbError"]):
            k["cross_run"]("fixture",None,"sample")

    def test_probe_reaps_on_failure(self):
        with self.assertRaises(RuntimeError):
            with self.k["probe"]([sys.executable,"-c","import time;time.sleep(8)"]) as child:
                raise RuntimeError("fixture")
        self.assertIsNotNone(child.poll())


if __name__=="__main__":
    unittest.main()
