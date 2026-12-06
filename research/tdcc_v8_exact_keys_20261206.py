import csv, gzip, json, os, pathlib, urllib.request, urllib.parse, hashlib, concurrent.futures, collections, time
KEYS="""20190329 2867
20201204 2834,2884
20201211 2892,4904
20201225 2316
20201231 4154
20210108 1342,1452,1516,1618,1626,1727,1729,1736,1785,1809,2020,2208,2317,2345,2352,2359,2360,2362,2397,2421,2427,2439,2442,2443,2444,2450,2459,2461,2480,2492,2528,2538,2601,2607,2617,2634,2705,2706,2718,2739,2743,2823,2851,2882,2892,2908,2916,3038,3051,3056,3059,3060,3141,3162,3234,3265,3272,3312,3321,3323,3338,3354,3372,3373,3374,3443,3455,3484,3494,3519,3527,3528,3570,3580,3593,3597,3645,3653,3679,3686,3705,3707,3709,4102,4109,4120,4121,4137,4138,4139,4148,4155,4162,4175,4205,4420,4438,4530,4533,4551,4552,4560,4562,4572,4609,4702,4706,4722,4741,4754,4912,4927,4971,4979,4989,5011,5102,5211,5234,5243,5272,5274,5278,5285,5301,5344,5345,5351,5426,5450,5488,5489,5515,5522,5525,5701,5864,5906,6026,6109,6112,6114,6118,6120,6124,6140,6141,6156,6168,6174,6176,6183,6191,6195,6210,6212,6240,6263,6271,6277,6279,6287,6425,6432,6443,6452,6456,6465,6469,6470,6496,6505,6538,6577,6581,6582,6598,6603,6613,6624,6629,6640,6674,6702,6715,7556,8011,8016,8027,8039,8046,8054,8072,8077,8081,8085,8092,8099,8155,8163,8213,8249,8284,8403,8410,8426,8427,8442,8443,8450,8454,8466,8499,8930,8936,8938,8941,9918,9929,9934,9937,9940,9942,9945,9955
20210205 1605
20210226 2633,2882,2897,3576
20210305 2890
20210312 2303
20210319 2356,2889
20210326 1326,2609,6005
20210401 1326,2603,2801,2823,6005
20210409 2610,3682,6505
20210416 2801,2892,3481
20210423 1326,2105,2353,2371,2409,2880,2884,2885,2888,2897,3576,3682
20210507 2812,2881,2887,5876
20210521 1402,2002,2371,2382,2618
20210604 2356,2618,2801,2845,2884
20210618 2838
20210625 2324,3481
20210709 2330,2371
20210716 2382
20210723 2002,2618
20210730 2002,2834
20210806 2408,2633,2801,5820
20210820 2609,2887,2890,3481,5876,6505
20210827 1326,2105,2301,2371,2408,2887,5820,6116
20210903 2301,2382,2633,2888,2891,2892
20210911 1326,1605,2344,2881,6505
20210924 1605,2105,2303,2324,2412,2886,2887,3045,5820
20211001 2408,2409,2412,2603,2845,2881,3231,3682,3711,5876,6116
20211008 1802,2356,2412,2610,2633,2838,2881,2886,3045,4904,5880
20211015 1402,1802,2603,2838,2890,3045,4938
20211022 2886,3045,4938
20211029 2618,2801,2812,2838,2867,2883,2885,2886,6116,6505
20211105 2882
20211119 2603,2897,5820,5880
20211203 2301,2412,2845,2880,2885,2890,2891,3481,3682,6116
20211210 2324,2356,2408,2610,2801,2845,2883,2886,2887,2888,3045,5820,6116
20220211 2610,2633,2812,2838,5880
20220218 2353,2881,2885,2890,3682,4938,6005
20220225 2356,2633,2812,2880,2883,2888,2892,3682,5876
20260320 7885"""
wanted=collections.defaultdict(set)
for ln in KEYS.splitlines():
 d,ts=ln.split(); d=d[:4]+'-'+d[4:6]+'-'+d[6:]
 for t in ts.split(','): wanted[t].add(d)
assert sum(map(len,wanted.values()))==421
out=pathlib.Path('private_source');out.mkdir(exist_ok=True)
token=os.environ.get('FINMIND_TOKEN','').strip()
def fetch(item):
 t,ds=item
 a,b=min(ds),max(ds)
 query={'dataset':'TaiwanStockHoldingSharesPer','data_id':t,'start_date':a,'end_date':b}
 url='https://api.finmindtrade.com/api/v4/data?'+urllib.parse.urlencode(query)
 for i in range(2):
  try:
   req=urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept':'application/json','User-Agent':'HENGCE-TDCC-EXACT-KEY-REPAIR'})
   with urllib.request.urlopen(req,timeout=25) as f: raw=f.read()
   j=json.loads(raw)
   if str(j.get('status'))!='200' or not isinstance(j.get('data'),list):raise ValueError('API_STATUS')
   rows=[r for r in j['data'] if str(r.get('stock_id'))==t and str(r.get('date')) in ds]
   (out/(t+'.json.gz')).write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False).encode()))
   return {'ticker':t,'requested_dates':sorted(ds),'returned_dates':sorted({r['date'] for r in rows}),'matched_rows':len(rows),'response_sha256':hashlib.sha256(raw).hexdigest()}
  except Exception as e:
   err=type(e).__name__+(':'+str(getattr(e,'code','')) if getattr(e,'code',None) else '')
   if i==0:time.sleep(1)
 return {'ticker':t,'requested_dates':sorted(ds),'error':err}
if not token: raise SystemExit('MISSING_EXISTING_FINMIND_TOKEN')
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
 records=list(ex.map(fetch,sorted(wanted.items())))
(out/'receipt.json').write_text(json.dumps({'source':'existing FinMind TaiwanStockHoldingSharesPer','requested_keys':421,'requests':len(records),'results':records},ensure_ascii=False,indent=2))
print('requests',len(records),'matched_keys',sum(len(r.get('returned_dates',[])) for r in records),'error_requests',sum('error' in r for r in records))
# Existing archive data is already committed; transport only selected-date raw mirror bytes.
archive=pathlib.Path('ownership/tdcc/backfill_candidate/wirelessr')
for d in sorted({x.replace('-','') for ds in wanted.values() for x in ds}):
 p=archive/d/'tdcc_1_5_raw.csv.gz'
 if p.exists():
  import shutil
  shutil.copyfile(p,out/('mirror_'+d+'.csv.gz'))
