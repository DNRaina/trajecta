#!/usr/bin/env python3
"""Reproducible local dataset evaluation for command-line agents."""
from __future__ import annotations
import argparse, hashlib, json, math, os, sqlite3, subprocess, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB = Path(".trajecta") / "evaluations.sqlite3"
EVALUATOR = "exact_text/v1"

def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def emit(x): print(json.dumps(x, ensure_ascii=False, sort_keys=True))
def fail(s, code=2): emit({"ok": False, "error": s}); raise SystemExit(code)
def canon(x): return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def sha(x): return hashlib.sha256(canon(x).encode()).hexdigest()
def obj(s, name):
    try: x = json.loads(s)
    except json.JSONDecodeError as e: fail(f"{name} must be valid JSON: {e.msg}")
    if not isinstance(x, dict): fail(f"{name} must be a JSON object")
    return x
def db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path); c.row_factory = sqlite3.Row; c.execute("PRAGMA foreign_keys = ON"); return c
def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS suites(name TEXT PRIMARY KEY, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS cases(suite TEXT NOT NULL REFERENCES suites(name) ON DELETE CASCADE,case_id TEXT NOT NULL,input_text TEXT NOT NULL,expected_text TEXT NOT NULL,metadata_json TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(suite,case_id));
    CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY,suite TEXT NOT NULL REFERENCES suites(name),adapter_json TEXT NOT NULL,adapter_sha256 TEXT NOT NULL,dataset_sha256 TEXT NOT NULL,evaluator TEXT NOT NULL,repetitions INTEGER NOT NULL,seed INTEGER NOT NULL,started_at TEXT NOT NULL,completed_at TEXT,status TEXT NOT NULL CHECK(status IN ('running','completed','failed')),error TEXT);
    CREATE TABLE IF NOT EXISTS attempts(run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,repetition INTEGER NOT NULL,case_id TEXT NOT NULL,output_text TEXT,passed INTEGER,score REAL,duration_ms REAL NOT NULL,error TEXT,response_metadata_json TEXT NOT NULL,PRIMARY KEY(run_id,repetition,case_id));
    CREATE TABLE IF NOT EXISTS dataset_snapshots(dataset_sha256 TEXT PRIMARY KEY,cases_json TEXT NOT NULL,created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS benchmarks(name TEXT PRIMARY KEY,suite TEXT NOT NULL REFERENCES suites(name),visibility TEXT NOT NULL CHECK(visibility IN ('private','shared','public')),description TEXT NOT NULL,registered_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS judgements(run_id TEXT NOT NULL,repetition INTEGER NOT NULL,case_id TEXT NOT NULL,judge_sha256 TEXT NOT NULL,score REAL,error TEXT,details_json TEXT NOT NULL,judged_at TEXT NOT NULL,PRIMARY KEY(run_id,repetition,case_id,judge_sha256));
    CREATE INDEX IF NOT EXISTS attempts_by_run ON attempts(run_id);
    """)
    c.commit()
def cases(c, suite):
    return [{"case_id": r["case_id"],"input": r["input_text"],"expected": r["expected_text"],"metadata": json.loads(r["metadata_json"])}
      for r in c.execute("SELECT * FROM cases WHERE suite=? ORDER BY case_id",(suite,))]
def stats(xs):
    if not xs: return {"count":0,"mean":None,"min":None,"max":None,"stddev":None}
    mean=sum(xs)/len(xs)
    return {"count":len(xs),"mean":mean,"min":min(xs),"max":max(xs),"stddev":math.sqrt(sum((x-mean)**2 for x in xs)/len(xs))}
def load_adapter(file):
    try: a=obj(file.read_text(encoding="utf-8"),str(file))
    except OSError as e: fail(f"cannot read adapter: {e}")
    if not isinstance(a.get("command"),list) or not a["command"] or not all(isinstance(x,str) and x for x in a["command"]): fail("adapter.command must be a non-empty string array")
    a.setdefault("timeout_seconds",60); a.setdefault("environment",{})
    if not isinstance(a["timeout_seconds"],(int,float)) or isinstance(a["timeout_seconds"],bool) or a["timeout_seconds"]<=0: fail("adapter.timeout_seconds must be positive")
    if not isinstance(a["environment"],dict) or not all(isinstance(k,str) and isinstance(v,str) for k,v in a["environment"].items()): fail("adapter.environment must map strings to strings")
    return {"command":a["command"],"timeout_seconds":a["timeout_seconds"],"environment":a["environment"]}
def invoke(adapter, request):
    started=time.perf_counter(); env=os.environ.copy(); env.update(adapter["environment"])
    try: p=subprocess.run(adapter["command"],input=canon(request)+"\n",capture_output=True,text=True,timeout=adapter["timeout_seconds"],env=env)
    except FileNotFoundError: return None,{},f"adapter executable not found: {adapter['command'][0]}",(time.perf_counter()-started)*1000
    except subprocess.TimeoutExpired: return None,{},f"adapter timed out after {adapter['timeout_seconds']} seconds",(time.perf_counter()-started)*1000
    ms=(time.perf_counter()-started)*1000
    if p.returncode: return None,{},f"adapter exited {p.returncode}: {p.stderr.strip() or 'no stderr'}",ms
    try: response=json.loads(p.stdout)
    except json.JSONDecodeError: return None,{},"adapter returned invalid JSON",ms
    if not isinstance(response,dict) or not isinstance(response.get("output"),str): return None,{},"adapter response must be an object with an output string",ms
    output=response.pop("output"); return output,response,None,ms

def command_init(a):
    with db(a.database) as c: init(c)
    emit({"ok":True,"database":str(a.database.resolve())})
def command_import(a):
    try: lines=[x for x in a.file.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError as e: fail(f"cannot read dataset: {e}")
    if not lines: fail("dataset contains no JSONL records")
    data=[]; ids=set()
    for n,line in enumerate(lines,1):
        r=obj(line,f"dataset line {n}"); cid=r.get("task_id",r.get("case_id")); meta=r.get("metadata",{})
        expected=r.get("reference_answer",r.get("expected")); category=r.get("category","unspecified")
        if not all(isinstance(value,str) and value for value in (cid,r.get("input"),category)) or not isinstance(expected,str): fail(f"dataset line {n} requires task_id, category, input, and reference_answer strings")
        if cid in ids: fail(f"duplicate case_id: {cid}")
        if not isinstance(meta,dict): fail(f"dataset line {n} metadata must be an object")
        meta={"category":category,**meta}; ids.add(cid); data.append({"case_id":cid,"input":r["input"],"expected":expected,"metadata":meta})
    with db(a.database) as c:
        init(c); exists=c.execute("SELECT 1 FROM suites WHERE name=?",(a.suite,)).fetchone()
        if exists and not a.replace: fail(f"suite already exists: {a.suite}; use --replace")
        c.execute("INSERT OR IGNORE INTO suites VALUES(?,?)",(a.suite,now()))
        if a.replace: c.execute("DELETE FROM cases WHERE suite=?",(a.suite,))
        c.executemany("INSERT INTO cases VALUES(?,?,?,?,?,?)",[(a.suite,x["case_id"],x["input"],x["expected"],canon(x["metadata"]),now()) for x in data]); c.commit()
    emit({"ok":True,"suite":a.suite,"cases":len(data),"dataset_sha256":sha(data)})
def command_run(a):
    if not 10<=a.repetitions<=50: fail("--repetitions must be between 10 and 50")
    adapter=load_adapter(a.adapter)
    with db(a.database) as c:
        init(c); data=cases(c,a.suite)
        if not data: fail(f"suite has no cases: {a.suite}")
        run_id=a.run_id or str(uuid.uuid4())
        dataset_hash=sha(data); c.execute("INSERT OR IGNORE INTO dataset_snapshots VALUES(?,?,?)",(dataset_hash,canon(data),now()))
        try: c.execute("INSERT INTO runs(run_id,suite,adapter_json,adapter_sha256,dataset_sha256,evaluator,repetitions,seed,started_at,status) VALUES(?,?,?,?,?,?,?,?,?,'running')",(run_id,a.suite,canon(adapter),sha(adapter),dataset_hash,EVALUATOR,a.repetitions,a.seed,now()))
        except sqlite3.IntegrityError: fail(f"run id already exists: {run_id}")
        c.commit(); stopped=False
        for rep in range(a.repetitions):
            for case in data:
                output,meta,error,ms=invoke(adapter,{"case_id":case["case_id"],"input":case["input"],"metadata":case["metadata"],"run_id":run_id,"repetition":rep,"seed":a.seed})
                passed=None if error else output==case["expected"]
                c.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?)",(run_id,rep,case["case_id"],output,None if passed is None else int(passed),None if passed is None else float(passed),ms,error,canon(meta))); c.commit()
                if error and a.fail_fast: stopped=True; break
            if stopped: break
        c.execute("UPDATE runs SET status=?,completed_at=?,error=? WHERE run_id=?",("failed" if stopped else "completed",now(),"stopped after adapter failure" if stopped else None,run_id)); c.commit()
    report=build_report(a.database,run_id); emit({"ok":not stopped,"run_id":run_id,"report":report["summary"]})
def build_report(database,run_id):
    with db(database) as c:
        init(c); r=c.execute("SELECT * FROM runs WHERE run_id=?",(run_id,)).fetchone()
        if r is None: fail(f"unknown run: {run_id}")
        attempts=[dict(x) for x in c.execute("SELECT * FROM attempts WHERE run_id=? ORDER BY repetition,case_id",(run_id,))]
        count=c.execute("SELECT COUNT(*) FROM cases WHERE suite=?",(r["suite"],)).fetchone()[0]
    scores=[float(x["score"]) for x in attempts if x["score"] is not None]
    per=[]
    for rep in range(r["repetitions"]):
        group=[x for x in attempts if x["repetition"]==rep]
        per.append({"repetition":rep,"attempts":len(group),"failures":sum(x["error"] is not None for x in group),"score":stats([float(x["score"]) for x in group if x["score"] is not None]),"duration_ms":stats([float(x["duration_ms"]) for x in group])})
    return {"schema_version":1,"run":{k:r[k] for k in r.keys() if k!="adapter_json"},"adapter":json.loads(r["adapter_json"]),"summary":{"expected_attempts":r["repetitions"]*count,"attempts":len(attempts),"adapter_failures":sum(x["error"] is not None for x in attempts),"score":stats(scores),"duration_ms":stats([float(x["duration_ms"]) for x in attempts])},"per_repetition":per,"attempts":attempts}
def command_report(a):
    report=build_report(a.database,a.run_id); text=json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+"\n"
    if a.output:
        a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(text,encoding="utf-8"); emit({"ok":True,"run_id":a.run_id,"report_file":str(a.output.resolve())})
    else: print(text,end="")
def category(attempt):
    if attempt["passed"] == 1: return "passed"
    error=attempt["error"] or ""
    if "timed out" in error: return "timeout"
    if "executable not found" in error: return "adapter_not_found"
    if "invalid JSON" in error or "output string" in error: return "invalid_adapter_response"
    if "adapter exited" in error: return "adapter_crash"
    if error: return "adapter_error"
    return "incorrect_answer"
def command_compare(a):
    with db(a.database) as c:
        init(c)
        left=c.execute("SELECT * FROM runs WHERE run_id=?",(a.baseline,)).fetchone()
        right=c.execute("SELECT * FROM runs WHERE run_id=?",(a.candidate,)).fetchone()
        if left is None or right is None: fail("both --baseline and --candidate must be existing run IDs")
        if left["suite"] != right["suite"]: fail("runs use different suites and cannot be paired")
        if left["dataset_sha256"] != right["dataset_sha256"]: fail("runs use different dataset versions and cannot be paired")
        def fetch(run_id):
            return {(r["repetition"],r["case_id"]):dict(r) for r in c.execute("SELECT * FROM attempts WHERE run_id=?",(run_id,))}
        base, cand=fetch(a.baseline),fetch(a.candidate)
    keys=sorted(set(base)|set(cand)); changes=[]; transition={}
    for key in keys:
        before,after=base.get(key),cand.get(key)
        bcat=category(before) if before else "missing"
        acat=category(after) if after else "missing"
        bscore=None if not before else before["score"]; ascore=None if not after else after["score"]
        if bscore is None or ascore is None: direction="inconclusive"
        elif ascore>bscore: direction="improved"
        elif ascore<bscore: direction="regressed"
        else: direction="unchanged"
        transition[f"{bcat} -> {acat}"]=transition.get(f"{bcat} -> {acat}",0)+1
        if direction!="unchanged" or bcat!=acat:
            changes.append({"repetition":key[0],"case_id":key[1],"direction":direction,
                            "baseline":{"score":bscore,"category":bcat},"candidate":{"score":ascore,"category":acat}})
    def mean(run): return stats([float(x["score"]) for x in run.values() if x["score"] is not None])["mean"]
    result={"ok":True,"baseline":a.baseline,"candidate":a.candidate,"suite":left["suite"],
            "dataset_sha256":left["dataset_sha256"],"baseline_score":mean(base),"candidate_score":mean(cand),
            "score_delta":None if mean(base) is None or mean(cand) is None else mean(cand)-mean(base),
            "paired_attempts":len(keys),"failure_transitions":transition,"changes":changes}
    if a.output:
        a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        emit({"ok":True,"comparison_file":str(a.output.resolve()),"score_delta":result["score_delta"],"changed_attempts":len(changes)})
    else: print(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True))
def command_dashboard(a):
    with db(a.database) as c:
        init(c)
        runs=[dict(x) for x in c.execute("SELECT run_id,suite,status,started_at,completed_at,repetitions,dataset_sha256 FROM runs ORDER BY started_at DESC")]
    rows="".join("<tr>"+ "".join(f"<td>{str(r[k])}</td>" for k in ("run_id","suite","status","repetitions","started_at","completed_at","dataset_sha256"))+"</tr>" for r in runs)
    html="<!doctype html><meta charset=utf-8><title>Trajecta experiments</title><style>body{font-family:system-ui;margin:2rem}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:.5rem;text-align:left}th{background:#eee}</style><h1>Trajecta experiment dashboard</h1><p>Generated "+now()+"</p><table><thead><tr><th>Run</th><th>Suite</th><th>Status</th><th>Repetitions</th><th>Started</th><th>Completed</th><th>Dataset hash</th></tr></thead><tbody>"+rows+"</tbody></table>"
    a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(html,encoding="utf-8")
    emit({"ok":True,"dashboard_file":str(a.output.resolve()),"runs":len(runs)})
def command_register_benchmark(a):
    with db(a.database) as c:
        init(c)
        if not c.execute("SELECT 1 FROM suites WHERE name=?",(a.suite,)).fetchone(): fail(f"unknown suite: {a.suite}")
        try: c.execute("INSERT INTO benchmarks VALUES(?,?,?,?,?)",(a.name,a.suite,a.visibility,a.description,now()))
        except sqlite3.IntegrityError: fail(f"benchmark already exists: {a.name}")
        c.commit()
    emit({"ok":True,"name":a.name,"suite":a.suite,"visibility":a.visibility})
def command_benchmarks(a):
    with db(a.database) as c:
        init(c); rows=[dict(x) for x in c.execute("SELECT * FROM benchmarks ORDER BY name")]
    emit({"ok":True,"benchmarks":rows})
def command_trajectory(a):
    with db(a.database) as c:
        init(c); rows=[dict(x) for x in c.execute("SELECT repetition,case_id,output_text,error,response_metadata_json FROM attempts WHERE run_id=? ORDER BY repetition,case_id",(a.run_id,))]
    for row in rows: row["response_metadata"]=json.loads(row.pop("response_metadata_json"))
    emit({"ok":True,"run_id":a.run_id,"trajectory":rows})
def command_judge(a):
    judge=load_adapter(a.judge)
    with db(a.database) as c:
        init(c); run=c.execute("SELECT suite FROM runs WHERE run_id=?",(a.run_id,)).fetchone()
        if run is None: fail(f"unknown run: {a.run_id}")
        expected={x["case_id"]:x["expected"] for x in cases(c,run["suite"])}
        attempts=[dict(x) for x in c.execute("SELECT * FROM attempts WHERE run_id=? AND output_text IS NOT NULL",(a.run_id,))]
        judged=0; failures=0
        for item in attempts:
            output,details,error,_=invoke(judge,{"run_id":a.run_id,"case_id":item["case_id"],"output":item["output_text"],"expected":expected[item["case_id"]]})
            score=None
            if not error:
                try: score=float(details.get("score"))
                except (TypeError,ValueError): error="judge response metadata must contain numeric score"
                if score is not None and not 0<=score<=1: error="judge score must be between 0 and 1"; score=None
            c.execute("INSERT OR REPLACE INTO judgements VALUES(?,?,?,?,?,?,?,?)",(a.run_id,item["repetition"],item["case_id"],sha(judge),score,error,canon(details),now()))
            judged+=1; failures+=error is not None
        c.commit()
    emit({"ok":failures==0,"run_id":a.run_id,"judge_sha256":sha(judge),"judged":judged,"failures":failures})
def parser():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument("--database",type=Path,default=DEFAULT_DB); sub=p.add_subparsers(dest="command",required=True)
    x=sub.add_parser("init"); x.set_defaults(handler=command_init)
    x=sub.add_parser("import-dataset",help="import JSONL rows: case_id, input, expected, optional metadata"); x.add_argument("--suite",required=True); x.add_argument("--file",type=Path,required=True); x.add_argument("--replace",action="store_true"); x.set_defaults(handler=command_import)
    x=sub.add_parser("run",help="run each dataset case 10-50 times"); x.add_argument("--suite",required=True); x.add_argument("--adapter",type=Path,required=True); x.add_argument("--repetitions",type=int,required=True); x.add_argument("--seed",type=int,default=0); x.add_argument("--run-id"); x.add_argument("--fail-fast",action="store_true"); x.set_defaults(handler=command_run)
    x=sub.add_parser("report",help="print or write a reproducible JSON report"); x.add_argument("--run-id",required=True); x.add_argument("--output",type=Path); x.set_defaults(handler=command_report)
    x=sub.add_parser("compare",help="pairwise compare two runs and categorize performance changes"); x.add_argument("--baseline",required=True); x.add_argument("--candidate",required=True); x.add_argument("--output",type=Path); x.set_defaults(handler=command_compare)
    x=sub.add_parser("dashboard",help="generate a local HTML experiment dashboard"); x.add_argument("--output",type=Path,required=True); x.set_defaults(handler=command_dashboard)
    x=sub.add_parser("judge",help="score existing run outputs with a command-based LLM judge"); x.add_argument("--run-id",required=True); x.add_argument("--judge",type=Path,required=True); x.set_defaults(handler=command_judge)
    x=sub.add_parser("register-benchmark",help="register a suite with explicit access visibility"); x.add_argument("--name",required=True); x.add_argument("--suite",required=True); x.add_argument("--visibility",choices=("private","shared","public"),default="private"); x.add_argument("--description",default=""); x.set_defaults(handler=command_register_benchmark)
    x=sub.add_parser("benchmarks",help="list registered benchmarks"); x.set_defaults(handler=command_benchmarks)
    x=sub.add_parser("trajectory",help="export raw agent outputs and recorded response metadata"); x.add_argument("--run-id",required=True); x.set_defaults(handler=command_trajectory)
    return p
if __name__=="__main__": 
    args=parser().parse_args(); args.handler(args)
