import urllib.request
import time
import concurrent.futures

url = 'https://download.geofabrik.de/asia/india-latest.osm.pbf'

def download_chunk(start, end):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0',
        'Range': f'bytes={start}-{end}'
    })
    t0 = time.time()
    with urllib.request.urlopen(req) as resp:
        data = resp.read()
    dt = time.time() - t0
    return len(data), dt

# Test 8 parallel 5MB chunks (40MB total)
start_time = time.time()
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
    futures = [ex.submit(download_chunk, i * 5 * 1024 * 1024, (i + 1) * 5 * 1024 * 1024 - 1) for i in range(8)]
    results = [f.result() for f in futures]
total_bytes = sum(r[0] for r in results)
elapsed = time.time() - start_time
speed_mb = (total_bytes / (1024 * 1024)) / elapsed
print(f"Parallel 8-thread download: {total_bytes / (1024*1024):.1f} MB in {elapsed:.2f}s ({speed_mb:.2f} MB/s)!")
