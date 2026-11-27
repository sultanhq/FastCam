import ctypes as c
import pathlib, subprocess, tempfile, unittest
from PIL import Image
ROOT=pathlib.Path(__file__).resolve().parents[1]
class JPEG(c.Structure):
    _fields_=[('scan',c.POINTER(c.c_uint8)),('length',c.c_size_t),('tables',c.c_uint8*128),('type',c.c_uint8),('width8',c.c_uint8),('height8',c.c_uint8)]
class JPEGTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); lib=pathlib.Path(cls.tmp.name)/'jpeg.so'
        subprocess.run(['cc','-shared','-fPIC','-Wall','-Wextra','-Werror',str(ROOT/'main/jpeg_rtp.c'),'-o',str(lib)],check=True)
        cls.lib=c.CDLL(str(lib));cls.lib.jpeg_parse.argtypes=[c.c_void_p,c.c_size_t,c.POINTER(JPEG)];cls.lib.jpeg_parse.restype=c.c_bool
        cls.lib.jpeg_packet.argtypes=[c.POINTER(JPEG),c.c_void_p,c.c_size_t,c.POINTER(c.c_size_t),c.POINTER(c.c_uint16),c.c_uint32,c.c_uint32];cls.lib.jpeg_packet.restype=c.c_size_t
        cls.lib.jpeg_header.argtypes=[c.POINTER(JPEG),c.c_void_p,c.c_size_t,c.c_size_t,c.POINTER(c.c_size_t),c.POINTER(c.c_uint16),c.c_uint32,c.c_uint32];cls.lib.jpeg_header.restype=c.c_size_t
    def test_header_equivalence(self):
        # Arrange - a baseline JPEG and two independent packet cursors.
        data=self.fixture();j=JPEG();self.assertTrue(self.lib.jpeg_parse(data,len(data),c.byref(j)))
        a,b=c.c_size_t(0),c.c_size_t(0);sa,sb=c.c_uint16(65535),c.c_uint16(65535)
        full=(c.c_uint8*1400)();header=(c.c_uint8*152)()
        # Act / Assert - header plus original payload matches copying packetizer byte for byte.
        while a.value<j.length:
            before=b.value;n=self.lib.jpeg_packet(c.byref(j),full,len(full),c.byref(a),c.byref(sa),123,456)
            h=self.lib.jpeg_header(c.byref(j),header,len(header),len(full),c.byref(b),c.byref(sb),123,456)
            payload=c.string_at(c.addressof(j.scan.contents)+before,b.value-before)
            self.assertEqual(bytes(header[:h])+payload,bytes(full[:n]));self.assertEqual(a.value,b.value);self.assertEqual(sa.value,sb.value)
    def test_marker_validation(self):
        # Arrange - inject a prohibited restart marker into the entropy scan.
        data=self.fixture();j=JPEG();self.assertTrue(self.lib.jpeg_parse(data,len(data),c.byref(j)))
        scan=c.string_at(j.scan,j.length);at=data.index(scan)
        broken=data[:at]+b'\xff\xd0'+data[at+2:]
        # Act / Assert - strict parser still rejects unsupported markers.
        self.assertFalse(self.lib.jpeg_parse(broken,len(broken),c.byref(JPEG())))
    def fixture(self,sub=2,progressive=False):
        import io
        image=Image.effect_noise((800,600),60).convert('RGB');f=io.BytesIO();image.save(f,format='JPEG',subsampling=sub,progressive=progressive);return f.getvalue()
    def test_packetization(self):
        # Arrange - create a baseline JPEG with standard tables.
        data=self.fixture();j=JPEG();self.assertTrue(self.lib.jpeg_parse(data,len(data),c.byref(j)))
        # Act - packetize with a deliberately small packet budget.
        off=c.c_size_t(0);seq=c.c_uint16(65535);buf=(c.c_uint8*500)();packets=[]
        while off.value<j.length:
            n=self.lib.jpeg_packet(c.byref(j),buf,len(buf),c.byref(off),c.byref(seq),123,456);self.assertGreater(n,0);packets.append(bytes(buf[:n]))
        # Assert - payload, offsets, sequence wrap and marker are correct.
        self.assertEqual((j.type,j.width8,j.height8),(1,100,75));self.assertEqual(packets[0][24:152],bytes(j.tables));self.assertEqual(packets[0][2:4],b'\xff\xff');self.assertEqual(packets[1][2:4],b'\0\0')
        self.assertEqual(b''.join(p[152:] if i==0 else p[20:] for i,p in enumerate(packets)),c.string_at(j.scan,j.length));self.assertTrue(packets[-1][1]&128);self.assertTrue(all(not(p[1]&128) for p in packets[:-1]))
        offset=0
        for i,p in enumerate(packets):
            self.assertEqual(int.from_bytes(p[13:16],'big'),offset);offset+=len(p)-(152 if i==0 else 20)
    def test_type_zero(self):
        # Arrange - a 4:2:2 baseline JPEG.
        data=self.fixture(sub=1);j=JPEG()
        # Act
        ok=self.lib.jpeg_parse(data,len(data),c.byref(j))
        # Assert
        self.assertTrue(ok);self.assertEqual(j.type,0)
    def test_invalid(self):
        # Arrange - malformed, truncated, progressive and 4:4:4 inputs.
        samples=[b'bad',self.fixture()[:-2],self.fixture(progressive=True),self.fixture(sub=0)]
        # Act / Assert - unsupported frames are rejected.
        for data in samples:self.assertFalse(self.lib.jpeg_parse(data,len(data),c.byref(JPEG())))
if __name__=='__main__':unittest.main()
