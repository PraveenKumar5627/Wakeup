import urllib.request
import re

url = 'https://download.geofabrik.de/asia.html'
resp = urllib.request.urlopen(url)
html = resp.read().decode('utf-8')
links = re.findall(r'href="([^"]+)"', html)
print("Asia links:", [l for l in links if 'india' in l.lower() or 'south' in l.lower()][:20])
