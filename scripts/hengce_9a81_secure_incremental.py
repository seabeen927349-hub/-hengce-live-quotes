#!/usr/bin/env python3
"""Incremental 9A81 encrypted transport; never persist plaintext in source repo."""
import base64, csv, datetime as dt, hashlib, io, json, os, pathlib, zlib
from zoneinfo import ZoneInfo
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from hengce_9a81_secure_2026_export import get_data, fetch_day, PUBLIC_TRANSPORT_KEY_B64, FIELDS
ROOT=pathlib.Path("research/9a81_secure_2026_incremental")
FIRST="2026-11-23"
INFO=b"HENGCE-9A81-INCREMENTAL-v1"
def aad(day): return ("HENGCE:9A81:"+day+":incremental:v1").encode()
def dump(path,obj):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,separators=(",",":"))+"\n",encoding="utf-8")
    tmp.replace(path)
def main():
    from hengce_finmind_priority import INCREMENTAL_9A81_ENABLED
    if not INCREMENTAL_9A81_ENABLED:
        print('::notice::9A81 price-level downloads disabled; existing data preserved')
        return
    ROOT.mkdir(parents=True,exist_ok=True)
    token=os.environ.get("FINMIND_TOKEN","").strip()
    if not token: raise RuntimeError("BLOCKED_NO_TOKEN")
    now=dt.datetime.now(ZoneInfo("Asia/Taipei"))
    target=(now.date() if now.hour>=22 else now.date()-dt.timedelta(days=1))
    target=min(target,dt.date(2026,12,31)).isoformat()
    calendar=get_data("data",{"dataset":"TaiwanStockTradingDate","start_date":FIRST,"end_date":target},token)
    days=sorted({str(x["date"])[:10] for x in calendar if FIRST<=str(x.get("date",""))[:10]<=target})
    if not days or days[0]!=FIRST: raise RuntimeError("TRUNCATED_CALENDAR")
    old=ROOT/"manifest.json"
    prior=json.loads(old.read_text()) if old.exists() else {"dates":{}}
    records=prior["dates"]
    if not set(records).issubset(days): raise RuntimeError("CALENDAR_REGRESSION")
    recipient=x25519.X25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(PUBLIC_TRANSPORT_KEY_B64+"="))
    for day in days:
        dest=ROOT/(day+".json")
        if day in records:
            if not dest.exists() or hashlib.sha256(dest.read_bytes()).hexdigest()!=records[day]: raise RuntimeError("EXISTING_ENVELOPE_HASH_MISMATCH")
            continue
        try:
            _,rows=fetch_day(day,token)
            if not rows or len(rows)!=len(set(rows)): raise RuntimeError("EMPTY_OR_DUPLICATE_PRICE_ROWS")
            buf=io.StringIO(); w=csv.writer(buf,lineterminator="\n");w.writerow(FIELDS);w.writerows(sorted(rows))
            raw=buf.getvalue().encode()
            ephemeral=x25519.X25519PrivateKey.generate()
            key=HKDF(algorithm=hashes.SHA256(),length=32,salt=None,info=INFO).derive(ephemeral.exchange(recipient))
            nonce=os.urandom(12)
            enc=ChaCha20Poly1305(key).encrypt(nonce,zlib.compress(raw,9),aad(day))
            dump(dest,{"schema":"HENGCE_9A81_DAY_ENVELOPE_V1","broker":"9A81","date":day,"rows":len(rows),"sha256":hashlib.sha256(raw).hexdigest(),"ephemeral_pub_b64":base64.urlsafe_b64encode(ephemeral.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode(),"nonce_b64":base64.urlsafe_b64encode(nonce).decode(),"payload_b64":base64.b64encode(enc).decode()})
            records[day]=hashlib.sha256(dest.read_bytes()).hexdigest()
        except Exception as ex:
            print("PENDING",day,type(ex).__name__)
            break
    dump(old,{"schema":"HENGCE_9A81_INCREMENTAL_MANIFEST_V1","broker":"9A81","calendar_dates":days,"dates":records,"latest_verified_date":max(records,default=None),"target":target,"complete":set(records)==set(days)})
    print("ENCRYPTED_DAYS",len(records),"EXPECTED",len(days))
if __name__=="__main__": main()
