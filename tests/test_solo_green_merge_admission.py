#!/usr/bin/env python3
"""Network-free synthetic regression of exact public solo-merge inline Python."""
import builtins
import contextlib
import io
import json
import pathlib
import sys
import textwrap
import urllib.parse
import types
from copy import deepcopy

PATH = pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/solo-green-merge.yml"
raw = PATH.read_text(encoding="utf-8")
lines=raw.splitlines()
start=next(i for i,s in enumerate(lines) if s.strip()=="python - <<'PY'")
end=next(i for i in range(start+1,len(lines)) if lines[i].strip()=="PY")
code=textwrap.dedent("\n".join(lines[start+1:end]))+"\n"
compile(code, str(PATH), "exec")

def check(name="peer-A", state="success", appid=10, ident=100, status="completed", start="2026-12-13T01:00:00Z"):
    return {"name":name,"app":{"id":appid} if appid is not None else None,"id":ident,
    "status":status,"conclusion":state,"started_at":start,
    "details_url":"https://github.com/szl-holdings/a11oy/actions/runs/"+str(ident)}

def stat(context="sec", state="success", ident=201, created="2026-12-13T02:00:00Z"):
    return {"context":context,"state":state,"id":ident,"created_at":created}

cases=[
("positive", [check()], [], True, None),
("peer-failure", [check(state="failure")], [], False, None),
("skipped-only", [check(state="skipped")], [], False, None),
("neutral-only", [check(state="neutral")], [], False, None),
("same-name-different-app", [check(state="failure",appid=111,ident=4,start="2026-12-13T01:00:00Z"),check(state="success",appid=222,ident=5,start="2026-12-13T02:00:00Z")],[],False,None),
("latest-legacy-failure", [check()], [stat(state="failure",ident=203,created="2026-12-13T03:00:00Z"),stat(state="success",ident=202,created="2026-12-13T01:00:00Z")],False,None),
("latest-legacy-success", [check()], [stat(state="success",ident=203,created="2026-12-13T03:00:00Z"),stat(state="failure",ident=202,created="2026-12-13T01:00:00Z")],True,None),
("legacy-page-two-failure", [check()], [stat(context="s"+str(i)) for i in range(100)]+[stat(context="late",state="failure",ident=999)],False,2),
("legacy-exactly-100", [check()], [stat(context="s"+str(i)) for i in range(100)],True,2),
("legacy-20-pages-incomplete", [check()], [stat(context="s"+str(i)) for i in range(2000)],False,20),
("no-peers", [], [], False,None),
("pending-peer", [check(status="in_progress",state=None)], [], False,None),
("missing-app-id", [check(appid=None)], [], False,None),
("success-plus-skipped", [check(ident=1), check(name="peer-B",state="skipped",ident=2)], [], True, None),
("success-plus-neutral", [check(ident=1), check(name="peer-B",state="neutral",ident=2)], [], True, None),
("success-plus-cancelled", [check(ident=1), check(name="peer-B",state="cancelled",ident=2)], [], False, None),
("success-plus-timed-out", [check(ident=1), check(name="peer-B",state="timed_out",ident=2)], [], False, None),
("success-plus-action-required", [check(ident=1), check(name="peer-B",state="action_required",ident=2)], [], False, None),
("success-plus-startup-failure", [check(ident=1), check(name="peer-B",state="startup_failure",ident=2)], [], False, None),
("success-plus-stale", [check(ident=1), check(name="peer-B",state="stale",ident=2)], [], False, None),
("success-plus-null-conclusion-completed", [check(ident=1), check(name="peer-B",state=None,ident=2)], [], False, None),
("success-plus-skipped-plus-failure", [check(ident=1), check(name="peer-B",state="skipped",ident=2), check(name="peer-C",state="failure",ident=3)], [], False, None),
("success-plus-pending", [check(ident=1), check(name="peer-B",status="queued",state=None,ident=2)], [], False, None),
("foreign-green-merge-check", [check(name="green-merge",state="failure",appid=4242)],[],False,None),
("check-page-two-failure", [check(name="ok"+str(i),ident=i) for i in range(100)]+[check(name="late",ident=501,state="failure")],[],False,None),
]
self_check = check(name="green-merge",state=None,appid=15368,ident=888,status="in_progress")
self_check["app"]["slug"]="github-actions"
self_check["details_url"]="https://github.com/szl-holdings/a11oy/actions/runs/999/job/888"
foreign_check = check(name="green-merge",state="failure",appid=777,ident=777)
foreign_check["app"]["slug"]="foreign-app"
foreign_check["details_url"]="https://github.com/szl-holdings/a11oy/actions/runs/999/job/777"
cases.append(("self-check-exact-exclusion", [check(),self_check], [], True, None))
prior_check = check(name="green-merge",state="failure",appid=15368,ident=555)
prior_check["app"]["slug"]="github-actions"
prior_check["details_url"]="https://github.com/szl-holdings/a11oy/actions/runs/111/job/555"
cases.append(("prior-run-of-own-lane-ignored", [check(),prior_check], [], True, None))
other_repo_check = deepcopy(prior_check)
other_repo_check["details_url"]="https://github.com/evil/other/actions/runs/111/job/556"
cases.append(("green-merge-from-other-repo-not-self", [check(),other_repo_check], [], False, None))
cases.append(("foreign-app-not-self", [check(),foreign_check], [], False, None))
cases.append(("same-app-newer-success", [check(state="failure",ident=201,start="2026-12-13T01:00:00Z"),check(state="success",ident=202,start="2026-12-13T02:00:00Z")], [], True, None))
results=[]
for label,checks,statuses,expect_allow,expected_pages in cases:
    checks=deepcopy(checks);statuses=deepcopy(statuses);calls=[]
    def fake_check_output(cmd,text=True,**kwargs):
        path=cmd[-1]
        decoded=urllib.parse.urlsplit("https://api.github.com/"+path.lstrip("/"))
        params=urllib.parse.parse_qs(decoded.query)
        page=int(params.get("page",["1"])[0])
        startindex=(page-1)*100;endindex=startindex+100
        if decoded.path.endswith("/check-runs"):
            calls.append(("checks",page))
            return json.dumps({"total_count":len(checks),"check_runs":checks[startindex:endindex]})
        if decoded.path.endswith("/statuses"):
            calls.append(("statuses",page))
            return json.dumps(statuses[startindex:endindex])
        raise AssertionError("unexpected API endpoint: "+path)
    mod_sub=types.ModuleType("subprocess")
    mod_sub.check_output=fake_check_output
    mod_sub.PIPE=-1
    mod_sub.CalledProcessError=RuntimeError
    mod_time=types.ModuleType("time")
    mod_time.sleep=lambda _:None
    mod_os=types.ModuleType("os")
    mod_os.environ={"GITHUB_REPOSITORY":"szl-holdings/a11oy","HEAD_SHA":"deadbeef","SELF_RUN_ID":"999"}
    real_import=builtins.__import__
    def limited_import(name,*args,**kwargs):
        if name=="subprocess":return mod_sub
        if name=="time":return mod_time
        if name=="os":return mod_os
        return real_import(name,*args,**kwargs)
    builtins_fake=dict(vars(builtins))
    builtins_fake["__import__"]=limited_import
    try:
        env={"__builtins__":builtins_fake};
        with contextlib.redirect_stdout(io.StringIO()): exec(code,env,env)
        allow=True;diagnostic="success"
    except SystemExit as e:
        allow=False;diagnostic=str(e)[:130]
    except Exception as e:
        allow=False;diagnostic=type(e).__name__+":"+str(e)[:150]
    page_counts={k:max((p for t,p in calls if t==k),default=0) for k in ("checks","statuses")}
    match=allow==expect_allow
    if expected_pages:
        match=match and page_counts["statuses"]>=expected_pages
    results.append({"fixture":label,"expected":"ALLOW" if expect_allow else "DENY","observed":"ALLOW" if allow else "DENY","pass":match,"status_pages":page_counts["statuses"],"check_pages":page_counts["checks"],"diagnostic":diagnostic})

# A peer that registers between two pages of one read moves total_count. That
# read proves nothing either way: the lane has to discard it and read again,
# still deny on a real failure, and still time out if the inventory never settles.
def moving_inventory(label, late_state, settles, expect_allow, expect_text):
    peers=[check(name="peer"+str(i),ident=i+1) for i in range(150)]
    full=peers+[check(name="late",ident=999,state=late_state)]
    seen={"checks":0,"sleeps":0}
    def fake_check_output(cmd,text=True,**kwargs):
        decoded=urllib.parse.urlsplit("https://api.github.com/"+cmd[-1].lstrip("/"))
        page=int(urllib.parse.parse_qs(decoded.query).get("page",["1"])[0])
        if decoded.path.endswith("/statuses"):
            return json.dumps([])
        if not decoded.path.endswith("/check-runs"):
            raise AssertionError("unexpected API endpoint: "+cmd[-1])
        seen["checks"]+=1
        if page==1 and (not settles or seen["checks"]==1):
            return json.dumps({"total_count":150,"check_runs":peers[:100]})
        return json.dumps({"total_count":151,"check_runs":full[(page-1)*100:page*100]})
    mod_sub=types.ModuleType("subprocess")
    mod_sub.check_output=fake_check_output
    mod_sub.PIPE=-1
    mod_sub.CalledProcessError=RuntimeError
    mod_time=types.ModuleType("time")
    mod_time.sleep=lambda _:seen.__setitem__("sleeps",seen["sleeps"]+1)
    mod_os=types.ModuleType("os")
    mod_os.environ={"GITHUB_REPOSITORY":"szl-holdings/a11oy","HEAD_SHA":"deadbeef","SELF_RUN_ID":"999"}
    real_import=builtins.__import__
    def limited_import(name,*args,**kwargs):
        return {"subprocess":mod_sub,"time":mod_time,"os":mod_os}.get(name) or real_import(name,*args,**kwargs)
    builtins_fake=dict(vars(builtins))
    builtins_fake["__import__"]=limited_import
    out=io.StringIO()
    try:
        env={"__builtins__":builtins_fake}
        with contextlib.redirect_stdout(out): exec(code,env,env)
        allow=True;diagnostic=out.getvalue().strip()[-130:]
    except SystemExit as e:
        allow=False;diagnostic=str(e)[:130]
    except Exception as e:
        allow=False;diagnostic=type(e).__name__+":"+str(e)[:150]
    results.append({"fixture":label,"expected":"ALLOW" if expect_allow else "DENY","observed":"ALLOW" if allow else "DENY",
        "pass":allow==expect_allow and expect_text in diagnostic,"check_reads":seen["checks"],"sleeps":seen["sleeps"],"diagnostic":diagnostic})

moving_inventory("inventory-moves-then-green","success",True,True,"peer check-runs and latest legacy statuses are green")
moving_inventory("inventory-moves-then-failure","failure",True,False,"peer check failure")
moving_inventory("inventory-never-settles","success",False,False,"timed out waiting for a stable green check set")
import pytest

@pytest.mark.parametrize("result", results, ids=[x["fixture"] for x in results])
def test_fail_closed_admission_fixture(result):
    assert result["pass"], json.dumps(result, sort_keys=True)

def test_inline_python_compiles():
    compile(code, str(PATH), "exec")

@pytest.mark.parametrize("scenario, expected_pages, hold_reason", [
    ("stabilizes", [1, 2, 1, 2], None),
    ("new-failure", [1, 2, 1, 2], "peer check failure"),
    ("always-moving", [1, 2] * 3, "total_count changed"),
    ("cap-on-second", [1, 2], "suite cap"),
    ("bad-shape", [1, 2], "invalid page shape"),
    ("invalid-total", [1, 2], "missing/invalid total_count"),
    ("short-read", [1, 2], "inventory inconsistent"),
    ("duplicate-id", [1, 2], "duplicate"),
])
def test_live_check_inventory(monkeypatch, scenario, expected_pages, hold_reason):
    """Run the workflow's inline gate with a check arriving between pages."""
    import subprocess
    import time

    pages, status_reads, waits = [], [], []
    rows = [check(name=f"test-{i}", ident=i + 1) for i in range(102)]
    if scenario == "new-failure":
        rows[-1]["conclusion"] = "failure"
    if scenario == "duplicate-id":
        rows[100]["id"] = rows[0]["id"]

    def respond(cmd, **kwargs):
        url = urllib.parse.urlsplit(cmd[-1])
        page = int(urllib.parse.parse_qs(url.query)["page"][0])
        if url.path.endswith("/statuses"):
            status_reads.append(page)
            return "[]"
        assert url.path.endswith("/check-runs")
        pages.append(page)
        total = 101
        if scenario in ("stabilizes", "new-failure") and len(pages) > 1:
            total = 102
        if page == 2:
            total = {"always-moving": 102, "cap-on-second": 1000,
                     "invalid-total": True}.get(scenario, total)
        batch = rows[(page - 1) * 100:min(page * 100, int(total))]
        if scenario == "stabilizes" and len(pages) == 2:
            batch = [rows[99], rows[100]]  # a new first row shifted the page boundary
        if scenario == "bad-shape" and page == 2:
            total, batch = 102, {}
        if scenario == "short-read" and page == 2:
            batch = []
        return json.dumps({"total_count": total, "check_runs": batch})

    monkeypatch.setenv("GITHUB_REPOSITORY", "szl-holdings/a11oy")
    monkeypatch.setenv("HEAD_SHA", "deadbeef")
    monkeypatch.setenv("SELF_RUN_ID", "999")
    monkeypatch.setattr(subprocess, "check_output", respond)
    monkeypatch.setattr(time, "sleep", waits.append)
    if hold_reason:
        with pytest.raises(SystemExit, match=hold_reason):
            exec(code, {})
    else:
        exec(code, {})
    assert pages == expected_pages
    assert len(waits) == pages.count(1) - 1
    assert status_reads == ([] if hold_reason else [1])


def test_push_and_pull_request_share_one_queue_per_source_commit():
    group = next(line.strip() for line in lines if line.strip().startswith("group:"))
    assert group == (
        "group: solo-green-merge-${{ github.event.pull_request.head.repo.full_name || github.repository }}"
        "-${{ github.head_ref || github.ref_name }}"
        "-${{ github.event.pull_request.head.sha || github.sha }}"
    )
    assert "  cancel-in-progress: false" in lines
    assert '      HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}' in lines
    assert 'echo "HEAD_SHA=' not in raw
    assert '--squash --match-head-commit "$HEAD_SHA"' in raw


@pytest.mark.parametrize("issue", ["current", "moved", "missing", "merged", "other-owner", "fork", "draft"])
def test_solo_event_head_is_immutable(tmp_path, issue):
    """Run the real resolver with a local GitHub response and no network."""
    import shutil
    import subprocess

    if not shutil.which("bash") or not shutil.which("jq"):
        pytest.skip("resolver uses the Ubuntu runner's Bash and jq")
    repo = "szl-holdings/a11oy"
    event_sha = "1" * 40
    payload = {"state": "closed" if issue == "merged" else "open",
               "draft": issue == "draft",
               "user": {"login": "other" if issue == "other-owner" else "stephenlutar2-hash"},
               "head": {"ref": "solo/example", "sha": "2" * 40 if issue == "moved" else event_sha,
                        "repo": {"full_name": "other/example" if issue == "fork" else repo}}}
    if issue == "missing":
        del payload["head"]["sha"]
    command = raw.split("Resolve owner-authored solo pull request", 1)[1]
    script = textwrap.dedent(command.split("run: |", 1)[1].split("\n      - name:", 1)[0])
    output = tmp_path / "job.env"
    stub = 'gh() { [[ "$1" == api ]] || return 1; printf "%s" "$RESPONSE"; }\n'
    subprocess.run(["bash", "-c", stub + script], check=True, timeout=5,
                   env={"PATH": str(pathlib.Path(shutil.which("jq")).parent) + ":/usr/bin:/bin",
                        "PR_NUMBER": "11", "GITHUB_REPOSITORY": repo, "HEAD_SHA": event_sha,
                        "GITHUB_ENV": str(output), "RESPONSE": json.dumps(payload)})
    env = output.read_text(encoding="utf-8").splitlines()
    assert env == (["ELIGIBLE=true", "PR_NUMBER=11"] if issue == "current" else ["ELIGIBLE=false"])
