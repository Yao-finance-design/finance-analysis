import requests
import json
import sys
import warnings
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

DATE = "20260508"  # 改這裡可以換日期，格式 YYYYMMDD

URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
PARAMS = {
    "date": DATE,
    "type": "ALLBUT0999",
    "response": "json",
}
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://www.twse.com.tw/",
}


def parse_number(s):
    """移除千分位逗號後轉 int，非數字回傳 0"""
    try:
        return int(str(s).replace(",", ""))
    except (ValueError, AttributeError):
        return 0


def fetch_data():
    resp = requests.get(URL, params=PARAMS, headers=HEADERS, timeout=15, verify=False)
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("stat") != "OK":
        raise RuntimeError(f"API 回傳異常：{payload.get('stat')}")

    # MI_INDEX 回傳 tables 陣列，個股收盤行情在 tables[8]
    tables = payload.get("tables", [])
    stock_table = next(
        (t for t in tables if isinstance(t.get("data"), list) and len(t.get("data", [])) > 100),
        None,
    )
    if not stock_table:
        raise RuntimeError("找不到個股資料表，請確認日期是否為交易日")

    raw = stock_table["data"]

    def strip_html(s):
        import re
        return re.sub(r"<[^>]+>", "", str(s)).strip()

    stocks = []
    for row in raw:
        code   = str(row[0]).strip()
        name   = str(row[1]).strip()
        volume = parse_number(row[2])   # 成交股數
        value  = parse_number(row[4])   # 成交金額（元）
        close  = str(row[8]).strip()    # 收盤價
        sign   = strip_html(row[9])     # 漲跌符號（移除 HTML）
        diff   = str(row[10]).strip()   # 漲跌差
        change = sign + diff
        stocks.append({
            "代號": code,
            "名稱": name,
            "成交股數": volume,
            "成交金額": value,
            "收盤價": close,
            "漲跌": change,
        })

    return stocks


def print_table(title, rows, sort_key, unit_label):
    ranked = sorted(rows, key=lambda x: x[sort_key], reverse=True)[:30]
    print(f"\n{'='*65}")
    print(f"  {title}")
    print(f"{'='*65}")
    print(f"{'排名':>4}  {'代號':<8} {'名稱':<12} {unit_label:>20}  {'收盤價':>8}  {'漲跌'}")
    print(f"{'-'*65}")
    for i, s in enumerate(ranked, 1):
        val = s[sort_key]
        val_str = f"{val:,}"
        print(f"{i:>4}  {s['代號']:<8} {s['名稱']:<12} {val_str:>20}  {s['收盤價']:>8}  {s['漲跌']}")


def main():
    date_fmt = datetime.strptime(DATE, "%Y%m%d").strftime("%Y/%m/%d")
    print(f"\n抓取日期：{date_fmt}  資料來源：台灣證券交易所")

    stocks = fetch_data()
    print(f"共取得 {len(stocks)} 筆上市股票資料")

    print_table(
        f"{date_fmt} 成交值前30名（元）",
        stocks,
        "成交金額",
        "成交金額（元）",
    )

    print_table(
        f"{date_fmt} 成交量前30名（股）",
        stocks,
        "成交股數",
        "成交股數（股）",
    )

    # 同步輸出 JSON 供後續分析
    output = {
        "date": DATE,
        "top30_by_value":  sorted(stocks, key=lambda x: x["成交金額"], reverse=True)[:30],
        "top30_by_volume": sorted(stocks, key=lambda x: x["成交股數"], reverse=True)[:30],
    }
    out_file = f"top30_{DATE}.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n結果已存至 {out_file}")


if __name__ == "__main__":
    main()
