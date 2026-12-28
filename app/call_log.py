"""Persistent text-only call archive."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

ROOT = Path("/app/var/call-logs")

def store(session):
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    ident=hashlib.sha256(session.call_id.encode()).hexdigest()
    data={**session.public(),"id":ident,"usage":getattr(session,"usage",{}),"messages":[vars(m) for m in session.transcript]}
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=ROOT,delete=False) as f:
        os.fchmod(f.fileno(),0o600)
        json.dump(data,f,ensure_ascii=False)
        tmp=Path(f.name)
    tmp.replace(ROOT/(ident+".json"))

def entries():
    result=[]
    for path in ROOT.glob("*.json"):
        try:
            data=json.loads(path.read_text(encoding="utf-8"))
            result.append({k:v for k,v in data.items() if k!="messages"})
        except (OSError,ValueError):
            continue
    return sorted(result,key=lambda x:x.get("started_at",""),reverse=True)

def read(ident):
    if len(ident)!=64 or any(c not in "0123456789abcdef" for c in ident):
        return None
    path=ROOT/(ident+".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def store_rejected(call_id, number):
    from .calls import CallSession, now
    session = CallSession(call_id, "inbound", number, state="ended", outcome="rejected", ended_at=now())
    store(session)
