import struct
import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from controlled_loss import LossPlan, Packet, parse_packet, rules, MASK

M=1440
BASE=0xfffff000

def pkt(pos,length=M,flags=0x10,ack=0):
    return Packet("192.168.4.85","192.168.4.29",81,54321,
                  (BASE+pos)&MASK,(BASE+ack)&MASK,flags,length)

def ready(scenario):
    plan=LossPlan(scenario,M,2*M)
    plan.receive(pkt(-1,0,0x12),True,0)
    plan.receive(pkt(0),True,0.001)
    plan.receive(pkt(M),True,0.002)
    return plan

def ack(plan,pos,t):
    return plan.receive(pkt(0,0,ack=pos),False,t)

class TestLoss(unittest.TestCase):
    def test_separated_partial_ack(self):
        # Arrange - wraparound and two losses in one observed flight.
        p=ready("separated")
        # Act - original data, first retry, partial ACK, second retry.
        self.assertTrue(p.receive(pkt(2*M),True,.01))
        self.assertFalse(p.receive(pkt(3*M),True,.02))
        self.assertTrue(p.receive(pkt(4*M),True,.03))
        self.assertFalse(p.receive(pkt(5*M),True,.04))
        for i in range(3):ack(p,2*M,.05+i*.001)
        self.assertFalse(p.receive(pkt(2*M),True,.06))
        ack(p,4*M,.07)
        self.assertFalse(p.receive(pkt(4*M),True,.08))
        ack(p,6*M,.09)
        # Assert
        s=p.summary()
        self.assertTrue(s["valid"])
        self.assertTrue(s["same_window"])
        self.assertEqual(s["dropped"],2)
        self.assertEqual(s["recovery_ms"],80)
        self.assertEqual(s["partial_ack_observations"][0]["ack_to_retry_ms"],10)

    def test_retry_loss(self):
        # Arrange
        p=ready("retry-loss")
        # Act / Assert - exactly two drops for same sequence.
        self.assertTrue(p.receive(pkt(2*M),True,.01))
        self.assertTrue(p.receive(pkt(2*M),True,.02))
        self.assertFalse(p.receive(pkt(2*M),True,.03))
        ack(p,3*M,.04)
        self.assertTrue(p.summary()["valid"])
        self.assertEqual(p.summary()["dropped"],2)

    def test_coalesced_is_inconclusive(self):
        # Arrange / Act
        p=ready("adjacent")
        self.assertTrue(p.receive(pkt(2*M),True,.01))
        self.assertFalse(p.receive(pkt(3*M,2*M),True,.02))
        # Assert
        self.assertFalse(p.summary()["valid"])
        self.assertFalse(p.receive(pkt(3*M),True,.03))

    def test_separate_windows_invalid(self):
        # Arrange / Act - second loss only after retry of first.
        p=ready("separated")
        p.receive(pkt(2*M),True,.01)
        p.receive(pkt(2*M),True,.02)
        p.receive(pkt(3*M),True,.03)
        p.receive(pkt(4*M),True,.04)
        p.receive(pkt(4*M),True,.05)
        ack(p,5*M,.06)
        # Assert
        self.assertFalse(p.summary()["valid"])

    def test_no_loss(self):
        # Arrange
        p=ready("none")
        # Act / Assert
        self.assertFalse(p.receive(pkt(2*M),True,.01))
        self.assertTrue(p.summary()["valid"])
        self.assertEqual(p.summary()["dropped"],0)

    def test_parser_header_only(self):
        # Arrange - truncated copy of a full-length IPv4 TCP packet.
        raw=bytearray(40)
        raw[0]=0x45
        struct.pack_into("!H",raw,2,1480)
        raw[9]=6
        raw[12:16]=bytes((192,168,4,85))
        raw[16:20]=bytes((192,168,4,29))
        struct.pack_into("!HHII",raw,20,81,54321,123,456)
        raw[32]=0x50
        raw[33]=0x10
        # Act
        p=parse_packet(raw)
        # Assert
        self.assertEqual((p.sport,p.dport,p.seq,p.ack,p.length),(81,54321,123,456,1440))
        raw[6]=0x20
        with self.assertRaises(ValueError):parse_packet(raw)

    def test_rules_exact_tuple(self):
        # Arrange / Act
        s=rules("fastcam_loss_test","192.168.4.29",54321,"192.168.4.85",23456)
        # Assert - no broad drops or ruleset edits.
        self.assertIn("ip saddr 192.168.4.85 ip daddr 192.168.4.29 tcp sport 81 tcp dport 54321",s)
        self.assertIn("ip saddr 192.168.4.29 ip daddr 192.168.4.85 tcp sport 54321 tcp dport 81",s)
        self.assertEqual(s.count("queue num 23456 bypass"),2)
        self.assertNotIn("flush",s)

if __name__=="__main__":
    unittest.main()
