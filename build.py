"""明日當沖清單：抓官方開放資料 -> 篩選標記 -> 產生 index.html（只用標準函式庫）"""
import json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
T, P = "https://openapi.twse.com.tw/v1", "https://www.tpex.org.tw/openapi/v1"
SRC = {
    "t_day": T + "/exchangeReport/STOCK_DAY_ALL", "t_dt": T + "/exchangeReport/TWTB4U",
    "t_pre": T + "/exchangeReport/TWTBAU1", "t_pun": T + "/announcement/punish",
    "t_nt": T + "/announcement/notetrans", "t_hol": T + "/holidaySchedule/holidaySchedule",
    "p_day": P + "/tpex_mainboard_quotes", "p_dt": P + "/tpex_securities",
    "p_pre": P + "/tpex_intraday_trading_pre", "p_pun": P + "/tpex_disposal_information",
    "p_nt": P + "/tpex_trading_warning_note",
}
MUST_HAVE = {"t_day": 800, "t_dt": 800, "p_day": 600, "p_dt": 500, "t_hol": 5}  # 少於此筆數視為抓壞


def fetch(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8-sig"))
        except Exception:
            if i == 2:
                raise
            time.sleep(3)


def roc(s):
    """1151223 / 115/12/23 / 20261223 -> date"""
    d = re.sub(r"\D", "", s or "")
    if len(d) == 7:
        return date(int(d[:3]) + 1911, int(d[3:5]), int(d[5:]))
    if len(d) == 8:
        return date(int(d[:4]), int(d[4:6]), int(d[6:]))
    return None


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def is_stock(code):
    return bool(re.fullmatch(r"[1-9]\d{3}", code))  # 只留普通股，排除 ETF、權證、可轉債


def next_trading_day(d, closed):
    d += timedelta(days=1)
    while d.weekday() >= 5 or d in closed:
        d += timedelta(days=1)
    return d


def main():
    with ThreadPoolExecutor(6) as ex:
        raw = dict(zip(SRC, ex.map(fetch, SRC.values())))
    for k, n in MUST_HAVE.items():
        if len(raw[k]) < n:
            sys.exit(f"資料不完整：{k} 只有 {len(raw[k])} 筆，不更新網頁")

    # 休市日：排除「開始交易／最後交易」這種其實有開市的說明列
    closed = {roc(r["Date"]) for r in raw["t_hol"]
              if not re.search("開始交易|最後交易", r.get("Name", "") + r.get("Description", ""))}
    # 官方休市表年底會提早換成隔年版，所以把看過的休市日累積存檔
    hol = HERE / "holidays.json"
    if hol.exists():
        closed |= {date.fromisoformat(x) for x in json.loads(hol.read_text(encoding="utf-8"))}
    hol.write_text(json.dumps(sorted(x.isoformat() for x in closed)), encoding="utf-8")
    quote = {"上市": max(roc(r["Date"]) for r in raw["t_day"]), "上櫃": max(roc(r["Date"]) for r in raw["p_day"])}
    target = next_trading_day(max(quote.values()), closed)

    punish = {}
    for r in raw["t_pun"]:
        punish.setdefault(r["Code"], []).append(re.split("[～~]", r["DispositionPeriod"]))
    for r in raw["p_pun"]:
        punish.setdefault(r["SecuritiesCompanyCode"], []).append(re.split("[～~]", r["DispositionPeriod"]))

    nosell = {}
    for r in raw["t_dt"]:
        if r["Suspension"].strip():
            nosell[r["Code"]] = "目前暫停先賣後買"
    for r in raw["p_dt"]:
        if r["暫停現股賣出後現款買進當沖註記"].strip():
            nosell[r["證券代號"]] = "目前暫停先賣後買"
    for r in raw["t_pre"]:
        if roc(r["StartDate"]) <= target <= roc(r["EndDate"]):
            nosell[r["Code"]] = "暫停先賣後買（" + r["Reason"].strip() + "）"
    for r in raw["p_pre"]:
        c = r["SecuritiesCompanyCode"]
        if roc(r["FirstDayToSuspendSellThenBuy"]) <= target < roc(r["DayOfReinstatingSellThenBuy"]):
            nosell[c] = "暫停先賣後買（" + r["Reason"].strip() + "）"
        elif roc(r["DayOfReinstatingSellThenBuy"]) == target:
            nosell.pop(c, None)  # 目標日剛好恢復
    can = {r["Code"] for r in raw["t_dt"]} | {r["證券代號"] for r in raw["p_dt"]}
    warn = {r["Code"]: r["RecentlyMetAttentionSecuritiesCriteria"] for r in raw["t_nt"] if r["Code"]}
    warn.update({r["SecuritiesCompanyCode"]: r["AccumulationSituation"] for r in raw["p_nt"]})

    rows = []

    def add(mkt, code, name, o, h, l, c, chg, vol):
        if not is_stock(code):
            return
        o, h, l, c, chg, vol = map(num, (o, h, l, c, chg, vol))
        if None in (h, l, c) or not vol:
            return  # 當天沒成交
        prev = c - (chg or 0)
        ban = ""
        for p in punish.get(code, []):
            a, b = roc(p[0]), roc(p[-1])
            if a <= target <= b:
                ban = f"處置中（到 {b.month}/{b.day}）"
        if not ban and code not in can:
            ban = "不開放現股當沖"
        rows.append([code, name.strip(), mkt, c, round((chg or 0) / prev * 100, 2) if prev else 0,
                     round((h - l) / prev * 100, 2) if prev else 0, int(vol // 1000), ban, warn.get(code, ""),
                     "" if ban else nosell.get(code, "")])

    for r in raw["t_day"]:
        add("上市", r["Code"], r["Name"], r["OpeningPrice"], r["HighestPrice"], r["LowestPrice"],
            r["ClosingPrice"], r["Change"], r["TradeVolume"])
    for r in raw["p_day"]:
        add("上櫃", r["SecuritiesCompanyCode"], r["CompanyName"], r["Open"], r["High"], r["Low"],
            r["Close"], r["Change"], r["TradingShares"])

    data = {"target": target.isoformat(), "quote": {k: v.isoformat() for k, v in quote.items()},
            "built": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"), "rows": rows}
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = (HERE / "template.html").read_text(encoding="utf-8").replace("__DATA__", blob)
    tmp = HERE / "index.tmp"
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(HERE / "index.html")
    print("目標日", target, "行情日", data["quote"], "股票數", len(rows), "不能沖", sum(1 for r in rows if r[7]),
          "只能先買後賣", sum(1 for r in rows if r[9]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
