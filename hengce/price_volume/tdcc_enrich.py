# TDCC pair enrichment, standard library only
import json,sys
from pathlib import Path
from datetime import datetime
def enrich(scan,pair):
    day=scan['date']
    receipts=pair['source_receipts']
    if any(x['status']!='COMPLETE' or x['observed_at_taipei'][:10]>day for x in receipts):
        raise ValueError('TDCC unavailable at decision date')
    lookup={x[0]:x for x in pair['rows']}
    if len(lookup)!=len(pair['rows']): raise ValueError('duplicate ticker')
    for row in scan['rows']:
        x=lookup.get(row['ticker'])
        if not x: continue
        _,n0,n1,s0,s1,t0,t1=x
        if min(t0,t1)<=0: continue
        row['tdcc']={'previous_snapshot':receipts[0]['snapshot_date'],'latest_snapshot':receipts[1]['snapshot_date'],'small_holders_previous':n0,'small_holders_latest':n1,'small_holders_delta':n1-n0,'small_holders_change_pct':100*(n1/n0-1) if n0 else None,'small_share_pct_change_points':100*(s1/t1-s0/t0),'daily_turnover_pct_proxy':100*row['volume_shares']/t1,'denominator':'latest TDCC total shares','total_shares_changed':t0!=t1,'raw_byte_hash_verified':pair['raw_byte_hash_verified']}
    scan['tdcc_matched']=sum('tdcc' in r for r in scan['rows'])
    scan['tdcc_small_increased']=sum(r.get('tdcc',{}).get('small_holders_delta',0)>0 for r in scan['rows'])
    scan['tdcc_status']='VERIFIED' if pair['raw_byte_hash_verified'] else 'PROVISIONAL_RECEIPT_ONLY'
    return scan
if __name__=='__main__':
    scan,pair,out=sys.argv[1:]
    result=enrich(json.loads(Path(scan).read_text()),json.loads(Path(pair).read_text()))
    Path(out).write_text(json.dumps(result,ensure_ascii=False,allow_nan=False))
    print(result['tdcc_matched'],result['tdcc_small_increased'],result['tdcc_status'])
