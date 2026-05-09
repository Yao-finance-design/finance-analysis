#!/usr/bin/env python3
# todo_webhook.py - 代辦事項 LINE Bot Webhook Server
# 部署到 Railway，處理 LINE postback 打勾 & 定時推播

import sys, os, json, hmac, hashlib, base64, requests
from datetime import datetime
from pathlib import Path
from flask import Flask, request, abort
from dotenv import load_dotenv

env_path = Path(__file__).parent / ".env"
if env_path.exists():
    load_dotenv(env_path, override=True)

LINE_TOKEN    = os.environ["LINE_CHANNEL_TOKEN"]
LINE_SECRET   = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_USER_ID  = os.environ["LINE_USER_ID"]
NOTION_TOKEN  = os.environ["NOTION_TOKEN"]
TODO_PAGE_ID  = os.environ.get("NOTION_TODO_PAGE_ID", "34ea96d00200800a85abcefedd5b8d5d")

NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}
LINE_HEADERS = {
    "Authorization": f"Bearer {LINE_TOKEN}",
    "Content-Type": "application/json",
}

app = Flask(__name__)


# ══════════════════════════════════════════════════════════════
# Notion API
# ══════════════════════════════════════════════════════════════
def fetch_todo_blocks() -> list:
    r = requests.get(
        f"https://api.notion.com/v1/blocks/{TODO_PAGE_ID}/children",
        headers=NOTION_HEADERS, params={"page_size": 100}, timeout=10,
    )
    r.raise_for_status()
    return r.json().get("results", [])


def toggle_block(block_id: str, new_checked: bool):
    r = requests.patch(
        f"https://api.notion.com/v1/blocks/{block_id}",
        headers=NOTION_HEADERS,
        json={"to_do": {"checked": new_checked}},
        timeout=10,
    )
    r.raise_for_status()


def parse_todos(blocks: list) -> list:
    """解析 blocks → [{name, items:[{text, checked, id}]}]"""
    categories, current = [], None
    for block in blocks:
        btype = block["type"]
        if btype in ("heading_1", "heading_2", "heading_3"):
            title = "".join(t["plain_text"] for t in block[btype]["rich_text"])
            current = {"name": title, "items": []}
            categories.append(current)
        elif btype == "to_do":
            text    = "".join(t["plain_text"] for t in block["to_do"]["rich_text"])
            checked = block["to_do"]["checked"]
            if not text.strip():
                continue
            if current is None:
                current = {"name": "待辦", "items": []}
                categories.append(current)
            current["items"].append({"text": text, "checked": checked, "id": block["id"]})
    return [c for c in categories if c["items"]]


# ══════════════════════════════════════════════════════════════
# Flex Message 建構
# ══════════════════════════════════════════════════════════════
def _txt(text, **kw):
    return {"type": "text", "text": str(text), **kw}

def _box(layout, contents, **kw):
    return {"type": "box", "layout": layout, "contents": contents, **kw}

def _sep():
    return {"type": "separator", "margin": "sm", "color": "#2A2A2A"}


def build_flex(categories: list, mode: str = "push") -> list:
    all_items = [item for cat in categories for item in cat["items"]]
    total     = len(all_items)
    done      = sum(1 for i in all_items if i["checked"])
    pct       = int(done / total * 100) if total > 0 else 0
    pct_color = "#44DD88" if pct >= 70 else "#FFD700" if pct >= 40 else "#FF5555"
    today     = datetime.today().strftime("%Y/%m/%d")

    # ── 卡片1：總覽 ──────────────────────────────────────────
    header_txt = "📋 早安！今日代辦清單" if mode == "morning" else \
                 "🌙 今日完成回顧" if mode == "evening" else "🗻 代辦清單"

    overview = {
        "type": "bubble", "size": "kilo",
        "header": _box("vertical", [
            _txt(header_txt, color="#FFFFFF", size="md", weight="bold"),
            _txt(today, color="#888888", size="xs"),
        ], backgroundColor="#1A1A2E", paddingAll="14px"),
        "body": _box("vertical", [
            _box("horizontal", [
                _box("vertical", [
                    _txt(f"{done}/{total}", color=pct_color, size="xxl",
                         weight="bold", align="center"),
                    _txt("已完成", color="#888888", size="xxs", align="center"),
                ], flex=1),
                _box("vertical", [
                    _txt(f"{pct}%", color=pct_color, size="xxl",
                         weight="bold", align="center"),
                    _txt("完成率", color="#888888", size="xxs", align="center"),
                ], flex=1),
            ]),
            _sep(),
            _txt("← 左滑查看清單，點項目打勾/取消", color="#555555",
                 size="xxs", align="center", margin="sm", wrap=True),
        ], paddingAll="14px", backgroundColor="#111111"),
    }

    # ── 卡片2+：各分類 ────────────────────────────────────────
    cat_bubbles = []
    for cat in categories:
        cat_done  = sum(1 for i in cat["items"] if i["checked"])
        cat_total = len(cat["items"])
        rows      = []

        for item in cat["items"]:
            checked = item["checked"]
            icon    = "✅" if checked else "⬜"
            color   = "#555555" if checked else "#FFFFFF"
            rows.append(_box("horizontal", [
                _txt(icon, size="sm", flex=1),
                _txt(item["text"], size="sm", color=color, wrap=True, flex=9,
                     decoration="line-through" if checked else "none"),
            ], margin="sm",
            action={
                "type": "postback",
                "data": f"toggle:{item['id']}:{'true' if checked else 'false'}",
            }))
            rows.append(_sep())

        cat_bubbles.append({
            "type": "bubble", "size": "kilo",
            "header": _box("horizontal", [
                _txt(cat["name"], color="#FFFFFF", size="sm",
                     weight="bold", flex=3),
                _txt(f"{cat_done}/{cat_total}", color="#FFD700",
                     size="sm", align="end", flex=1),
            ], backgroundColor="#0F3460", paddingAll="12px"),
            "body": _box("vertical", rows[:-1] if rows else [],
                         paddingAll="12px", backgroundColor="#111111"),
        })

    return [{
        "type": "flex",
        "altText": f"📋 代辦清單 {done}/{total} 完成（{pct}%）",
        "contents": {"type": "carousel", "contents": [overview] + cat_bubbles},
    }]


# ══════════════════════════════════════════════════════════════
# LINE API
# ══════════════════════════════════════════════════════════════
def line_reply(reply_token: str, messages: list):
    r = requests.post(
        "https://api.line.me/v2/bot/message/reply",
        headers=LINE_HEADERS,
        json={"replyToken": reply_token, "messages": messages},
        timeout=10,
    )
    if r.status_code != 200:
        print(f"[LINE reply error] {r.status_code}: {r.text}")


def line_push(messages: list):
    r = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers=LINE_HEADERS,
        json={"to": LINE_USER_ID, "messages": messages},
        timeout=10,
    )
    if r.status_code != 200:
        print(f"[LINE push error] {r.status_code}: {r.text}")


# ══════════════════════════════════════════════════════════════
# Webhook 簽章驗證
# ══════════════════════════════════════════════════════════════
def verify_signature(body: str, signature: str) -> bool:
    if not LINE_SECRET:
        return True  # 未設定時跳過（部署後請務必設定）
    mac      = hmac.new(LINE_SECRET.encode(), body.encode(), hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode()
    return hmac.compare_digest(expected, signature)


# ══════════════════════════════════════════════════════════════
# Flask Routes
# ══════════════════════════════════════════════════════════════
@app.route("/webhook", methods=["POST"])
def webhook():
    body = request.get_data(as_text=True)
    sig  = request.headers.get("X-Line-Signature", "")

    if not verify_signature(body, sig):
        abort(400, "Invalid signature")

    for event in json.loads(body).get("events", []):
        etype       = event.get("type")
        reply_token = event.get("replyToken", "")

        # ── 打勾 / 取消勾選 ──────────────────────────────────
        if etype == "postback":
            data = event["postback"]["data"]
            if data.startswith("toggle:"):
                _, block_id, current = data.split(":", 2)
                new_checked = (current != "true")
                toggle_block(block_id, new_checked)
                cats = parse_todos(fetch_todo_blocks())
                line_reply(reply_token, build_flex(cats))

        # ── 文字指令（輸入「清單」顯示代辦）────────────────────
        elif etype == "message" and event["message"]["type"] == "text":
            text = event["message"]["text"].strip()
            if text in ("清單", "代辦", "todo", "待辦", "今日清單"):
                cats = parse_todos(fetch_todo_blocks())
                line_reply(reply_token, build_flex(cats))

    return "OK", 200


@app.route("/push", methods=["GET"])
def push():
    """Railway cron job 呼叫此端點定時推播"""
    secret = request.args.get("secret", "")
    if secret != os.environ.get("PUSH_SECRET", "changeme"):
        abort(401)
    mode = request.args.get("mode", "push")
    cats = parse_todos(fetch_todo_blocks())
    line_push(build_flex(cats, mode=mode))
    return "OK", 200


@app.route("/", methods=["GET"])
def health():
    return "todo-bot OK", 200


# ══════════════════════════════════════════════════════════════
# 本機直接推播（供 Windows Task Scheduler 呼叫）
# ══════════════════════════════════════════════════════════════
def standalone_push(mode: str = "morning"):
    print(f"[{datetime.now().strftime('%H:%M')}] 代辦推播 mode={mode}")
    cats = parse_todos(fetch_todo_blocks())
    line_push(build_flex(cats, mode=mode))
    print("推播完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "push":
        mode = sys.argv[2] if len(sys.argv) > 2 else "morning"
        standalone_push(mode)
    else:
        port = int(os.environ.get("PORT", 5001))
        print(f"啟動 webhook server on port {port}")
        app.run(host="0.0.0.0", port=port, debug=False)
