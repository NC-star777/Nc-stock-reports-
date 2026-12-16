import os
import sys
import time
from datetime import datetime, timezone
import requests
import yfinance as yf

SEC_HEADERS = {
    "User-Agent": "StockReportBuilder/1.0 (nolan_chaves@icloud.com)",
    "Accept-Encoding": "gzip, deflate",
}

# Adjust these sanity-check ranges to fit your screening style
THRESHOLDS = {
    "pe_min": 0.0,
    "pe_max": 150.0,
    "ps_max": 50.0,
    "pb_min": 0.0,
    "pb_max": 40.0,
    "ev_ebitda_min": 0.0,
    "ev_ebitda_max": 75.0,
    "beta_min": -1.0,
    "beta_max": 4.0,
    "margin_min": -1.0,
    "margin_max": 0.95,
    "roe_min": -1.0,
    "roe_max": 1.5,
    "roa_min": -0.75,
    "roa_max": 0.75,
    "current_ratio_max": 20.0,
    "de_ratio_max": 5.0,
    "div_yield_max": 0.15,
    "payout_max": 1.25,
}


def is_valid_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and val == val


def checked_metric(
    label: str,
    raw_val,
    formatter,
    flags: list[str],
    min_val: float | None = None,
    max_val: float | None = None,
    allow_zero: bool = True,
) -> str:
    """Return formatted value if reasonable, or '' and record a flag if suspicious/missing."""
    if not is_valid_number(raw_val):
        flags.append(f"**{label}:** Left blank — missing or non-numeric source value.")
        return ""

    if not allow_zero and raw_val == 0:
        flags.append(f"**{label}:** Left blank — value is zero.")
        return ""

    if min_val is not None and raw_val < min_val:
        flags.append(
            f"**{label}:** Left blank — raw value ({raw_val:.4g}) is below sanity floor ({min_val})."
        )
        return ""

    if max_val is not None and raw_val > max_val:
        flags.append(
            f"**{label}:** Left blank — raw value ({raw_val:.4g}) is above sanity ceiling ({max_val})."
        )
        return ""

    return formatter(raw_val)


def fmt_currency(val, decimals=2) -> str:
    if abs(val) >= 1_000_000_000:
        return f"${val / 1_000_000_000:.{decimals}f}B"
    if abs(val) >= 1_000_000:
        return f"${val / 1_000_000:.{decimals}f}M"
    return f"${val:,.{decimals}f}"


def fmt_pct(val, decimals=2) -> str:
    return f"{val * 100:.{decimals}f}%"


def fmt_num(val, decimals=2) -> str:
    return f"{val:,.{decimals}f}"


def fmt_mult(val, decimals=2) -> str:
    return f"{val:,.{decimals}f}x"


def get_cik_for_ticker(ticker: str) -> str | None:
    url = "https://www.sec.gov/files/company_tickers.json"
    resp = requests.get(url, headers=SEC_HEADERS, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    target = ticker.strip().upper()
    for entry in data.values():
        if entry.get("ticker", "").upper() == target:
            return str(entry["cik_str"]).zfill(10)
    return None


def latest_sec_annual_fact(company_facts: dict, tags: list[str], label: str, flags: list[str]) -> str:
    us_gaap = company_facts.get("facts", {}).get("us-gaap", {})
    for tag in tags:
        concept = us_gaap.get(tag)
        if not concept:
            continue
        usd_items = concept.get("units", {}).get("USD", [])
        annual_10k = [
            item for item in usd_items
            if item.get("form") == "10-K" and item.get("fp") == "FY"
        ]
        if annual_10k:
            annual_10k.sort(key=lambda x: (x.get("end", ""), x.get("filed", "")))
            latest = annual_10k[-1]
            val = latest.get("val")
            end = latest.get("end", "N/A")
            if not is_valid_number(val) or val == 0:
                flags.append(f"**SEC {label}:** Left blank — missing or zero 10-K value ({tag}).")
                return ""
            return f"{fmt_currency(val)} (FY ended {end})"

    flags.append(f"**SEC {label}:** Left blank — no matching 10-K XBRL tag found.")
    return ""


def build_report(ticker_symbol: str) -> str:
    symbol = ticker_symbol.strip().upper()
    snapshot_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    flags: list[str] = []

    t = yf.Ticker(symbol)
    info = t.info or {}

    sec_revenue = sec_net_income = sec_ocf = sec_capex = ""
    cik = None
    try:
        cik = get_cik_for_ticker(symbol)
        if cik:
            time.sleep(0.15)
            facts_url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
            facts_resp = requests.get(facts_url, headers=SEC_HEADERS, timeout=20)
            if facts_resp.ok:
                facts_json = facts_resp.json()
                sec_revenue = latest_sec_annual_fact(
                    facts_json,
                    ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
                    "Revenue",
                    flags,
                )
                sec_net_income = latest_sec_annual_fact(
                    facts_json, ["NetIncomeLoss"], "Net Income", flags
                )
                sec_ocf = latest_sec_annual_fact(
                    facts_json, ["NetCashProvidedByUsedInOperatingActivities"], "Operating Cash Flow", flags
                )
                sec_capex = latest_sec_annual_fact(
                    facts_json, ["PaymentsToAcquirePropertyPlantAndEquipment"], "CapEx", flags
                )
            else:
                flags.append(f"**SEC CompanyFacts:** Left blank — HTTP {facts_resp.status_code} from SEC API.")
        else:
            flags.append("**SEC CIK:** Not found in SEC ticker table (may be non-US or unlisted).")
    except Exception as exc:
        flags.append(f"**SEC Fetch Error:** Left blank — {exc}")

    company_name = info.get("longName") or info.get("shortName") or symbol
    sector = info.get("sector") or ""
    industry = info.get("industry") or ""
    exchange = info.get("exchange") or ""

    price_raw = info.get("currentPrice") if info.get("currentPrice") is not None else info.get("regularMarketPrice")
    low_52_raw = info.get("fiftyTwoWeekLow")
    high_52_raw = info.get("fiftyTwoWeekHigh")

    price_str = checked_metric("Current Price", price_raw, fmt_currency, flags, min_val=0.0001)
    low_52_str = checked_metric("52-Week Low", low_52_raw, fmt_currency, flags, min_val=0.0001)
    high_52_str = checked_metric("52-Week High", high_52_raw, fmt_currency, flags, min_val=0.0001)
    range_52_str = f"{low_52_str} – {high_52_str}" if (low_52_str and high_52_str) else ""

    mkt_cap_str = checked_metric("Market Cap", info.get("marketCap"), fmt_currency, flags, min_val=1)
    ev_str = checked_metric("Enterprise Value", info.get("enterpriseValue"), fmt_currency, flags, min_val=1)
    shares_str = checked_metric("Shares Outstanding", info.get("sharesOutstanding"), lambda v: fmt_num(v, 0), flags, min_val=1)
    float_str = checked_metric("Public Float", info.get("floatShares"), lambda v: fmt_num(v, 0), flags, min_val=1)
    vol_str = checked_metric("Average Daily Volume", info.get("averageVolume"), lambda v: fmt_num(v, 0), flags, min_val=0)
    beta_str = checked_metric(
        "Beta", info.get("beta"), fmt_num, flags, min_val=THRESHOLDS["beta_min"], max_val=THRESHOLDS["beta_max"]
    )

    pe_ttm_str = checked_metric(
        "Trailing P/E (TTM)", info.get("trailingPE"), fmt_mult, flags,
        min_val=THRESHOLDS["pe_min"], max_val=THRESHOLDS["pe_max"], allow_zero=False
    )
    pe_fwd_str = checked_metric(
        "Forward P/E", info.get("forwardPE"), fmt_mult, flags,
        min_val=THRESHOLDS["pe_min"], max_val=THRESHOLDS["pe_max"], allow_zero=False
    )
    peg_str = checked_metric(
        "PEG Ratio", info.get("pegRatio"), fmt_num, flags, min_val=0.0, max_val=20.0, allow_zero=False
    )
    ps_str = checked_metric(
        "Price / Sales (TTM)", info.get("priceToSalesTrailing12Months"), fmt_mult, flags,
        min_val=0.0, max_val=THRESHOLDS["ps_max"], allow_zero=False
    )
    pb_str = checked_metric(
        "Price / Book", info.get("priceToBook"), fmt_mult, flags,
        min_val=THRESHOLDS["pb_min"], max_val=THRESHOLDS["pb_max"], allow_zero=False
    )
    ev_ebitda_str = checked_metric(
        "EV / EBITDA", info.get("enterpriseToEbitda"), fmt_mult, flags,
        min_val=THRESHOLDS["ev_ebitda_min"], max_val=THRESHOLDS["ev_ebitda_max"], allow_zero=False
    )

    gross_margin_str = checked_metric(
        "Gross Margin", info.get("grossMargins"), fmt_pct, flags,
        min_val=THRESHOLDS["margin_min"], max_val=THRESHOLDS["margin_max"]
    )
    op_margin_str = checked_metric(
        "Operating Margin", info.get("operatingMargins"), fmt_pct, flags,
        min_val=THRESHOLDS["margin_min"], max_val=THRESHOLDS["margin_max"]
    )
    profit_margin_str = checked_metric(
        "Net Profit Margin", info.get("profitMargins"), fmt_pct, flags,
        min_val=THRESHOLDS["margin_min"], max_val=THRESHOLDS["margin_max"]
    )
    roe_str = checked_metric(
        "ROE", info.get("returnOnEquity"), fmt_pct, flags,
        min_val=THRESHOLDS["roe_min"], max_val=THRESHOLDS["roe_max"]
    )
    roa_str = checked_metric(
        "ROA", info.get("returnOnAssets"), fmt_pct, flags,
        min_val=THRESHOLDS["roa_min"], max_val=THRESHOLDS["roa_max"]
    )

    cash_str = checked_metric("Total Cash", info.get("totalCash"), fmt_currency, flags, min_val=0)
    debt_str = checked_metric("Total Debt", info.get("totalDebt"), fmt_currency, flags, min_val=0)
    curr_ratio_str = checked_metric(
        "Current Ratio", info.get("currentRatio"), fmt_num, flags,
        min_val=0.0, max_val=THRESHOLDS["current_ratio_max"], allow_zero=False
    )

    de_raw = info.get("debtToEquity")
    de_ratio_val = (de_raw / 100.0) if is_valid_number(de_raw) else None
    de_str = checked_metric(
        "Debt-to-Equity", de_ratio_val, fmt_mult, flags,
        min_val=0.0, max_val=THRESHOLDS["de_ratio_max"]
    )

    div_rate_str = checked_metric("Annual Dividend / Share", info.get("dividendRate"), fmt_currency, flags, min_val=0)
    div_yield_str = checked_metric(
        "Dividend Yield", info.get("dividendYield"), fmt_pct, flags,
        min_val=0.0, max_val=THRESHOLDS["div_yield_max"]
    )
    payout_str = checked_metric(
        "Payout Ratio", info.get("payoutRatio"), fmt_pct, flags,
        min_val=0.0, max_val=THRESHOLDS["payout_max"]
    )
    insider_str = checked_metric("Insider Ownership", info.get("heldPercentInsiders"), fmt_pct, flags, min_val=0.0, max_val=1.0)
    inst_str = checked_metric("Institutional Ownership", info.get("heldPercentInstitutions"), fmt_pct, flags, min_val=0.0, max_val=1.0)

    flag_section = [
        "## Flagged Numbers to Manually Check (Left Blank)",
        *(f"- {item}" for item in flags) if flags else ["- None — all checked metrics fell inside normal sanity ranges."],
        "",
    ]

    lines = [
        f"# Stock Fact Sheet: {company_name} ({symbol})",
        f"**Snapshot Time:** {snapshot_time} | **Exchange:** {exchange} | **Sector:** {sector} | **Industry:** {industry}",
        f"**SEC CIK:** {cik or ''} | **Sources:** Yahoo Finance (`yfinance`) & SEC EDGAR XBRL API",
        "",
        *flag_section,
        "## 1. Market & Trading Facts",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Current Price | {price_str} |",
        f"| 52-Week Range | {range_52_str} |",
        f"| Market Capitalization | {mkt_cap_str} |",
        f"| Enterprise Value | {ev_str} |",
        f"| Shares Outstanding | {shares_str} |",
        f"| Public Float Shares | {float_str} |",
        f"| Average Daily Volume | {vol_str} |",
        f"| Beta | {beta_str} |",
        "",
        "## 2. Valuation Multiples",
        "| Multiple | Value |",
        "| --- | --- |",
        f"| Trailing P/E (TTM) | {pe_ttm_str} |",
        f"| Forward P/E | {pe_fwd_str} |",
        f"| PEG Ratio | {peg_str} |",
        f"| Price / Sales (TTM) | {ps_str} |",
        f"| Price / Book | {pb_str} |",
        f"| EV / EBITDA | {ev_ebitda_str} |",
        "",
        "## 3. Profitability, Balance Sheet & Shareholder Returns",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Gross Margin | {gross_margin_str} |",
        f"| Operating Margin | {op_margin_str} |",
        f"| Net Profit Margin | {profit_margin_str} |",
        f"| Return on Equity (ROE) | {roe_str} |",
        f"| Return on Assets (ROA) | {roa_str} |",
        f"| Total Cash & Short-Term Inv. | {cash_str} |",
        f"| Total Debt | {debt_str} |",
        f"| Current Ratio | {curr_ratio_str} |",
        f"| Debt-to-Equity | {de_str} |",
        f"| Annual Dividend / Share | {div_rate_str} |",
        f"| Dividend Yield | {div_yield_str} |",
        f"| Payout Ratio | {payout_str} |",
        f"| Insider Ownership | {insider_str} |",
        f"| Institutional Ownership | {inst_str} |",
        "",
        "## 4. Latest Audited 10-K Facts (SEC EDGAR XBRL)",
        "| Filing Line Item | Latest 10-K Value |",
        "| --- | --- |",
        f"| Revenue | {sec_revenue} |",
        f"| Net Income / (Loss) | {sec_net_income} |",
        f"| Operating Cash Flow | {sec_ocf} |",
        f"| Capital Expenditures (CapEx) | {sec_capex} |",
        "",
        "## 5. Analyst Notes & Thesis",
        "- **Thesis / Key Takeaway:** ",
        "- **Catalysts:** ",
        "- **Risks:** ",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    ticker_arg = os.environ.get("TICKER") or (sys.argv[1] if len(sys.argv) > 1 else "")
    if not ticker_arg.strip():
        print("Provide a ticker via TICKER env var or command line (e.g. python stock_fact_sheet.py AAPL)")
        sys.exit(1)

    report_md = build_report(ticker_arg)
    filename = f"{ticker_arg.strip().upper()}_fact_sheet.md"
    with open(filename, "w", encoding="utf-8") as f:
        f.write(report_md)

    print(report_md)
    print(f"\nSaved to {filename}")
