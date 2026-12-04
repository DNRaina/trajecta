#!/usr/bin/env python3
"""Download, normalize, and register the initial public benchmark collection.

No dataset content is committed. Every downloaded source and derived dataset is
hashed into a manifest so a run can be reproduced from the saved artefacts.
"""
from __future__ import annotations
import argparse, gzip, hashlib, json, subprocess, sys, tempfile, urllib.request, zipfile
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "benchmarks"
SOURCES = {
    "gsm8k": "https://raw.githubusercontent.com/openai/grade-school-math/master/grade_school_math/data/test.jsonl",
    "humaneval": "https://raw.githubusercontent.com/openai/human-eval/master/data/HumanEval.jsonl.gz",
    "bbh": "https://github.com/suzgunmirac/BIG-Bench-Hard/archive/refs/heads/main.zip",
}
def get(url):
    with urllib.request.urlopen(url, timeout=60) as response: return response.read()
def digest(data): return hashlib.sha256(data).hexdigest()
def write_jsonl(name, rows, source, source_bytes):
    path=DATA / f"{name}.jsonl"; path.parent.mkdir(parents=True,exist_ok=True)
    content="".join(json.dumps(x,ensure_ascii=False,sort_keys=True)+"\n" for x in rows).encode()
    path.write_bytes(content)
    return {"name":name,"path":str(path.relative_to(ROOT)),"instances":len(rows),
            "source_url":source,"source_sha256":digest(source_bytes),"normalized_sha256":digest(content)}
def gsm8k(data):
    result=[]
    for index,row in enumerate(map(json.loads,data.decode().splitlines())[:100]):
        answer=row["answer"].rsplit("####",1)[-1].strip()
        result.append({"task_id":f"gsm8k_{index:04d}","category":"mathematics","input":row["question"],
                       "reference_answer":answer,"metadata":{"source":"GSM8K","split":"test","version":"upstream-master","evaluator":"math_numeric/v1"}})
    return result
def humaneval(data):
    result=[]
    for row in list(map(json.loads,gzip.decompress(data).decode().splitlines()))[:164]:
        result.append({"task_id":row["task_id"],"category":"coding","input":row["prompt"],
                       "reference_answer":"","metadata":{"source":"HumanEval","version":"upstream-master",
                       "evaluator":"humaneval_harness/v1","entry_point":row["entry_point"],
                       "canonical_solution":row["canonical_solution"],"test":row["test"]}})
    return result
def bbh(data):
    result=[]; archive=zipfile.ZipFile(__import__("io").BytesIO(data))
    for name in sorted(x for x in archive.namelist() if "/bbh/" in x and x.endswith(".json")):
        payload=json.loads(archive.read(name)); task=Path(name).stem
        for index,row in enumerate(payload["examples"]):
            if len(result)>=100: return result
            result.append({"task_id":f"bbh_{task}_{index:04d}","category":"reasoning","input":row["input"],
                           "reference_answer":row["target"],"metadata":{"source":"BBH","task":task,
                           "version":"upstream-main","evaluator":"exact_text/v1"}})
    return result
def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--database",default=ROOT/".trajecta"/"evaluations.sqlite3",type=Path)
    parser.add_argument("--skip-register",action="store_true"); args=parser.parse_args()
    DATA.mkdir(exist_ok=True); manifest={"schema_version":1,"sources":{},"datasets":[]}
    raw={key:get(url) for key,url in SOURCES.items()}
    manifest["datasets"]=[write_jsonl("gsm8k_weekend",gsm8k(raw["gsm8k"]),SOURCES["gsm8k"],raw["gsm8k"]),
                          write_jsonl("humaneval",humaneval(raw["humaneval"]),SOURCES["humaneval"],raw["humaneval"]),
                          write_jsonl("bbh_weekend",bbh(raw["bbh"]),SOURCES["bbh"],raw["bbh"])]
    (DATA/"manifest.json").write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    if not args.skip_register:
        for item in manifest["datasets"]:
            suite=item["name"]; file=ROOT/item["path"]
            completed=subprocess.run([sys.executable,str(ROOT/"trajecta_eval.py"),"--database",str(args.database),"import-dataset","--suite",suite,"--file",str(file)],capture_output=True,text=True)
            if completed.returncode: raise SystemExit(completed.stderr or completed.stdout)
            subprocess.run([sys.executable,str(ROOT/"trajecta_eval.py"),"--database",str(args.database),"register-benchmark","--name",suite,"--suite",suite,"--visibility","public","--description",f"Source: {item['source_url']}"],check=True)
    print(json.dumps({"ok":True,"manifest":str((DATA/"manifest.json").resolve()),"datasets":manifest["datasets"]},indent=2))
if __name__=="__main__": main()
