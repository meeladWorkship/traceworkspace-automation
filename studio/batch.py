"""Regression and stress runner. Measures test executions in one pass."""
import json
import os
import subprocess
import sys
import time
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent.parent


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows=[]
        self.jobs=[]
        self.started=time.perf_counter()

    def startTest(self,test):
        super().startTest(test)
        self.jobs=[]
        self.start=time.perf_counter()
        self.errors_before=len(self.errors)+len(self.failures)
        self.skipped_before=len(self.skipped)

    def stopTest(self,test):
        errors=len(self.errors)+len(self.failures)
        state="failed" if errors>self.errors_before else "skipped" if len(self.skipped)>self.skipped_before else "passed"
        counts=Counter()
        retries=0
        outstanding=[]
        for i,job in enumerate(self.jobs,1):
            data=job.data
            counts.update(a["action"] for a in data.get("actions",[]))
            retries+=sum(m.startswith(("Retry ·","Replan ·")) for _,m in data.get("logs",[]))
            if data.get("pending"):
                outstanding.append({"case":i,"objectives":data["pending"]})
        self.rows.append(dict(test=test.id(),status=state,seconds=round(time.perf_counter()-self.start,5),
                              workflows=len(self.jobs),actions=dict(counts),action_count=sum(counts.values()),
                              retries=retries,unresolved=outstanding))
        super().stopTest(test)

    def summary(self):
        totals=Counter()
        for row in self.rows:
            totals.update(row["actions"])
        counts=Counter(row["status"] for row in self.rows)
        return dict(mode="offline regressions and controlled loopback browser integration",seconds=round(time.perf_counter()-self.started,4),
                    passed=counts["passed"],failed=counts["failed"],skipped=counts["skipped"],
                    actions=dict(totals),action_count=sum(totals.values()),retries=sum(r["retries"] for r in self.rows),
                    unresolved_objectives=sum(len(x["objectives"]) for r in self.rows for x in r["unresolved"]),
                    notes="Action counts cover recorded browser ledger entries. Retries include rejected plans. Passing negative tests can have outstanding objectives.",
                    failures=[dict(test=t.id(),detail=reason) for t,reason in self.errors+self.failures],
                    tests=self.rows)


def main():
    os.chdir(ROOT)
    results=Results()
    with TemporaryDirectory() as tmp,patch.dict(os.environ,{"STUDIO_DATA":tmp}):
        suite=unittest.defaultTestLoader.discover("studio",top_level_dir=".")
        from .server import Job
        original=Job.__init__
        def collect(job,*args,**kwargs):
            original(job,*args,**kwargs)
            results.jobs.append(job)
        with patch.object(Job,"__init__",collect):
            suite.run(results)
    report=results.summary()
    start=time.perf_counter()
    try:
        proc=subprocess.run(["node","studio/test_ui.js"],capture_output=True,text=True,timeout=30)
        ok=proc.returncode==0
        message=(proc.stdout+proc.stderr)[-1500:]
    except (OSError,subprocess.TimeoutExpired) as exc:
        ok=False
        message=str(exc)
    report["dashboard"]=dict(passed=ok,seconds=round(time.perf_counter()-start,5),detail=message)
    report["seconds"]=round(time.perf_counter()-results.started,4)
    report["success"]=results.wasSuccessful() and ok and results.testsRun>0
    output=ROOT/".studio"/"stress-report.json"
    output.parent.mkdir(exist_ok=True,mode=0o700)
    with output.open("w",encoding="utf-8") as f:
        output.chmod(0o600)
        json.dump(report,f,indent=2,ensure_ascii=False)
    print(f'Python: {report["passed"]} passed, {report["failed"]} failed, {report["skipped"]} skipped. Dashboard: {"passed" if ok else "failed"}.')
    print(f'Total: {report["seconds"]}s, {report["action_count"]} actions, {report["retries"]} retries. Report: {output}')
    for failure in report["failures"]:
        print(failure["test"],failure["detail"][-400:])
    return 0 if report["success"] else 1

if __name__=="__main__":
    sys.exit(main())
