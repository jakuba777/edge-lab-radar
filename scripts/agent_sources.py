"""Separate source adapters for the research desk. Public read-only data, no betting actions."""
import csv
import datetime as dt
import hashlib
import io
import json
import pathlib
from zoneinfo import ZoneInfo
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor

MAX_BYTES=12_000_000
class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip=0
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in ("script","style"): self.skip+=1
    def handle_endtag(self,tag):
        if tag in ("script","style"): self.skip=max(0,self.skip-1)
    def handle_data(self,data):
        if not self.skip and data.strip(): self.parts.append(data.strip())

def download(url):
    with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"EDGE-LAB research audit/1.1"}),timeout=15) as r:
        if urlparse(r.geturl()).hostname != urlparse(url).hostname:
            raise ValueError("unexpected redirect host")
        raw=r.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES: raise ValueError("source too large")
    return raw

def html_sample(raw,day):
    p=VisibleText()
    p.feed(raw.decode("utf-8",errors="replace"))
    text=" ".join(p.parts)
    return {"text_excerpt":text[:16000],"date_iso_in_text":day in text,
            "limitation":"Unstructured excerpt only; no verified complete fixture list, current quotes or status."}

def history(raw,day):
    try: content=raw.decode("utf-8-sig")
    except UnicodeDecodeError: content=raw.decode("cp1252")
    reader=csv.DictReader(io.StringIO(content))
    if not {"Date","HomeTeam","AwayTeam","FTHG","FTAG"}.issubset(reader.fieldnames or []):
        raise ValueError("wrong CSV schema")
    rows=[]; seen=set()
    for r in reader:
        try:
            d=None
            for fmt in ("%d/%m/%Y","%d/%m/%y"):
                try: d=dt.datetime.strptime(r["Date"],fmt).date();break
                except ValueError: pass
            if d is None or d.isoformat()>=day: continue
            h,a=int(r["FTHG"]),int(r["FTAG"])
            key=(d,r["HomeTeam"],r["AwayTeam"])
            if key in seen or min(h,a)<0 or max(h,a)>20: continue
            seen.add(key);rows.append((h,a,d))
        except (ValueError,TypeError,KeyError): continue
    if not rows: raise ValueError("no prior completed matches")
    n=len(rows)
    return {"n":n,"last_match_date":max(r[2] for r in rows).isoformat(),
            "mean_goals":sum(h+a for h,a,_ in rows)/n,
            "btts_frequency":sum(h>0 and a>0 for h,a,_ in rows)/n,
            "limitation":"Historical league aggregates, not match probabilities."}

def parse(kind,raw,day):
    if kind=="html": return html_sample(raw,day)
    if kind=="history": return history(raw,day)
    data=json.loads(raw)
    if kind=="espn":
        events=data.get("events")
        if not isinstance(events,list): raise ValueError("wrong ESPN schema")
        rows=[]
        for event in events:
            stamp=dt.datetime.fromisoformat(event["date"].replace("Z","+00:00"))
            if stamp.tzinfo is None or stamp.astimezone(ZoneInfo("Europe/Warsaw")).date().isoformat()!=day: continue
            rows.append({k:event.get(k) for k in ("id","date","name","status")})
        return {"n":len(rows),"events":rows[:100],"limitation":"Premier League only, no complete global coverage."}
    if kind=="sportsdb":
        events=data.get("events") or []
        if not isinstance(events,list): raise ValueError("wrong events schema")
        rows=[{k:r.get(k) for k in ("idEvent","strHomeTeam","strAwayTeam","strLeague","dateEvent","strTimestamp","strStatus")} for r in events if r.get("dateEvent")==day]
        return {"n":len(rows),"events":rows[:150],"truncated":len(rows)>150,"limitation":"Coverage limited by provider tier; timestamps need confirmation."}
    if kind=="statsbomb":
        if not isinstance(data,list): raise ValueError("wrong competitions schema")
        return {"n":len(data),"competitions":[{k:r.get(k) for k in ("competition_id","competition_name","season_name","match_available")} for r in data[:100]],"limitation":"Historical coverage catalogue only; no current lineups or match xG."}
    if kind=="openliga":
        if not isinstance(data,list): raise ValueError("wrong matches schema")
        rows=[r for r in data if str(r.get("matchDateTime","")).startswith(day)]
        return {"n":len(rows),"matches":[{k:r.get(k) for k in ("matchID","matchDateTimeUTC","team1","team2","matchIsFinished","matchResults")} for r in rows[:50]],"limitation":"Bundesliga only; exact market settlement must still be checked."}
    raise ValueError("unknown source type")

def specs(day):
    y=int(day[:4]); season=y if int(day[5:7])>=7 else y-1
    code=f"{season%100:02d}{(season+1)%100:02d}"
    return {
      "global_scanner":("TheSportsDB","sportsdb",f"https://www.thesportsdb.com/api/v1/json/123/eventsday.php?d={day}&s=Soccer"),
      "quant":("Football-Data.co.uk","history",f"https://www.football-data.co.uk/mmz4281/{code}/D1.csv"),
      "market_intelligence":("Superbet","html","https://superbet.pl/zaklady-bukmacherskie/pilka-nozna"),
      "football_intelligence":("StatsBomb","statsbomb","https://raw.githubusercontent.com/statsbomb/open-data/master/data/competitions.json"),
      "risk_manager":("Rotascore","html",f"https://www.rotascore.com/en/matches/{day}"),
      "red_team":("Sky Sports","html",f"https://www.skysports.com/football-scores-fixtures/{day}"),
      "performance_auditor":("OpenLigaDB","openliga",f"https://api.openligadb.de/getmatchdata/bl1/{season}"),
      "head_trader":("LiveScore","html",f"https://www.livescores.com/football/{day}/?tz=1"),
    }

def collect(day,fetch=download):
    dt.date.fromisoformat(day)
    def one(spec):
        name,kind,url=spec
        record={"provider":name,"url":url,"requested_date":day,"retrieved_utc":dt.datetime.now(dt.timezone.utc).isoformat()}
        try:
            raw=fetch(url)
            data=parse(kind,raw,day)
            status="excerpt_only" if kind=="html" else "historical_only" if kind in ("history","statsbomb") else "partial_coverage"
            return dict(record,status=status,sha256=hashlib.sha256(raw).hexdigest(),data=data)
        except Exception as exc:
            return dict(record,status="unavailable",error_type=type(exc).__name__)
    sources=specs(day)
    with ThreadPoolExecutor(max_workers=4) as pool:
        result=dict(zip(sources,pool.map(one,sources.values())))
    y=int(day[:4]); season=y if int(day[5:7])>=7 else y-1
    prev=f"{(season-1)%100:02d}{season%100:02d}"
    fallbacks={
        "quant":("Football-Data.co.uk (previous season)","history",f"https://www.football-data.co.uk/mmz4281/{prev}/D1.csv"),
        "risk_manager":("ESPN","espn",f"https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard?dates={day.replace('-','')}")
    }
    for role, spec in fallbacks.items():
        if result[role]["status"]=="unavailable":
            previous=result[role]
            result[role]=one(spec)
            result[role]["fallback_from"]={k:v for k,v in previous.items() if k!="data"}
    return result

def self_test():
    assert len({v[0] for v in specs("2026-12-12").values()})==8
    raw=b"Date,HomeTeam,AwayTeam,FTHG,FTAG\n11/12/26,A,B,1,2\n12/12/26,C,D,3,4\n11/12/26,A,B,1,2\n"
    assert history(raw,"2026-12-12")["n"]==1
    def fail(url): raise OSError("test")
    assert all(r["status"]=="unavailable" for r in collect("2026-12-12",fail).values())
    assert html_sample(b"<script>hidden</script><p>visible</p>","2026-12-12")["text_excerpt"]=="visible"
    espn=b'{"events":[{"id":"a","date":"2026-12-12T12:00:00Z","name":"A - B"},{"id":"b","date":"2026-12-12T23:30:00Z","name":"C - D"}]}'
    assert parse("espn",espn,"2026-12-12")["n"]==1
    assert collect("2026-12-12",fail)["quant"]["fallback_from"]["status"]=="unavailable"
    print("Source adapter mock tests passed")

def probe():
    now=dt.datetime.now(dt.timezone.utc)
    day=now.astimezone(ZoneInfo("Europe/Warsaw")).date().isoformat()
    sources=collect(day)
    manifest={}
    for role,record in sources.items():
        data=record.get("data",{})
        entry={k:v for k,v in record.items() if k!="data"}
        entry["record_count"]=data.get("n")
        entry["limitations"]=data.get("limitation")
        entry["date_iso_in_text"]=data.get("date_iso_in_text")
        manifest[role]=entry
        print(role,entry["provider"],entry["status"],"records=",entry["record_count"],"error=",entry.get("error_type","-"))
    retrieved=sum(r["status"]!="unavailable" for r in manifest.values())
    output={"generated_utc":now.isoformat(),"date_warsaw":day,"mode":"source_probe_no_ai",
            "status":"diagnostic_only","retrieved":retrieved,"total":len(manifest),"sources":manifest,
            "notice":"Retrieval is not verification. No current market completeness or independent settlement is established."}
    out=pathlib.Path("proof/agent-source-probe.json")
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")
    print("SOURCE PROBE:",retrieved,"/",len(manifest),"retrieved; no AI calls.")

if __name__=="__main__":
    probe()
