import urllib.request
import time
import concurrent.futures

url = 'https://download.geofabrik.de/asia/india-latest.osm.pbf'

def download_chunk(start, end):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Range': f'bytes={start}-{end}'
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return len(resp.read())

# Test 16 parallel 5MB chunks (80MB total)
start_time = time.time()
with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
    futures = [ex.submit(download_chunk, i * 5 * 1024 * 1024, (i + 1) * 5 * 1024 * 1024 - 1) for i in range(16)]
    results = [f.result() for f in futures]
total_bytes = sum(results)
elapsed = time.time() - start_time
speed_mb = (total_bytes / (1024 * 1024)) / elapsed
print(f"16-thread download: {total_bytes / (1024*1024):.1f} MB in {elapsed:.2f}s ({speed_mb:.2f} MB/s). 1.6GB ETA: {(1636 / speed_mb)/60:.1f} mins")
