#!/usr/bin/env python3
"""Read-only official spot candle collector; no API keys or trading calls."""
import json, urllib.request, urllib.parse, time, os, sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D, getcontext
from pathlib import Path
getcontext().prec=40
DAY=86400000
COINS=['BTC','ETH','HYPE','ZEC','SOL','XRP','BNB']
HOSTS=['https://data-api.binance.vision','https://api.binance.com','https://api1.binance.com','https://api2.binance.com','https://api3.binance.com','https://api4.binance.com']
HL='https://api.hyperliquid.xyz/info'
WITA=timezone(timedelta(hours=8))
def now(): return datetime.now(timezone.utc)
def iso(ms): return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat()
def date_wita(ms): return datetime.fromtimestamp((ms+DAY)/1000,WITA).date().isoformat()
def get(url,body=None):
    req=urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={'User-Agent':'40MA-ReadOnly/1.0','Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=15) as r: return json.loads(r.read(),parse_float=D)
def binance(path,params):
    errors=[]
    for host in HOSTS:
        url=host+path+'?'+urllib.parse.urlencode(params)
        try: return get(url),url
        except Exception as e: errors.append(f'{host}: {e}')
    raise RuntimeError('; '.join(errors))
def validate(rows,cutoff):
    rows=sorted(rows)
    if not rows or rows[-1][0]!=cutoff-DAY: raise ValueError('Latest completed UTC candle missing')
    for i,(t,end,p) in enumerate(rows):
        if t%DAY or end!=t+DAY-1 or not p.is_finite() or p<=0 or (i and t!=rows[i-1][0]+DAY): raise ValueError('Invalid, duplicate or discontinuous candle')
    if len(rows)<41: raise ValueError('Fewer than 41 complete candles')
    return rows

def calculate(rows):
    prices=[x[2] for x in rows]
    signs=[]; sums=[]; buys=[]; sells=[]
    for i in range(39,len(prices)):
        s=sum(prices[i-39:i+1]); sums.append(s)
        diff=prices[i]*40-s; sign=(diff>0)-(diff<0)
        if signs:
            if signs[-1]<=0 and sign>0: buys.append(rows[i][0])
            if signs[-1]>=0 and sign<0: sells.append(rows[i][0])
        signs.append(sign)
    s=signs[-1]; prev=signs[-2]; signal='BUY' if s>0 and prev<=0 else 'SELL' if s<0 and prev>=0 else None
    streak=0
    if s:
        for sign in reversed(signs):
            if sign!=s: break
            streak+=1
    sma=sums[-1]/40; threshold=sum(prices[-39:])/39
    band=abs(prices[-1]/threshold-1)*100
    action=signal or ('Monitor both directions' if not s else ('Prepare cash' if band<=5 else 'Wait') if s<0 else ('Prepare to sell' if band<=5 else 'Hold if already holding'))
    return dict(close=str(prices[-1]),sma=str(sma),distance_pct=str((prices[-1]/sma-1)*100),signal=signal,regime=['Below','Equal','Above'][s+1],streak=streak,streak_lower_bound=bool(s and streak==len(signs)),last_buy=date_wita(buys[-1]) if buys else None,last_sell=date_wita(sells[-1]) if sells else None,next_threshold=str(threshold),next_direction='Above' if s<0 else 'Below' if s>0 else 'Either',proximity_pct=str(band),action=action,previous_close=str(prices[-2]),previous_sma=str(sums[-2]/40),count=len(rows),first_open_utc=iso(rows[0][0]),last_close_utc=iso(rows[-1][1]))

def fetch_binance(coin,cutoff):
    symbol=coin+'USDT'; metadata,meta_url=binance('/api/v3/exchangeInfo',{'symbol':symbol}); m=metadata['symbols'][0]
    if m['symbol']!=symbol or m['baseAsset']!=coin or m['quoteAsset']!='USDT' or m.get('isSpotTradingAllowed') is not True: raise ValueError('Spot metadata mismatch')
    allrows=[]; sources=[meta_url]; end=cutoff-1
    for _ in range(6):
        raw,url=binance('/api/v3/klines',{'symbol':symbol,'interval':'1d','endTime':end,'limit':1000 if not allrows else 1000}); sources.append(url)
        batch=[(int(r[0]),int(r[6]),D(str(r[4]))) for r in raw if int(r[0])<cutoff]
        if not batch: break
        allrows=batch+allrows; result=calculate(validate(allrows,cutoff))
        if not result['streak_lower_bound'] and result['last_buy'] and result['last_sell'] or len(batch)<1000: break
        end=min(r[0] for r in batch)-1
    rows=validate(allrows,cutoff); return rows,sources,symbol

def fetch_hype(cutoff):
    meta=get(HL,{'type':'spotMeta'}); tokens={t['index']:t['name'] for t in meta['tokens']}; matches=[u for u in meta['universe'] if [tokens.get(i) for i in u['tokens']]==['HYPE','USDC']]
    if len(matches)!=1: raise ValueError('HYPE/USDC spot identity ambiguous or missing')
    m=matches[0]; sym='@'+str(m['index']); allrows=[]; end=cutoff-1
    for _ in range(6):
        start=end+1-1000*DAY
        raw=get(HL,{'type':'candleSnapshot','req':{'coin':sym,'interval':'1d','startTime':start,'endTime':end}})
        if any(r.get('s')!=sym or r.get('i')!='1d' for r in raw): raise ValueError('Unexpected instrument or interval')
        batch=[(int(r['t']),int(r['T']),D(str(r['c']))) for r in raw if int(r['t'])<cutoff and int(r['t'])<=end]
        if not batch: break
        allrows=batch+allrows; result=calculate(validate(allrows,cutoff))
        if not result['streak_lower_bound'] and result['last_buy'] and result['last_sell'] or len(batch)<1000: break
        end=min(r[0] for r in batch)-1
    return validate(allrows,cutoff),[HL],sym

def main():
    started=now(); cutoff=int(started.timestamp()*1000)//DAY*DAY
    report={'candle_date_utc':datetime.fromtimestamp((cutoff-DAY)/1000,timezone.utc).date().isoformat(),'confirmation_date_wita':date_wita(cutoff-DAY),'started_utc':started.isoformat(),'markets':{},'method':'40-day SMA, strict completed UTC spot close crossovers, long/cash only; 5% proximity band'}
    out=Path('reports'); out.mkdir(exist_ok=True); path=out/(report['candle_date_utc']+'.json')
    previous=json.loads(path.read_text()) if path.exists() else {}
    from concurrent.futures import ThreadPoolExecutor
    def collect(coin):
        errors=[]
        for attempt in range(3):
            try:
                rows,sources,symbol=(fetch_hype(cutoff) if coin=='HYPE' else fetch_binance(coin,cutoff))
                return dict(calculate(rows),status='verified',market=symbol,quote='USDC' if coin=='HYPE' else 'USDT',sources=sources,retrieved_utc=now().isoformat(),candles=[[t,e,str(p)] for t,e,p in rows])
            except Exception as e: errors.append(str(e)); time.sleep(2**attempt)
        prior=previous.get('markets',{}).get(coin,{})
        if prior.get('status')=='verified':
            try:
                rows=validate([(int(t),int(e),D(p)) for t,e,p in prior['candles']],cutoff)
                return dict(prior,**calculate(rows))
            except Exception: pass
        return dict(status='unavailable',errors=errors,retrieved_utc=now().isoformat())
    with ThreadPoolExecutor(max_workers=7) as pool:
        report['markets']=dict(zip(COINS,pool.map(collect,COINS)))
    report['finished_utc']=now().isoformat(); report['verified_count']=sum(m['status']=='verified' for m in report['markets'].values())
    tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(report,indent=2)); tmp.replace(path)
    latest=out/'latest.json'; latest.write_text(path.read_text())
    print(f"Verified {report['verified_count']}/7 for {report['candle_date_utc']}")
if __name__=='__main__': main()
