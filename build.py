"""明日當沖清單：抓官方開放資料 -> 篩選標記 -> 產生 index.html（只用標準函式庫）"""
import csv, io, json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 網址取自 data.gov.tw 登記的下載網址（政府資料開放授權條款第1版）。
# 證交所另有 openapi.twse.com.tw，但上市行情要隔天清晨才更新，所以不用。
T, P = "https://www.twse.com.tw", "https://www.tpex.org.tw/web"
# 名稱: (網址, 一定要有的欄位)
SRC = {
    "t_day": (T + "/exchangeReport/STOCK_DAY_ALL?response=open_data", "收盤價"),
    "t_dt": (T + "/exchangeReport/TWTB4U?response=open_data", "暫停現股賣出後現款買進當沖註記"),
    "t_pre": (T + "/exchangeReport/TWTBAU1?response=open_data", "停止先賣後買開始日"),
    "t_pun": (T + "/announcement/punish?response=open_data", "處置起迄時間"),
    "t_nt": (T + "/announcement/notetrans?response=open_data", None),
    "t_hol": (T + "/holidaySchedule/holidaySchedule?response=open_data", "日期"),
    "p_day": (P + "/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&se=EW&o=data", "收盤"),
    "p_dt": (P + "/stock/trading/intraday_trading/intraday_trading_list_result.php?l=zh-tw&o=data", "暫停現股賣出後現款買進當沖註記"),
    "p_pre": (P + "/stock/trading/intraday_trading/n13pre_result.php?l=zh-tw&o=data", "停止先賣後買開始日"),
    "p_pun": (P + "/bulletin/disposal_information/disposal_information_result.php?l=zh-tw&o=data", "處置起訖時間"),
    "p_nt": (P + "/bulletin/warning_information/trading_warning_note_result.php?l=zh-tw&o=data", None),
}
# 產業別（只影響族群分類，抓不到時清單照樣更新）
IND_SRC = [("https://mopsfin.twse.com.tw/opendata/t187ap03_L.csv", "產業別"),
           ("https://mopsfin.twse.com.tw/opendata/t187ap03_O.csv", "產業別")]
IND = {"01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織", "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷",
       "09": "造紙", "10": "鋼鐵", "11": "橡膠", "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光餐旅",
       "17": "金融保險", "18": "貿易百貨", "20": "其他", "21": "化學", "22": "生技醫療", "23": "油電燃氣",
       "24": "半導體", "25": "電腦週邊", "26": "光電", "27": "通信網路", "28": "電子零組件", "29": "電子通路",
       "30": "資訊服務", "31": "其他電子", "32": "文化創意", "33": "農業科技", "35": "綠能環保", "36": "數位雲端",
       "37": "運動休閒", "38": "居家生活"}
MUST_HAVE = {"t_day": 800, "t_dt": 800, "p_day": 600, "p_dt": 500, "t_hol": 5}  # 少於此筆數視為抓壞


NOTE = "近期達本公司「公布注意交易資訊」標準之情形"


def fetch(src):
    url, col = src
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                rd = csv.DictReader(io.StringIO(r.read().decode("utf-8-sig")))
                rows = list(rd)
            if col and col not in (rd.fieldnames or []):
                raise ValueError(f"欄位不對：{url}")  # 例如抓到錯誤頁，寧可失敗也不要漏掉處置股
            return rows
        except Exception:
            if i == 2:
                raise
            time.sleep(3)


def industries():
    out = {}
    for src in IND_SRC:
        try:
            out.update({r["公司代號"].strip(): IND.get(r["產業別"].strip(), "其他") for r in fetch(src)})
        except Exception as e:
            print("產業別抓不到：", src[0], e)
    return out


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


HIST = HERE / "hist"  # 每天一檔：t=上市 p=上櫃；欄位 代號,開,高,低,收,漲跌,張數
KEEP = 60             # K 線圖最多畫幾天


def bar(code, o, h, l, c, chg, vol):
    """清理一筆日行情；不是普通股或當天沒成交就回傳 None"""
    if not is_stock(code):
        return None
    o, h, l, c, chg, vol = map(num, (o, h, l, c, chg, vol))
    if None in (h, l, c) or not vol:
        return None
    return [code, o or c, h, l, c, chg or 0, int(vol // 1000)]


def t_bar(r):
    return bar(r["證券代號"], r["開盤價"], r["最高價"], r["最低價"], r["收盤價"], r["漲跌價差"], r["成交股數"])


def p_bar(r):
    return bar(r["代號"], r["開盤"], r["最高"], r["最低"], r["收盤"], r["漲跌"], r["成交股數"])


def save_day(mk, d, bars):
    HIST.mkdir(exist_ok=True)
    lines = [",".join([b[0]] + [f"{x:.2f}".rstrip("0").rstrip(".") for x in b[1:6]] + [str(b[6])]) for b in bars if b]
    (HIST / f"{mk}{d.isoformat()}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def build_charts():
    """把每天的檔案轉成每檔股票一個 k/代號.json，點開時才下載"""
    out = HERE / "k"
    out.mkdir(exist_ok=True)
    per = {}
    for mk in "tp":
        for f in sorted(HIST.glob(mk + "*.csv"))[-KEEP:]:
            for line in f.read_text(encoding="utf-8").split():
                code, *v = line.split(",")
                per.setdefault(code, []).append([f.stem[1:]] + [float(x) for x in v[:5]] + [int(v[5])])
    for code, b in per.items():
        b.sort()
        (out / f"{code}.json").write_text(json.dumps(b, separators=(",", ":")), encoding="utf-8")
    return len(per)


def is_stock(code):
    return bool(re.fullmatch(r"[1-9]\d{3}", code))  # 只留普通股，排除 ETF、權證、可轉債


def next_trading_day(d, closed):
    d += timedelta(days=1)
    while d.weekday() >= 5 or d in closed:
        d += timedelta(days=1)
    return d


def main():
    with ThreadPoolExecutor(6) as ex:
        ind = ex.submit(industries)
        raw = dict(zip(SRC, ex.map(fetch, SRC.values())))
        ind = ind.result()
    for k, n in MUST_HAVE.items():
        if len(raw[k]) < n:
            sys.exit(f"資料不完整：{k} 只有 {len(raw[k])} 筆，不更新網頁")

    # 休市日：排除「開始交易／最後交易」這種其實有開市的說明列
    closed = {roc(r["日期"]) for r in raw["t_hol"]
              if not re.search("開始交易|最後交易", "".join(str(v) for v in r.values()))}
    # 官方休市表年底會提早換成隔年版，所以把看過的休市日累積存檔
    hol = HERE / "holidays.json"
    if hol.exists():
        closed |= {date.fromisoformat(x) for x in json.loads(hol.read_text(encoding="utf-8"))}
    hol.write_text(json.dumps(sorted(x.isoformat() for x in closed)), encoding="utf-8")
    quote = {"上市": max(roc(r["日期"]) for r in raw["t_day"]), "上櫃": max(roc(r["資料日期"]) for r in raw["p_day"])}
    target = next_trading_day(max(quote.values()), closed)

    punish = {}
    for r in raw["t_pun"]:
        punish.setdefault(r["證券代號"], []).append(re.split("[～~]", r["處置起迄時間"]))
    for r in raw["p_pun"]:
        punish.setdefault(r["證券代號"], []).append(re.split("[～~]", r["處置起訖時間"]))

    nosell = {}
    for r in raw["t_dt"]:
        if r["暫停現股賣出後現款買進當沖註記"].strip():
            nosell[r["證券代號"]] = "目前暫停先賣後買"
    for r in raw["p_dt"]:
        if r["暫停現股賣出後現款買進當沖註記"].strip():
            nosell[r["證券代號"]] = "目前暫停先賣後買"
    for r in raw["t_pre"]:
        if roc(r["停止先賣後買開始日"]) <= target <= roc(r["停止先賣後買結束日"]):
            nosell[r["證券代號"]] = "暫停先賣後買（" + r["原因"].strip() + "）"
    for r in raw["p_pre"]:
        c = r["股票代號"]
        if roc(r["停止先賣後買開始日"]) <= target < roc(r["恢復先賣後買日"]):
            nosell[c] = "暫停先賣後買（" + r["原因"].strip() + "）"
        elif roc(r["恢復先賣後買日"]) == target:
            nosell.pop(c, None)  # 目標日剛好恢復
    can = {r["證券代號"] for r in raw["t_dt"]} | {r["證券代號"] for r in raw["p_dt"]}
    warn = {r["證券代號"]: r[NOTE] for r in raw["t_nt"] if r.get("證券代號")}
    warn.update({r["證券代號"]: r[NOTE] for r in raw["p_nt"] if r.get("證券代號")})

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
                     "" if ban else nosell.get(code, ""), ind.get(code, "未分類")])

    for r in raw["t_day"]:
        add("上市", r["證券代號"], r["證券名稱"], r["開盤價"], r["最高價"], r["最低價"],
            r["收盤價"], r["漲跌價差"], r["成交股數"])
    for r in raw["p_day"]:
        add("上櫃", r["代號"], r["名稱"], r["開盤"], r["最高"], r["最低"],
            r["收盤"], r["漲跌"], r["成交股數"])

    save_day("t", quote["上市"], map(t_bar, raw["t_day"]))
    save_day("p", quote["上櫃"], map(p_bar, raw["p_day"]))
    print("K 線檔數", build_charts())

    # 處置、注意公告最新到哪一天（當天的公告晚上才會出來）
    pub = [roc(r["公布日期"]) for k in ("t_pun", "p_pun") for r in raw[k]] + [roc(r["資料日期"]) for r in raw["p_nt"]]
    pub = max([d for d in pub if d], default=None)

    data = {"target": target.isoformat(), "pub": pub.isoformat() if pub else "", "quote": {k: v.isoformat() for k, v in quote.items()},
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
