"""Offline checks for scripts/backfill_quarterly_results.py (no network, no database). Run: python verify_quarterly_results.py"""
import sys
from datetime import date
from scripts.backfill_quarterly_results import filings_from_lists, parse_xbrl, quarter_start

fails = []
def check(name, ok):
    print(("[PASS] " if ok else "[FAIL] ") + name)
    if not ok:
        fails.append(name)

NEW = b"""<?xml version="1.0"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:f="http://x/fin" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
<xbrli:context id="Q"><xbrli:entity><xbrli:identifier scheme="s">A</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="Y"><xbrli:entity><xbrli:identifier scheme="s">A</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="QS"><xbrli:entity><xbrli:identifier scheme="s">A</xbrli:identifier><xbrli:segment><xbrldi:explicitMember dimension="d">m</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
<f:RevenueFromOperations contextRef="QS">1</f:RevenueFromOperations>
<f:RevenueFromOperations contextRef="Y">5746773000</f:RevenueFromOperations>
<f:RevenueFromOperations contextRef="Q">2742253000</f:RevenueFromOperations>
<f:ProfitLossForPeriod contextRef="Q">210689000</f:ProfitLossForPeriod>
<f:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations contextRef="Q">3.17</f:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations>
</xbrli:xbrl>"""
n, st = parse_xbrl(NEW, date(2026, 7, 1), date(2026, 9, 30))
check("new layout: the quarter's numbers, not year-to-date and not a dimension", st == "ok" and n == {"revenue": 2742253000.0, "profit": 210689000.0, "eps_basic": 3.17})

OLD = b"""<?xml version="1.0"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:f="http://x/fin" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
<xbrli:context id="OneOperatingExpenses01D"><xbrli:entity><xbrli:identifier scheme="s">A</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2022-01-01</xbrli:startDate><xbrli:endDate>2022-03-31</xbrli:endDate></xbrli:period><xbrli:scenario><xbrldi:explicitMember dimension="d">m</xbrldi:explicitMember></xbrli:scenario></xbrli:context>
<f:RevenueFromOperations contextRef="OneD">1779227000.00</f:RevenueFromOperations>
<f:RevenueFromOperations contextRef="FourD">6314697000.00</f:RevenueFromOperations>
<f:ProfitLossForPeriod contextRef="OneD">173166000.00</f:ProfitLossForPeriod>
</xbrli:xbrl>"""
n, st = parse_xbrl(OLD, date(2022, 1, 1), date(2022, 3, 31))
check("old layout: undefined OneD is the quarter (FourD, the full year, is not used)", st == "ok" and n == {"revenue": 1779227000.0, "profit": 173166000.0})

BANK = NEW.replace(b"RevenueFromOperations", b"InterestEarned").replace(b"ProfitLossForPeriod", b"ProfitLossForThePeriod").replace(
    b"BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", b"BasicEarningsPerShareAfterExtraordinaryItems")
n, st = parse_xbrl(BANK, date(2026, 7, 1), date(2026, 9, 30))
check("bank layout: interest earned as sales, profit and EPS", st == "ok" and n == {"revenue": 2742253000.0, "profit": 210689000.0, "eps_basic": 3.17})
check("a file declaring entities is refused", parse_xbrl(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>', date(2026, 7, 1), date(2026, 9, 30))[1] == "failed")
check("broken XML is a failure, not a crash", parse_xbrl(b"<x><y></x>", date(2026, 7, 1), date(2026, 9, 30))[1] == "failed")
check("quarter start from quarter end", quarter_start(date(2026, 9, 30)) == date(2026, 7, 1) and quarter_start(date(2026, 3, 31)) == date(2026, 1, 1) and quarter_start(date(2025, 12, 31)) == date(2025, 10, 1))

old_rows = [{"xbrl": "https://a/x1.xml", "period": "Quarterly", "fromDate": "01-Oct-2024", "toDate": "31-Dec-2024", "consolidated": "Non-Consolidated", "broadCastDate": "07-Feb-2025 17:59:19", "audited": "Un-Audited"},
            {"xbrl": "-", "period": "Quarterly", "fromDate": "01-Oct-2014", "toDate": "31-Dec-2014", "consolidated": "Consolidated", "broadCastDate": "07-Feb-2015 17:59:19"}]
new_rows = [{"xbrl": "https://a/x2.xml", "type": "Integrated Filing- Financials", "qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "02-Nov-2026 17:01:19", "audited": "Un-Audited"}]
old_rows.append({"xbrl": "https://a/x3.xml", "period": "Quarterly", "fromDate": None, "toDate": "31-Dec-2023", "broadCastDate": "07-Feb-2024 17:59:19"})
f = filings_from_lists("A", old_rows, new_rows)
g = filings_from_lists("B", [{"xbrl": "https://a/x4.xml", "period": "Quarterly", "fromDate": "01-Oct-2023", "toDate": "31-Dec-2023", "broadCastDate": None, "exchdisstime": "07-Feb-2024 18:00:01"}], [])
check("a missing public time falls back to the exchange display time", len(g) == 1 and g[0]["filed_at"].isoformat() == "2024-02-07T18:00:01+05:30")
check("both lists read; a filing without an XBRL file is skipped", [x["source_url"] for x in f] == ["https://a/x1.xml", "https://a/x2.xml"])
check("statement, period and the public time (IST) are kept", f[0]["statement"] == "standalone" and f[1]["statement"] == "consolidated"
      and f[1]["period_start"] == date(2026, 7, 1) and f[0]["filed_at"].isoformat() == "2025-02-07T17:59:19+05:30")
print("ALL CHECKS PASSED" if not fails else f"{len(fails)} CHECK(S) FAILED: {fails}")
sys.exit(1 if fails else 0)
