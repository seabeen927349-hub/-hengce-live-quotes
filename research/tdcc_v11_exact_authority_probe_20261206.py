import os,json,urllib.request,urllib.parse,urllib.error,hashlib,gzip,pathlib,re
token=os.environ.get('FINMIND_TOKEN','').strip()
out=pathlib.Path('v11_source');out.mkdir(exist_ok=True)
receipts=[]
def query(label,params):
 if not token:return {'label':label,'status':'MISSING_TOKEN'}
 url='https://api.finmindtrade.com/api/v4/data?'+urllib.parse.urlencode(params)
 try:
  with urllib.request.urlopen(urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept':'application/json','User-Agent':'HENGCE-TDCC-RESEARCH'}),timeout=40) as f: raw=f.read()
  obj=json.loads(raw); data=obj.get('data')
  if not isinstance(data,list):return {'label':label,'status':'INVALID_RESPONSE','message':str(obj.get('msg',''))[:200].replace(token,'[redacted]')}
  rows=[r for r in data if r.get('date')==params['start_date']]
  if params['dataset']=='TaiwanStockHoldingSharesPer' and rows:
   (out/(label+'.json.gz')).write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False).encode()))
  return {'label':label,'status':obj.get('status'),'rows':len(rows),'response_sha256':hashlib.sha256(raw).hexdigest()}
 except urllib.error.HTTPError as e:
  body=e.read(8192).decode('utf-8','replace')
  try: j=json.loads(body); msg=str(j.get('msg',j.get('message',j.get('detail',''))))
  except: msg='Non-JSON error body'
  msg=msg.replace(token,'[redacted]') if token else msg
  msg=re.sub(r'https?://\S+','[url]',msg)
  return {'label':label,'status':e.code,'message':msg[:300]}
 except Exception as e:return {'label':label,'status':type(e).__name__}
d='2021-01-08'
base={'dataset':'TaiwanStockHoldingSharesPer','start_date':d,'end_date':d}
r=query('20210108_full',base);receipts.append(r)
# One individual test to distinguish bulk entitlement and dataset entitlement.
if not r.get('rows') and r['status'] not in (401,403,429,'MISSING_TOKEN'):
 receipts.append(query('20210108_1342',{**base,'data_id':'1342'}))
if not any(x.get('rows') for x in receipts) and all(x['status'] not in (401,429,'MISSING_TOKEN') for x in receipts):
 receipts.append(query('control_price',{'dataset':'TaiwanStockPrice','data_id':'2330','start_date':d,'end_date':d}))
(out/'receipt.json').write_text(json.dumps(receipts,ensure_ascii=False,indent=2))
print(json.dumps(receipts,ensure_ascii=False))
