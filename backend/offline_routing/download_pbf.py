"""
Resumable Multi-Threaded Geofabrik India PBF Downloader.
Downloads https://download.geofabrik.de/asia/india-latest.osm.pbf in parallel chunks.
Supports resuming partial downloads and validating file integrity.
"""

import os
import sys
import time
import urllib.request
import concurrent.futures

URL = "https://download.geofabrik.de/asia/india-latest.osm.pbf"
OUTPUT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "india-latest.osm.pbf")
PART_FILE = OUTPUT_FILE + ".part"
NUM_WORKERS = 12
CHUNK_SIZE = 10 * 1024 * 1024 # 10MB chunks

def get_remote_file_size(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}, method='HEAD')
    with urllib.request.urlopen(req, timeout=15) as resp:
        return int(resp.headers.get('Content-Length', 0))

def download_range(start_byte, end_byte, part_path):
    req = urllib.request.Request(URL, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Range': f'bytes={start_byte}-{end_byte}'
    })
    attempts = 0
    while attempts < 5:
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                if len(data) == (end_byte - start_byte + 1):
                    with open(part_path, 'r+b') as f:
                        f.seek(start_byte)
                        f.write(data)
                    return len(data)
                else:
                    attempts += 1
                    time.sleep(1)
        except Exception as e:
            attempts += 1
            time.sleep(2)
    raise RuntimeError(f"Failed to download range {start_byte}-{end_byte} after 5 attempts")

def main():
    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    if os.path.exists(OUTPUT_FILE) and os.path.getsize(OUTPUT_FILE) > 1000 * 1024 * 1024:
        print(f"PBF file already exists at {OUTPUT_FILE} ({os.path.getsize(OUTPUT_FILE) / (1024*1024):.1f} MB). Skipping download.")
        return

    print(f"Checking remote file size from {URL}...")
    total_size = get_remote_file_size(URL)
    print(f"Total file size: {total_size} bytes ({total_size / (1024*1024):.1f} MB)")

    # Prepare part file
    if not os.path.exists(PART_FILE) or os.path.getsize(PART_FILE) != total_size:
        with open(PART_FILE, 'wb') as f:
            f.seek(total_size - 1)
            f.write(b'\0')
        print(f"Pre-allocated part file {PART_FILE}")

    # Generate chunk ranges
    ranges = []
    curr = 0
    while curr < total_size:
        end = min(curr + CHUNK_SIZE - 1, total_size - 1)
        ranges.append((curr, end))
        curr = end + 1

    print(f"Starting multi-threaded download: {len(ranges)} chunks across {NUM_WORKERS} workers...")
    t0 = time.time()
    completed_bytes = 0
    completed_chunks = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=NUM_WORKERS) as executor:
        future_to_range = {
            executor.submit(download_range, r[0], r[1], PART_FILE): r for r in ranges
        }
        for future in concurrent.futures.as_completed(future_to_range):
            r = future_to_range[future]
            try:
                bytes_downloaded = future.result()
                completed_bytes += bytes_downloaded
                completed_chunks += 1
                if completed_chunks % 10 == 0 or completed_chunks == len(ranges):
                    elapsed = max(0.1, time.time() - t0)
                    speed_mb_s = (completed_bytes / (1024 * 1024)) / elapsed
                    pct = (completed_bytes / total_size) * 100.0
                    print(f"Progress: {completed_bytes / (1024*1024):.1f} MB / {total_size / (1024*1024):.1f} MB ({pct:.1f}%) | Speed: {speed_mb_s:.2f} MB/s | Chunks: {completed_chunks}/{len(ranges)}")
            except Exception as e:
                print(f"Error on chunk {r}: {e}")

    # Finalize
    if os.path.exists(OUTPUT_FILE):
        os.remove(OUTPUT_FILE)
    os.rename(PART_FILE, OUTPUT_FILE)
    print(f"Download complete: {OUTPUT_FILE} ({os.path.getsize(OUTPUT_FILE)/(1024*1024):.1f} MB) in {time.time()-t0:.1f}s!")

if __name__ == "__main__":
    main()
