"""Queue an owner control on the private drive. The worker consumes it before paper execution."""
import json
import os
from pathlib import Path
import sys
import time
from ethlab.config import Rules

def main():
    state=Path("/ledger/state")
    command=json.loads(sys.argv[1])
    file=state/"control.json"
    previous=json.loads(file.read_text()) if file.exists() else {}
    controls={k:v for k,v in previous.items() if k in ("kill","rules")}
    if isinstance(command,dict) and set(command)=={"kill"} and type(command["kill"])==bool:
        controls["kill"]=command["kill"]
    elif isinstance(command,dict) and set(command)=={"rules"} and isinstance(command["rules"],dict):
        rules={**controls.get("rules",{}),**command["rules"]}
        Rules.load(rules)
        controls["rules"]=rules
    else:
        raise ValueError("Unknown control")
    controls["revision"]=time.time_ns()//1_000_000
    def atomic(path,data):
        tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps(data,separators=(",",":")));os.replace(tmp,path)
    atomic(file,controls)
    view=state/"dashboard.json"
    if view.exists():
        data=json.loads(view.read_text());data["pending_control"]=controls
        atomic(view,data)

if __name__=="__main__":
    try:main()
    except (ValueError,TypeError):sys.exit(2)
