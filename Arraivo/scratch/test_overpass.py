import urllib.request
import urllib.parse
import json
import time

query = """
[out:json][timeout:60];
area["ISO3166-1"="IN"][admin_level=2]->.india;
(
  way["highway"~"^(motorway|trunk|primary)$"](area.india);
);
out tags count;
"""

url = "https://overpass-api.de/api/interpreter"
data = urllib.parse.urlencode({'data': query}).encode('utf-8')
t0 = time.time()
try:
    req = urllib.request.Request(url, data=data, headers={'User-Agent': 'ArraivoRoadGraphBuilder/1.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode('utf-8'))
    print("Overpass query response in", time.time() - t0, "s:", res.get('elements', [])[:5])
except Exception as e:
    print("Overpass error:", e)
