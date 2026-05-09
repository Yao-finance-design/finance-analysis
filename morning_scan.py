#!/usr/bin/env python3
# morning_scan.py - 台股盤前當沖標的分析推播
# 每個交易日 08:00 執行

import sys
sys.stdout.reconfigure(encoding="utf-8")

import os
import re
import json
import warnings
import logging
from datetime import datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
import anthropic

warnings.filterwarnings("ignore")

# ── 初始化 ────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env", override=True)

LINE_TOKEN    = os.getenv("LINE_CHANNEL_TOKEN", "")
LINE_USER_ID  = os.getenv("LINE_USER_ID", "")
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")

LOG_FILE = BASE_DIR / "morning_scan.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

TWSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.twse.com.tw/",
}


# ══════════════════════════════════════════════════════════════
# 1. 交易日判斷
# ══════════════════════════════════════════════════════════════
def get_twse_holidays(year: int) -> set:
    try:
        r = requests.get(
            "https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule",
            params={"response": "json", "queryYear": year},
            headers=TWSE_HEADERS, verify=False, timeout=10,
        )
        holidays = set()
        for row in r.json().get("data", []):
            try:
                d = datetime.strptime(str(row[0]).strip(), "%Y-%m-%d")
                holidays.add(d.strftime("%Y%m%d"))
            except ValueError:
                pass
        return holidays
    except Exception as e:
        log.warning(f"休市日曆抓取失敗：{e}")
        return set()


def is_trading_day(date: datetime, holidays: set) -> bool:
    return date.weekday() < 5 and date.strftime("%Y%m%d") not in holidays


def get_previous_trading_day(today: datetime, holidays: set) -> datetime:
    d = today - timedelta(days=1)
    for _ in range(10):
        if is_trading_day(d, holidays):
            return d
        d -= timedelta(days=1)
    raise RuntimeError("找不到前一個交易日")


# ══════════════════════════════════════════════════════════════
# 2. TWSE 個股資料
# ══════════════════════════════════════════════════════════════
def _parse_int(s) -> int:
    try:
        return int(str(s).replace(",", ""))
    except (ValueError, TypeError):
        return 0

def _strip_html(s) -> str:
    return re.sub(r"<[^>]+>", "", str(s)).strip()


def fetch_twse_top30(date: datetime) -> dict:
    date_str = date.strftime("%Y%m%d")
    log.info(f"抓取 TWSE 資料：{date_str}")
    r = requests.get(
        "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
        params={"date": date_str, "type": "ALLBUT0999", "response": "json"},
        headers=TWSE_HEADERS, verify=False, timeout=20,
    )
    payload = r.json()
    if payload.get("stat") != "OK":
        raise RuntimeError(f"TWSE stat={payload.get('stat')}")

    stock_table = next(
        (t for t in payload.get("tables", [])
         if isinstance(t.get("data"), list) and len(t.get("data", [])) > 100),
        None,
    )
    if not stock_table:
        raise RuntimeError("找不到個股資料表")

    stocks = []
    for row in stock_table["data"]:
        volume = _parse_int(row[2])
        value  = _parse_int(row[4])
        if volume == 0 and value == 0:
            continue
        sign = _strip_html(row[9])
        stocks.append({
            "代號": str(row[0]).strip(),
            "名稱": str(row[1]).strip(),
            "成交股數": volume,
            "成交金額": value,
            "收盤價": str(row[8]).strip(),
            "漲跌": sign + str(row[10]).strip(),
        })

    top_value  = sorted(stocks, key=lambda x: x["成交金額"], reverse=True)[:30]
    top_volume = sorted(stocks, key=lambda x: x["成交股數"], reverse=True)[:30]
    log.info(f"TWSE 共 {len(stocks)} 檔，成交值#1 {top_value[0]['名稱']}")
    return {"date": date.strftime("%Y/%m/%d"), "top_value": top_value, "top_volume": top_volume}


# ══════════════════════════════════════════════════════════════
# 3. 經濟日報新聞
# ══════════════════════════════════════════════════════════════
_NEWS_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def _scrape_udn(url: str, max_items: int = 30) -> list:
    try:
        r = requests.get(url, headers=_NEWS_HEADERS, timeout=12, verify=False)
        soup = BeautifulSoup(r.text, "html.parser")
        seen, items = set(), []
        for a in soup.find_all("a", href=True):
            title = a.get_text(strip=True)
            href  = a["href"]
            if len(title) < 10 or title in seen:
                continue
            if "story" not in href and "article" not in href:
                continue
            seen.add(title)
            full_url = href if href.startswith("http") else "https://money.udn.com" + href
            items.append({"title": title, "url": full_url})
            if len(items) >= max_items:
                break
        return items
    except Exception as e:
        log.warning(f"新聞抓取失敗 {url}：{e}")
        return []


def fetch_edn_news() -> list:
    log.info("抓取經濟日報新聞...")
    news = _scrape_udn("https://money.udn.com/money/index", 25)
    news += _scrape_udn("https://money.udn.com/money/listpage/5607", 20)
    seen, unique = set(), []
    for n in news:
        if n["title"] not in seen:
            seen.add(n["title"])
            unique.append(n)
    log.info(f"取得 {len(unique)} 篇新聞")
    return unique[:40]


# ══════════════════════════════════════════════════════════════
# 4. Claude 分析（輸出結構化 JSON）
# ══════════════════════════════════════════════════════════════
def analyze_with_claude(twse: dict, news: list) -> dict:
    if not ANTHROPIC_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY 未設定")

    client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)
    today  = datetime.today().strftime("%Y/%m/%d")
    prev   = twse["date"]

    def fmt(items, key):
        return "\n".join(
            f"{i+1:2}. {s['代號']} {s['名稱']}  {s[key]:,}  收:{s['收盤價']}  {s['漲跌']}"
            for i, s in enumerate(items)
        )

    news_block = "\n".join(f"・{n['title']}" for n in news)

    prompt = f"""你是台股當沖分析師。今天 {today}，前一交易日 {prev} 的數據與今晨新聞如下：

━━ 成交「值」前30名 ━━
{fmt(twse['top_value'], '成交金額')}

━━ 成交「量」前30名 ━━
{fmt(twse['top_volume'], '成交股數')}

━━ 今晨經濟日報新聞 ━━
{news_block}

請分析後，輸出以下 JSON 格式（只輸出 JSON，不要有其他文字或 markdown）：

{{
  "heat_stocks": [
    {{
      "code": "股票代號",
      "name": "股票名稱",
      "close": "昨收盤價",
      "change_sign": "+或-或空字串",
      "change_val": "漲跌數字（不含+/-）",
      "reason": "熱度原因，15字內"
    }}
  ],
  "news": [
    {{
      "dir": "多或空",
      "target": "代號 名稱或產業",
      "note": "理由，20字內"
    }}
  ],
  "watchlist": [
    {{
      "dir": "多或空",
      "code": "股票代號",
      "name": "股票名稱",
      "close": "昨收盤價",
      "change": "漲跌含符號，如+17.50或-2.50",
      "reason": "做多/做空理由，30字內",
      "entry": "進場觀察條件，15字內",
      "target": "目標價，10字內",
      "stop": "停損價，10字內"
    }}
  ],
  "sentiment": "整體市場氛圍，60字內，2~3句話"
}}

說明：
- heat_stocks：同時進入成交值＋成交量前30名的股票，全部列出
- news：從新聞找到有明確利多/利空的個股或產業，5～12條
- watchlist：整合值量熱度與消息面，選出3～6檔最值得當沖的標的
- sentiment：今日盤前整體氣氛摘要"""

    log.info("呼叫 Claude API 分析中...")
    msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=3000,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text.strip()
    log.info("Claude 分析完成")

    # 擷取 JSON（防止 Claude 夾帶其他文字）
    match = re.search(r'\{[\s\S]*\}', raw)
    if not match:
        raise RuntimeError(f"Claude 未回傳有效 JSON：{raw[:200]}")
    return json.loads(match.group())


# ══════════════════════════════════════════════════════════════
# 5. LINE Flex Message 建構
# ══════════════════════════════════════════════════════════════
def _txt(text, **kw):
    return {"type": "text", "text": str(text), **kw}

def _box(layout, contents, **kw):
    return {"type": "box", "layout": layout, "contents": contents, **kw}

def _sep(color="#2A2A2A"):
    return {"type": "separator", "margin": "sm", "color": color}


def _bubble_header(title, subtitle, bg):
    rows = [_txt(title, color="#FFFFFF", size="md", weight="bold")]
    if subtitle:
        rows.append(_txt(subtitle, color="#AAAAAA", size="xs", margin="xs"))
    return _box("vertical", rows, backgroundColor=bg, paddingAll="14px")


# ── 卡片1：總覽 ─────────────────────────────────────────────
def _bubble_overview(data: dict, today: str, prev: str) -> dict:
    n_heat  = len(data.get("heat_stocks", []))
    n_long  = sum(1 for s in data.get("watchlist", []) if s["dir"] == "多")
    n_short = sum(1 for s in data.get("watchlist", []) if s["dir"] == "空")

    stats = _box("horizontal", [
        _box("vertical", [
            _txt(str(n_heat), color="#FFD700", size="xxl", weight="bold", align="center"),
            _txt("值量交集", color="#888888", size="xxs", align="center"),
        ], flex=1),
        _box("vertical", [
            _txt(str(n_long), color="#FF5555", size="xxl", weight="bold", align="center"),
            _txt("做多標的", color="#888888", size="xxs", align="center"),
        ], flex=1),
        _box("vertical", [
            _txt(str(n_short), color="#5599FF", size="xxl", weight="bold", align="center"),
            _txt("做空標的", color="#888888", size="xxs", align="center"),
        ], flex=1),
    ], margin="md")

    return {
        "type": "bubble", "size": "kilo",
        "header": _bubble_header("📊 台股盤前分析", today, "#0D1B2A"),
        "body": _box("vertical", [
            stats,
            _sep(),
            _txt(f"← 左右滑動查看詳細分析", color="#555555", size="xxs",
                 align="center", margin="sm"),
            _txt(f"數據基準：{prev}", color="#444444", size="xxs",
                 align="center", margin="xs"),
        ], paddingAll="14px", backgroundColor="#111111"),
    }


# ── 卡片2：資金熱度 ──────────────────────────────────────────
def _bubble_heat(heat_stocks: list) -> dict:
    rows = []
    for s in heat_stocks[:9]:
        sign  = s.get("change_sign", "")
        val   = s.get("change_val", "")
        color = "#FF5555" if sign == "-" else "#44DD88" if sign == "+" else "#AAAAAA"
        rows.append(_box("horizontal", [
            _box("vertical", [
                _txt(s["code"], size="sm", weight="bold", color="#FFFFFF"),
                _txt(s["name"], size="xxs", color="#888888"),
            ], flex=3),
            _box("vertical", [
                _txt(f"{sign}{val}", color=color, size="sm", weight="bold", align="end"),
                _txt(f"收:{s['close']}", color="#666666", size="xxs", align="end"),
            ], flex=2),
        ], margin="sm"))
        rows.append(_txt(s["reason"], size="xxs", color="#AAAAAA",
                         wrap=True, margin="xs"))
        rows.append(_sep())

    return {
        "type": "bubble", "size": "kilo",
        "header": _bubble_header(
            "💰 值量雙榜交集",
            f"共 {len(heat_stocks)} 檔同步入榜，資金高度集中",
            "#0F3460",
        ),
        "body": _box("vertical", rows[:-1] if rows else [],
                     paddingAll="14px", backgroundColor="#111111"),
    }


# ── 卡片3：消息面 ────────────────────────────────────────────
def _bubble_news(news_items: list) -> dict:
    rows = []
    for n in news_items[:10]:
        is_long   = n["dir"] == "多"
        dir_color = "#FF5555" if is_long else "#5599FF"
        dir_label = "▲ 多" if is_long else "▼ 空"
        rows.append(_box("horizontal", [
            _txt(dir_label, color=dir_color, size="sm", weight="bold", flex=1),
            _txt(n["target"], color="#FFD700", size="sm", weight="bold", flex=3),
        ], margin="sm"))
        rows.append(_txt(n["note"], color="#AAAAAA", size="xxs", wrap=True, margin="xs"))
        rows.append(_sep())

    return {
        "type": "bubble", "size": "kilo",
        "header": _bubble_header("📰 消息面重點", None, "#1B4332"),
        "body": _box("vertical", rows[:-1] if rows else [],
                     paddingAll="14px", backgroundColor="#111111"),
    }


# ── 卡片4+：個別關注標的 ─────────────────────────────────────
def _bubble_stock(stock: dict) -> dict:
    is_long    = stock["dir"] == "多"
    hdr_color  = "#7B0000" if is_long else "#003070"
    dir_label  = "🔴  做多" if is_long else "🔵  做空"
    chg_color  = "#FF6666" if not is_long else "#55EE99"

    body_rows = [
        _box("horizontal", [
            _txt(stock.get("close", "-"), color="#AAAAAA", size="xs"),
            _txt(stock.get("change", ""), color=chg_color, size="xs",
                 weight="bold", align="end"),
        ]),
        _sep(),
        _txt("📋 理由", color="#FFD700", size="xs", weight="bold", margin="sm"),
        _txt(stock["reason"], color="#FFFFFF", size="sm", wrap=True, margin="xs"),
        _sep(),
        _txt("🎯 策略", color="#FFD700", size="xs", weight="bold", margin="sm"),
        _box("horizontal", [
            _box("vertical", [
                _txt("進場", color="#666666", size="xxs", align="center"),
                _txt(stock.get("entry", "-"), color="#FFFFFF", size="xs",
                     weight="bold", wrap=True, align="center"),
            ], flex=1, backgroundColor="#1A1A2A",
               paddingAll="6px", cornerRadius="6px"),
            _box("vertical", [
                _txt("目標", color="#666666", size="xxs", align="center"),
                _txt(stock.get("target", "-"), color="#55EE99", size="xs",
                     weight="bold", wrap=True, align="center"),
            ], flex=1, backgroundColor="#0A2A1A",
               paddingAll="6px", cornerRadius="6px", margin="sm"),
            _box("vertical", [
                _txt("停損", color="#666666", size="xxs", align="center"),
                _txt(stock.get("stop", "-"), color="#FF6666", size="xs",
                     weight="bold", wrap=True, align="center"),
            ], flex=1, backgroundColor="#2A0A0A",
               paddingAll="6px", cornerRadius="6px", margin="sm"),
        ], margin="sm"),
    ]

    return {
        "type": "bubble", "size": "kilo",
        "header": _box("vertical", [
            _txt(dir_label, color="#FFFFFF", size="sm", weight="bold"),
            _box("horizontal", [
                _txt(stock["code"], color="#FFD700", size="xl", weight="bold", flex=1),
                _txt(stock["name"], color="#FFFFFF", size="xl", weight="bold", flex=3),
            ], margin="xs"),
        ], backgroundColor=hdr_color, paddingAll="14px"),
        "body": _box("vertical", body_rows,
                     paddingAll="14px", backgroundColor="#111111"),
    }


# ── 最後卡片：市場氛圍 ───────────────────────────────────────
def _bubble_sentiment(text: str) -> dict:
    return {
        "type": "bubble", "size": "kilo",
        "header": _bubble_header("🌡️ 市場氛圍", None, "#2C3E50"),
        "body": _box("vertical", [
            _txt(text, color="#FFFFFF", size="sm", wrap=True),
        ], paddingAll="16px", backgroundColor="#111111"),
    }


def build_flex_message(data: dict, today: str, prev: str) -> list:
    bubbles = [_bubble_overview(data, today, prev)]

    if data.get("heat_stocks"):
        bubbles.append(_bubble_heat(data["heat_stocks"]))

    if data.get("news"):
        bubbles.append(_bubble_news(data["news"]))

    for stock in data.get("watchlist", []):
        bubbles.append(_bubble_stock(stock))

    if data.get("sentiment"):
        bubbles.append(_bubble_sentiment(data["sentiment"]))

    return [{
        "type": "flex",
        "altText": f"📊 台股盤前分析 {today}",
        "contents": {"type": "carousel", "contents": bubbles},
    }]


# ══════════════════════════════════════════════════════════════
# 6. LINE Messaging API 推播
# ══════════════════════════════════════════════════════════════
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"

def _line_push(messages: list):
    r = requests.post(
        LINE_PUSH_URL,
        headers={"Authorization": f"Bearer {LINE_TOKEN}",
                 "Content-Type": "application/json"},
        data=json.dumps({"to": LINE_USER_ID, "messages": messages},
                        ensure_ascii=False).encode("utf-8"),
        timeout=15,
    )
    if r.status_code != 200:
        raise RuntimeError(f"LINE API 錯誤 {r.status_code}：{r.text}")


def send_line(data: dict, today: str, prev: str):
    messages = build_flex_message(data, today, prev)
    _line_push(messages)
    log.info("LINE Flex Message 推播完成")


# ══════════════════════════════════════════════════════════════
# main
# ══════════════════════════════════════════════════════════════
def main():
    today = datetime.today()
    log.info(f"===== 台股盤前掃描啟動 {today.strftime('%Y/%m/%d %H:%M')} =====")

    holidays = get_twse_holidays(today.year)
    if not is_trading_day(today, holidays):
        log.info("今日非交易日，程式結束")
        return

    prev_day = get_previous_trading_day(today, holidays)
    log.info(f"前一交易日：{prev_day.strftime('%Y/%m/%d')}")

    twse = fetch_twse_top30(prev_day)
    news = fetch_edn_news()
    data = analyze_with_claude(twse, news)

    # 存 JSON 備查
    out_json = BASE_DIR / f"report_{today.strftime('%Y%m%d')}.json"
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(f"報告已存至 {out_json.name}")

    if LINE_TOKEN and LINE_USER_ID:
        send_line(data, today.strftime("%Y/%m/%d"), prev_day.strftime("%Y/%m/%d"))
    else:
        log.warning("LINE_TOKEN 未設定，略過推播")

    log.info("===== 完成 =====")


if __name__ == "__main__":
    main()
