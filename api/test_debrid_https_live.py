"""Optional public HTTPS smoke test; does not contact a Debrid account."""
import io
import urllib.request
import debrid_transfer

url='https://example.com/'
with urllib.request.urlopen(url,timeout=15) as response:
    expected=response.read(100_000)
output=io.BytesIO()
size=debrid_transfer.download(url,output,len(expected),timeout=15)
assert output.getvalue()==expected
print('PASS: public HTTPS, pinned DNS, matching bytes:',size)
