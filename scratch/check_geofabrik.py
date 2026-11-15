import urllib.request
import re

url = 'https://download.geofabrik.de/asia/india.html'
resp = urllib.request.urlopen(url)
html = resp.read().decode('utf-8')
links = re.findall(r'href="([^"]+)"', html)
print("Links:", [l for l in links if not l.startswith('http') and not l.startswith('/')][:30])
