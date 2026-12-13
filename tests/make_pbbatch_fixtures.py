from pathlib import Path
import struct
import sys


out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
xmp = b'<?xpacket begin=""?><rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/"><xmp:Rating>0</xmp:Rating></rdf:Description>'
exif = b'Exif\0\0' + struct.pack('<2sHIHHHIII', b'II', 42, 8, 1, 0x0112, 3, 1, 1, 0)
segment = b'http://ns.adobe.com/xap/1.0/\0' + xmp
jpeg = (b'\xff\xd8\xff\xe1' + struct.pack('>H', len(exif) + 2) + exif +
        b'\xff\xe1' + struct.pack('>H', len(segment) + 2) + segment +
        b'\xff\xda\0\x08\x01\x01\0\0\x3f\0\xff\xd9')
rw2 = struct.pack('<2sHIHHHIII', b'II', 0x55, 8, 1, 0x02bc, 7, len(xmp), 26, 0) + xmp
(out / 'jpeg.hdr').write_bytes(jpeg.ljust(65536, b'\0'))
(out / 'raw.hdr').write_bytes(rw2.ljust(8192, b'\0'))
