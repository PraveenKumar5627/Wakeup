import urllib.request
import time

url = 'https://download.geofabrik.de/asia/india-latest.osm.pbf'
start = time.time()
req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
with urllib.request.urlopen(req) as resp:
    chunk = resp.read(10 * 1024 * 1024) # 10MB
elapsed = time.time() - start
speed_mb_s = (len(chunk) / (1024*1024)) / elapsed
print(f"Downloaded 10MB in {elapsed:.2f}s ({speed_mb_s:.2f} MB/s). Full 1.6GB would take {1636 / speed_mb_s:.1f}s (~{(1636 / speed_mb_s)/60:.1f} minutes)")
