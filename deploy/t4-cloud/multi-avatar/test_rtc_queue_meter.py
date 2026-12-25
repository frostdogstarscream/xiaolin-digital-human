import copy
import socket
from struct import pack
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from rtc_queue_meter import Meter,header,instrument,TARGET
from rtc_queue_audit import schedule,account


def packet(stream,n,stamp,first=0x80,kind=0xe6):
    return pack('!BBHII',first,kind,n,stamp,stream)+b'test payload'


def trial():
    m=Meter(101,102,103)
    for i in range(151):
        for stream in (101,102):
            p=packet(stream,i,i*1800)
            m.sent(p,i*20000000)
            if stream!=102 or i not in (0,44,100,147):
                m.received(p,i*20000000+7000)
    return dict(m.report(3100000000),arm='A',before=65536,actual=65536)


class Queue(unittest.TestCase):
    def test_measured_order_separates_controller_and_queue(self):
        original=schedule()
        self.assertEqual([x['slot'] for x in original],[f'Q{i:02}' for i in range(1,17)])
        self.assertEqual({r['arm']for r in original},{'B'})
        self.assertEqual(''.join(x['contrast']for x in original),'ABBA'*4)
        self.assertTrue(all(x['contrast']==x['queue'] for x in original))
        retest=schedule(retest=True)
        self.assertEqual(len(retest),48)
        self.assertTrue(all(x['queue']=='B' and x['contrast']==x['arm']for x in retest))
        self.assertEqual(''.join(x['contrast']for x in retest),'ABBA'*12)

    def test_nonmedia_does_not_enter_counts(self):
        for sample in [b'',b'123',packet(1,2,3,first=22),packet(1,2,3,kind=200),
                       packet(1,2,3,first=0),packet(1,2,3,first=64)]:
            self.assertIsNone(header(sample))
        self.assertEqual(header(packet(1,2,3)),(2,3,1))
        m=Meter(1,2,3)
        with self.assertRaises(ValueError):
            m.sent(packet(4,1,2),0)
        with self.assertRaises(ValueError):
            Meter(1,1,2)

    def test_reordering_duplicate_keys_and_independent_repairs(self):
        m=Meter(1,2,3)
        a=packet(2,65535,2**32-1)
        b=packet(2,0,0)
        c=packet(3,0,0)
        for i,p in enumerate([a,b,b,c]):
            m.sent(p,i*1000)
        for i,p in enumerate([b,c,a,b,c]):
            m.received(p,10000+i*1000)
        data=m.report(30000000)
        self.assertEqual(data['unmatched'],1)
        self.assertEqual(data['total'],4)
        self.assertEqual(data['repair'],[[3,3,1,len(c),1,8]])
        self.assertEqual(data['video'],[[0,0,1,len(a),1,12],[1,2,2,2*len(b),2,11]])
        self.assertEqual(data['audio'],[])

    def test_initial_second_other_and_edge_are_not_conflated(self):
        summary,series=account(trial(),'A')
        self.assertEqual(len(series),302)
        self.assertEqual(summary['audio_submitted'],141)
        self.assertEqual(summary['audio_missing'],0)
        self.assertEqual(summary['video_submitted'],141)
        self.assertEqual(summary['video_missing'],3)
        self.assertEqual(summary['video_tail'],10)
        self.assertTrue(all(summary['video_'+k]==1 for k in ('initial','second','other','tail_missing')))
        self.assertEqual(summary['video_peak_us'],7)
        self.assertFalse(any('ssrc' in entry or 'payload' in entry for entry in series))

    def test_contradictions_disqualify_run(self):
        valid=trial()
        for mutation in [dict(arm='B'),dict(actual=TARGET),dict(total=304),dict(unmatched=1),
                         dict(errors=1),dict(errors=False),dict(audio=[]),dict(duration_us=2000000),
                         dict(before=TARGET),dict(repair=[[0,0,1,20,2,0]])]:
            with self.assertRaises(ValueError):
                account(dict(valid,**mutation),'A')
        for index,wrong in enumerate([9000000,0,0,1,2,4000000]):
            r=copy.deepcopy(valid)
            r['video'][10][index]=wrong
            with self.assertRaises(ValueError):
                account(r,'A')

    def test_exact_socket_setting_and_restoration_on_exception(self):
        send=AsyncMock()
        accept=lambda *_:None
        ice=SimpleNamespace(_send=send)
        transport=SimpleNamespace(transport=ice)
        audio=SimpleNamespace(transport=transport,_ssrc=1)
        video=SimpleNamespace(transport=transport,_ssrc=2,_rtx_ssrc=3)
        proto=SimpleNamespace(datagram_received=accept)

        class Sock:
            value=65536
            def getsockname(self):
                return ('127.0.0.1',60000)
            def getsockopt(self,*args):
                return self.value
            def setsockopt(self,level,field,value):
                if (level,field)!=(socket.SOL_SOCKET,socket.SO_RCVBUF):
                    raise ValueError
                self.value=value

        sock=Sock()
        peer=SimpleNamespace(get_extra_info=lambda _:sock,get_protocol=lambda:proto)
        relay=SimpleNamespace(allocated=True,peer=peer,target=('127.0.0.1',60001))
        with self.assertRaises(RuntimeError):
            with instrument('B',{},relay,audio,video):
                self.assertEqual(sock.value,TARGET)
                self.assertIsNot(ice._send,send)
                self.assertIsNot(proto.datagram_received,accept)
                raise RuntimeError
        self.assertIs(ice._send,send)
        self.assertIs(proto.datagram_received,accept)
        relay.target=('192.0.2.7',60001)
        with self.assertRaises(ValueError):
            with instrument('A',{},relay,audio,video):
                self.fail()
        with instrument('A',{},None,audio,video):
            self.assertIs(ice._send,send)
