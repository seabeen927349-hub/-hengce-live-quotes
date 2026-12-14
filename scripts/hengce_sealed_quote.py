"""One owner-requested five-name display from the existing in-memory FinMind snapshot.

No extra provider call. No plaintext on the relay, in a workflow log or in git.
The separate data ref only carries public handshake material and padded AEAD
messages. Ephemeral private keys never leave the two processes' environments.
"""
import base64
import json
import math
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TW = ZoneInfo("Asia/Taipei")
REF = "refs/heads/hengce-finmind-sealed-v1"
PACKET = "packet.json"
REQUEST = "hengce/finmind_scan_request.json"
SCHEMA = "HENGCE_SEALED_DISPLAY_V1"


def dump(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def b64(blob):
    return base64.b64encode(blob).decode("ascii")


def raw(txt):
    return base64.b64decode(txt, validate=True)


def new_key():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    return X25519PrivateKey.generate()


def public(key):
    return b64(key.public_key().public_bytes_raw())


def shared(key, peer, hello):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes
    secret = key.exchange(X25519PublicKey.from_public_bytes(raw(peer)))
    return HKDF(algorithm=hashes.SHA256(), length=64, salt=raw(hello["salt"]),
                info=dump(hello)).derive(secret)


def seal(keys, hello, stage, payload):
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    if stage not in ("ask", "answer"):
        raise ValueError("stage")
    msg = dump(payload)
    n = 128 if stage == "ask" else 4096
    if len(msg) > n:
        raise ValueError("size")
    nonce = os.urandom(12)
    hdr = {"hello": hello, "stage": stage}
    aead = ChaCha20Poly1305(keys[:32] if stage == "ask" else keys[32:])
    return {**hdr, "box": b64(nonce + aead.encrypt(nonce, msg.ljust(n), dump(hdr)))}


def unseal(keys, hello, stage, packet):
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    if stage not in ("ask", "answer") or packet.get("stage") != stage or packet.get("hello") != hello:
        raise ValueError("wrong exchange")
    body = raw(packet["box"])
    if len(body) != (128 if stage == "ask" else 4096) + 28:
        raise ValueError("size")
    aead = ChaCha20Poly1305(keys[:32] if stage == "ask" else keys[32:])
    return json.loads(aead.decrypt(body[:12], body[12:], dump({"hello":hello, "stage":stage})))


def validate_codes(codes):
    if (not isinstance(codes, list) or len(codes) != 5
            or not all(isinstance(c, str) and re.fullmatch("[1-9][0-9]{3}", c) for c in codes)
            or len(set(codes)) != 5):
        raise ValueError("five distinct codes required")
    return codes


def git(*args, data=None):
    # No provider credentials passed to subprocesses. Use checkout's existing Git authentication.
    env = {k:v for k,v in os.environ.items() if k not in ("FINMIND_TOKEN","FUGLE_API_KEY")}
    return subprocess.run(["git", *args], check=True, input=data, timeout=12,
                          capture_output=True, env=env).stdout.decode().strip()


def send(packet, parent):
    # The isolated branch has a single file. Push fast-forward only and never
    # switch branches, write to the runner worktree, or change the Git index.
    blob = git("hash-object", "-w", "--stdin", data=dump(packet)+b"\n")
    tree = git("mktree", data=f"100644 blob {blob}\t{PACKET}\n".encode())
    args = ["-p", parent] if parent else []
    commit = git("-c","user.name=HENGCE", "-c","user.email=hengce@users.noreply.github.com",
                 "commit-tree", tree, *args, "-m", "HENGCE sealed display "+packet["stage"])
    git("push", "--quiet", "origin", commit+":"+REF)
    return commit


def tip():
    ls = git("ls-remote", "--refs", "origin", REF)
    return ls.split()[0] if ls else ""


def fetch_tip():
    git("fetch", "--quiet","--no-tags","origin", REF)
    return git("rev-parse","FETCH_HEAD")


def eligible(req, now, environ):
    owner = environ.get("GITHUB_REPOSITORY_OWNER","")
    if (not owner or environ.get("GITHUB_ACTOR") != owner
            or environ.get("GITHUB_EVENT_NAME") != "push"
            or environ.get("GITHUB_REF") != "refs/heads/main"
            or environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or req.get("mode") != "RESEARCH_ONLY_NO_ORDERS"
            or req.get("schema") != "HENGCE_SCAN_REQUEST_V1"
            or now.weekday() >= 5 or not 540 <= now.hour*60+now.minute < 810):
        return False
    cfg = req.get("sealed_top5") or {}
    if not cfg or cfg.get("id") != req.get("request_id") or cfg.get("schema") != SCHEMA:
        return False
    rt = datetime.fromisoformat(req["requested_at_taipei"])
    return (rt.tzinfo is not None and rt.astimezone(TW).date()==now.date()
            and -10 <= (now-rt).total_seconds() <= 480
            and len(raw(cfg["recipient"]))==32)


def handshake():
    # Optional, opt-in only. Schedules, PRs, normal scan requests and old requests do nothing.
    if os.getenv("GITHUB_EVENT_NAME") != "push" or not Path(REQUEST).is_file():
        return None
    req = json.loads(Path(REQUEST).read_text("utf-8"))
    if "sealed_top5" not in req:
        return None
    if not eligible(req, datetime.now(TW), os.environ):
        print("SEALED_DISPLAY_INELIGIBLE")
        return None
    head = os.environ["GITHUB_SHA"]
    if git("log","-1","--format=%H","--",REQUEST) != head:
        return None
    peer = req["sealed_top5"]["recipient"]
    key = new_key()
    hello = {"schema": SCHEMA, "id": req["request_id"], "run": os.environ["GITHUB_RUN_ID"],
             "commit":head,"recipient":peer,"sender":public(key),"salt":b64(os.urandom(32))}
    keys = shared(key,peer,hello)
    prior = fetch_tip() if tip() else ""
    current = send({"stage":"hello","hello":hello}, prior)
    deadline = time.monotonic()+75
    while time.monotonic() < deadline:
        time.sleep(2)
        if tip()==current:
            continue
        reply = fetch_tip()
        if git("rev-parse",reply+"^") != current:
            raise ValueError("changed relay")
        if int(git("cat-file","-s",reply+":"+PACKET)) > 2048:
            raise ValueError("request too large")
        packet = json.loads(git("show",reply+":"+PACKET))
        codes = validate_codes(unseal(keys,hello,"ask",packet)["codes"])
        return keys,hello,codes,reply
    print("SEALED_DISPLAY_NO_PRIVATE_REQUEST")
    return None


def quote(code,row,received):
    # Only whitelisted regular-board fields. Never copy the complete paid row.
    out = {"ticker":code, "state":"UNVERIFIED"}
    if not row or str(row.get("stock_id"))!=code:
        return dict(out,state="MISSING")
    try:
        ts = datetime.fromisoformat(str(row["date"]))
        ts = ts.replace(tzinfo=TW) if ts.tzinfo is None else ts.astimezone(TW)
        age = (received-ts).total_seconds()
        if ts.date()!=received.date() or age < -5 or not 540<=ts.hour*60+ts.minute<=810:
            return dict(out,state="OUTSIDE_SESSION")
        vol = float(row["total_volume"])
        if (not math.isfinite(vol) or vol<=0 or not vol.is_integer()
                or row.get("is_simulated") in (1, True,"1","true","True")):
            return dict(out,state="NO_VERIFIED_TRADE")
        def num(name):
            val = float(row[name])
            if not math.isfinite(val) or val<=0:
                raise ValueError("price")
            return val
        last,op,hi,lo = map(num,("close","open","high","low"))
        if not (lo<=last<=hi and lo<=op<=hi):
            return dict(out,state="BAD_RANGE")
        prev = row.get("yesterday_close")
        if prev is None and row.get("change_price") is not None:
            prev = round(last-float(row["change_price"]),4)
        if prev is not None:
            prev = float(prev)
            if not math.isfinite(prev) or prev<=0:
                prev = None
        return dict(out,state="CURRENT" if age<=600 else "LAST_TRADE_IDLE",
                    last_trade_at_taipei=ts.isoformat(),quote_market_date=ts.date().isoformat(),
                    last_price_twd=last,open_twd=op,high_twd=hi,low_twd=lo,volume_lots=int(vol),
                    reference_twd=prev,price_semantics="LAST_EXECUTED_TRADE")
    except (KeyError, ValueError, TypeError, OverflowError):
        return out


def complete(exchange, snapshot, active, received, status):
    keys,hello,codes,parent = exchange
    if (status["source"]!="FinMind" or not status["active_universe_transport_full_coverage"]
            or status["unexpected_missing_count"]!=0 or status["trading_authority"] is not False
            or status["finmind_metric_observation_count"]<0.98*status["active_required_count"]):
        raise ValueError("market coverage")
    rows = [quote(c, snapshot.get(c) if c in active else None,received) for c in validate_codes(codes)]
    report = {"schema":"HENGCE_FINMIND_VERIFIED_PER_STOCK_QUOTE_V1",
              "source":"FinMind taiwan_stock_tick_snapshot","research_only":True,
              "broker_execution":False,"model_authority":False,"trade_signal":False,
              "generated_at_taipei":received.isoformat(),"source_market_date":received.date().isoformat(),
              "context_payload_sha256":status["context_payload_sha256"],"quotes":rows}
    send(seal(keys,hello,"answer",report),parent)
    print("SEALED_DISPLAY_SENT_AWAIT_AGGREGATE_VALIDATION")
