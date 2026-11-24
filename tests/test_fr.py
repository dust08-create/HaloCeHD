"""Flight recorder PC envelope, rotation, viewer and console-down soak integration."""
import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from fr_log import Recorder, records, SIZES
import fr_view
try: import soak          # the external soak tool lives in the local-only ops repo
except ImportError: soak=None


def packet(kind='H',seq=1,presents=1,extra=None):
    prefix=b'HTLMR\x01'+kind.encode()+b'\0'
    words=[seq,presents,123,456,0,0,0,0x1234,1,2]+list(range(16))
    body=struct.pack('<26I',*words)
    n=(SIZES[ord(kind)]-112)//4
    return prefix+body+struct.pack('<%dI'%n,*(extra or [0]*n))


class FlightRecorderTests(unittest.TestCase):
    def test_append_restart_rotate_partial_tail(self):
        with tempfile.TemporaryDirectory() as d:
            r=Recorder(d,limit=320)
            self.assertFalse(r.append(b'HTLMR'))
            for i in range(5):r.append(packet(seq=i),ns=1_800_000_000_000_000_000+i)
            r.close()
            paths=sorted(Path(d).glob('*.bin'))
            self.assertEqual(len(paths),3)
            self.assertTrue(all(p.stat().st_size<=320 for p in paths))
            r=Recorder(d,limit=320);r.append(packet(seq=5),ns=1_800_000_000_000_000_005);r.close()
            with paths[-1].open('ab') as f:f.write(b'partial')
            self.assertEqual(len(list(records(paths))),6)

    def test_view_order_gpu_asserts_and_deltas(self):
        with tempfile.TemporaryDirectory() as d:
            r=Recorder(d)
            for i in range(3):r.append(packet(seq=i,extra=[i,2,3,0,4,5,6,0,0]),ns=int((1800000000+i*.1)*1e9))
            r.append(packet('D',seq=3,extra=[1]),ns=1800000001000000000)
            r.append(packet('A',seq=4,extra=[1,2,3]),ns=1800000001100000000)
            x=[1,1,2,3,0]+[36,32768,1000,1,2,3,4,5,6]+list(range(24))+[0]*8
            r.append(packet('L',seq=5,extra=x),ns=1800000001200000000)
            x[7]=900;x[1]=2
            r.append(packet('L',seq=6,extra=x),ns=1800000001300000000);r.close()
            last=fr_view.report('last',[d])
            self.assertIn('frames stopped first',last)
            self.assertIn('GPU GET',last)
            self.assertIn('ASSERT id=00000001 address=00000002 value=00000003',fr_view.report('asserts',[d]))
            loads=fr_view.report('loads',[d]);self.assertIn('delta',loads);self.assertIn('-100',loads)

    def test_no_data(self):
        with tempfile.TemporaryDirectory() as d:self.assertIn('No flight-recorder data',fr_view.report('last',[d]))

    @unittest.skipIf(soak is None,'the external soak tool not in this tree (ops repo)')
    def test_soak_down_appends_both_reports_and_stops(self):
        with tempfile.TemporaryDirectory() as d,patch.object(soak.hw,'MOD',d),patch.object(soak.fr_view,'report',side_effect=lambda c:'evidence '+c+'\n') as view:
            args=soak.parser().parse_args(['--task','053-test','--arms','off,on'])
            r=soak.Runner(args)
            with patch.object(r,'cycle',side_effect=soak.hw.ConsoleDown('test')):
                self.assertEqual(r.run(),3)
            self.assertEqual([c.args[0] for c in view.call_args_list],['last','loads'])
            md=(r.root/'').read_text()
            self.assertIn('CONSOLE DOWN',md);self.assertIn('evidence last',md);self.assertIn('evidence loads',md)
            self.assertEqual(len(r.rows),1)


if __name__=='__main__':unittest.main()
