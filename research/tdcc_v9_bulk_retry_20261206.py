import concurrent.futures,os,json,pathlib,gzip,urllib.request,urllib.parse,urllib.error,hashlib,time
out=pathlib.Path("v9_raw");out.mkdir(exist_ok=True)
token=os.environ["FINMIND_TOKEN"].strip()
dates=["20190329","20201204","20201211","20201225","20201231","20210108","20210205","20210226","20210305","20210312","20210319","20210326","20210401","20210409","20210416","20210423","20210507","20210521","20210604","20210618","20210625","20210723","20210806","20210820","20210827","20210903","20210924","20211001","20211008","20211015","20211022","20211029","20211105","20211119","20211203","20211210","20220211","20220218","20220225"]
def get(d):
 day=d[:4]+"-"+d[4:6]+"-"+d[6:]
 url="https://api.finmindtrade.com/api/v4/data?"+urllib.parse.urlencode({"dataset":"TaiwanStockHoldingSharesPer","start_date":day})
 for i in range(2):
  try:
   req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token,"Accept":"application/json","User-Agent":"HENGCE-TDCC-REPAIR"})
   with urllib.request.urlopen(req,timeout=40) as f: raw=f.read()
   j=json.loads(raw)
   if str(j.get("status"))!="200" or not isinstance(j.get("data"),list):raise ValueError("API_STATUS")
   rows=[x for x in j["data"] if x.get("date")==day]
   if not rows:raise ValueError("NO_EXACT_DATE")
   (out/(d+".json.gz")).write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(",",":")).encode()))
   return {"date":d,"rows":len(rows),"response_sha256":hashlib.sha256(raw).hexdigest()}
  except Exception as e:
   code=getattr(e,"code",None)
   err=type(e).__name__+(":"+str(code) if code else "")
   if code in (400,401,403,429):break
 return {"date":d,"error":err}
# Exact marketwide query semantics from the original November 7 manifest.
first=get("20210108")
results=[first]
if first.get("rows"):
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:results+=list(ex.map(get,[d for d in dates if d!="20210108"]))
(out/"receipt.json").write_text(json.dumps({"query":"TaiwanStockHoldingSharesPer, start_date only", "requested_dates":dates,"results":results},indent=2))
print("exact dates",sum("rows" in r for r in results),"errors",sum("error" in r for r in results),"first",first.get("error","OK"))
