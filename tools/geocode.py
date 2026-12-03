"""One-off helper: geocode area names with OSM Nominatim (1 req/s). Output -> geo_raw.json"""
import json,time,urllib.request,urllib.parse,sys
qs=json.load(open(sys.argv[1]))
out={}
for key,q in qs.items():
    url='https://nominatim.openstreetmap.org/search?'+urllib.parse.urlencode({'q':q,'format':'jsonv2','limit':3,'countrycodes':'my'})
    req=urllib.request.Request(url,headers={'User-Agent':'klsel-housing-dashboard/0.1 (personal research)'})
    try: res=json.load(urllib.request.urlopen(req,timeout=30))
    except Exception as e: res=[{'error':str(e)}]
    out[key]={'q':q,'res':[{k:r.get(k) for k in('display_name','lat','lon','type','addresstype')} for r in res]}
    print(key,'|',q,'->',(res[0].get('lat'),res[0].get('lon'),(res[0].get('display_name') or '')[:90]) if res else None,flush=True)
    time.sleep(1.1)
json.dump(out,open(sys.argv[2],'w'),indent=1)
