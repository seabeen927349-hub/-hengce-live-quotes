"""Offline regressions: official session dates; never fetch vendor prices."""
import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from scripts import hengce_overseas_sox_vix_premarket_v1 as producer
from scripts import hengce_hba_daily_surveillance as consumer


def date(s):return dt.date.fromisoformat(s)


class HolidaySessions(unittest.TestCase):
    def setUp(self):
        self.stamp=dt.datetime.fromisoformat("2026-12-28T08:00:00+08:00")
        self.s={date("2026-12-22"):100, date("2026-12-23"):101,date("2026-12-24"):102}
        self.v={date("2026-12-22"):19, date("2026-12-23"):20,date("2026-12-24"):21}
        self.args=(self.stamp,"2026-12-24")

    def packet(self, s=None,v=None):
        return producer.build(*self.args,self.s if s is None else s,self.v if v is None else v,b"sox",b"vix",producer.SOX_URL)
    
    def observation(self,s=None,v=None):
        return producer.source_observation(*self.args,self.s if s is None else s,self.v if v is None else v,
                                           b"sox",b"vix",producer.SOX_URL)

    def test_calendar(self):
        for day,expected in (("2026-12-28","2026-12-24"),("2027-01-04","2026-12-31"),
                             ("2027-01-05","2027-01-04"),("2026-12-21","2026-12-18"),
                             ("2026-11-27","2026-11-25"),("2025-01-10","2025-01-08")):
            self.assertEqual(producer.previous_us_session(date(day)),date(expected))

    def test_december_28_packet_and_january_4(self):
        self.assertEqual(self.packet()["latest_us_session"],"2026-12-24")
        self.assertEqual(self.packet()["base_us_session"],"2026-12-23")
        st=dt.datetime.fromisoformat("2027-01-04T08:00:00+08:00")
        rows={date("2026-12-30"):100,date("2026-12-31"):101}
        p=producer.build(st,"2026-12-31",rows,rows,b"s",b"v",producer.SOX_URL)
        self.assertEqual(p["latest_us_session"],"2026-12-31")

    def test_missing_latest_blocks(self):
        stale=dict(self.s);stale.pop(date("2026-12-24"))
        with self.assertRaisesRegex(ValueError,"LATEST_US_SOURCE_SESSION_MISMATCH"):
            self.packet(stale,self.v)
        with self.assertRaisesRegex(ValueError,"LATEST_EXPECTED_US_EOD_NOT_VERIFIED"):
            self.packet(stale,stale)

    def test_missing_previous_blocks(self):
        missing=dict(self.s);missing.pop(date("2026-12-23"))
        with self.assertRaisesRegex(ValueError,"PREVIOUS_EXPECTED_US_EOD_NOT_VERIFIED"):
            self.packet(missing,self.v)
        self.assertEqual(self.observation(missing,self.v)["composite_readiness"],"BLOCKED_PENDING_ALIGNED_US_EOD")

    def test_holiday_row_never_used(self):
        rows=dict(self.s);rows[date("2026-12-25")]=999
        self.assertEqual(self.packet(rows,rows)["latest_us_session"],"2026-12-24")

    def test_continuous_clock_conservative(self):
        for stamp,answer in (("2026-12-25T08:00:00+08:00","2026-12-24"),
                             ("2026-12-26T08:00:00+08:00","2026-12-24"),
                             ("2026-12-25T01:59:59+08:00","2026-12-23"),
                             ("2027-01-02T08:00:00+08:00","2026-12-31")):
            self.assertEqual(producer.last_completed_us_weekday(dt.datetime.fromisoformat(stamp)).isoformat(),answer)
        with self.assertRaisesRegex(ValueError,"US_CALENDAR_YEAR_UNVERIFIED"):
            producer.previous_us_session(date("2028-01-03"))

    def test_consumer_requires_exact_sessions(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);d=root/"overseas_premarket";d.mkdir()
            packet=self.packet();obs=self.observation()
            (d/"latest.json").write_text(json.dumps(packet))
            (d/"source_status_latest.json").write_text(json.dumps(obs))
            self.assertEqual(consumer.env(root,"2026-12-28")["status"],"已核對")
            self.assertEqual(consumer.individual_overseas_sources(root,"2026-12-28")["expected_us_session"],"2026-12-24")
            # Even an internally rehashed stale packet does not pass.
            packet["latest_us_session"]="2026-12-23"
            for key in ("sox","vix"):packet["sources"][key]["latest_us_session"]="2026-12-23"
            packet.pop("packet_sha256");packet["packet_sha256"]=producer.canonical(packet)
            (d/"latest.json").write_text(json.dumps(packet))
            self.assertNotEqual(consumer.env(root,"2026-12-28")["status"],"已核對")
            obs["expected_us_session"]="2026-12-25"
            obs.pop("source_observation_sha256");obs["source_observation_sha256"]=producer.canonical(obs)
            (d/"source_status_latest.json").write_text(json.dumps(obs))
            self.assertIsNone(consumer.individual_overseas_sources(root,"2026-12-28"))

if __name__=="__main__":unittest.main()
