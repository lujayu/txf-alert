from datetime import datetime, timedelta, timezone
import json
import os
import time
import pandas as pd
import requests

# ================= 1. 參數設定區（從 GitHub Secrets 加密讀取） =================
TOKEN = os.environ["TG_TOKEN"]
CHAT_ID = os.environ["TG_CHAT_ID"]

# 多重濾網核心參數
EMA_FAST = 9
EMA_SLOW = 21
ATR_PERIOD = 14
ATR_MULTIPLIER = 1.5  # 實體 K 棒需大於 1.5 倍 ATR
VOL_MA_PERIOD = 20
VOL_MULTIPLIER = 1.8  # 成交量需大於 1.8 倍均量
MIN_BARS_REQUIRED = 25  # 至少需累積 25 根 1 分 K 才啟動嚴格過濾

COOLDOWN_SECONDS = 600  # 同方向警報冷卻時間：10 分鐘（600 秒）
POLL_INTERVAL = 3  # 抓取頻率：每 3 秒查詢一次最新報價
RUN_DURATION = 580  # 單次執行秒數：約 9 分 40 秒後交棒給下一班排程

CACHE_FILE = "bars_cache.json"
TW_TZ = timezone(timedelta(hours=8))


def get_tw_now():
  return datetime.now(TW_TZ)


# ================= 2. Telegram 推播函式 =================
def send_telegram_alert(message: str):
  url = f"https://api.telegram.org/bot{TOKEN.strip()}/sendMessage"
  payload = {
      "chat_id": CHAT_ID.strip(),
      "text": message,
      "parse_mode": "HTML",
  }
  try:
    res = requests.post(url, data=payload, timeout=5)
    print(f"Telegram 回應: {res.status_code}", flush=True)
  except Exception as e:
    print(f"⚠️ Telegram 發送失敗：{e}", flush=True)


# ================= 3. 抓取期交所即時台指期報價與累計成交量 =================
def get_txf_realtime_data():
  url = "https://mis.taifex.com.tw/futures/api/getQuoteList"
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
      ),
      "Content-Type": "application/json",
      "Referer": "https://mis.taifex.com.tw/futures/",
  }

  now = get_tw_now()
  current_hm = now.hour * 100 + now.minute
  # 14:45 ~ 次日 05:15 查詢夜盤（"1"），其餘為日盤（"0"）
  market_type = "1" if (current_hm >= 1445 or current_hm <= 515) else "0"

  payload = {
      "MarketType": market_type,
      "SymbolType": "F",
      "KindID": "1",
      "CID": "TXF",
      "ExpireMonth": "",
      "RowSize": "全部",
      "PageNo": "",
      "SortColumn": "",
      "AscDesc": "A",
  }

  try:
    res = requests.post(url, json=payload, headers=headers, timeout=5)
    data = res.json()
    quote_list = data.get("RtData", {}).get("QuoteList", [])

    for item in quote_list:
      symbol_id = item.get("SymbolID", "")
      last_price_str = item.get("CLastPrice", "")
      total_vol_str = item.get("CTotalVolume", "0")
      if "/" not in symbol_id and last_price_str not in ("", "-", None):
        vol = int(total_vol_str) if total_vol_str not in ("", "-", None) else 0
        return float(last_price_str), symbol_id, vol, market_type
  except Exception as e:
    print(f"⚠️ 抓取報價異常：{e}", flush=True)

  return None, None, 0, None


# ================= 4. 本地 K 棒快取讀寫（維持指標連續性） =================
def load_bars_cache():
  if os.path.exists(CACHE_FILE):
    try:
      with open(CACHE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        return data.get("bars", []), data.get(
            "last_alert_time", {"BULL": 0, "BEAR": 0}
        )
    except Exception as e:
      print(f"⚠️ 讀取快取失敗，重新累積：{e}", flush=True)
  return [], {"BULL": 0, "BEAR": 0}


def save_bars_cache(bars, last_alert_time):
  # 只保留最近 120 根 1 分 K 棒，避免檔案過大
  trimmed_bars = bars[-120:]
  try:
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
      json.dump(
          {"bars": trimmed_bars, "last_alert_time": last_alert_time},
          f,
          ensure_ascii=False,
      )
  except Exception as e:
    print(f"⚠️ 寫入快取失敗：{e}", flush=True)


# ================= 5. 計算 EMA9/21 + VWAP + ATR14 + 均量倍數 =================
def evaluate_trend_signal(bars, symbol: str, last_alert_time: dict):
  if len(bars) < MIN_BARS_REQUIRED:
    print(
        f"⏳ K 棒暖機累積中：{len(bars)}/{MIN_BARS_REQUIRED} 根（滿 25"
        " 根後啟用嚴格趨勢濾網）",
        flush=True,
    )
    return

  df = pd.DataFrame(bars)

  # 1. 指數移動平均線 (EMA 9 / EMA 21)
  df["ema9"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
  df["ema21"] = df["close"].ewm(span=EMA_SLOW, adjust=False).mean()

  # 2. 平均真實波幅 (ATR 14)
  prev_close = df["close"].shift(1)
  tr1 = df["high"] - df["low"]
  tr2 = (df["high"] - prev_close).abs()
  tr3 = (df["low"] - prev_close).abs()
  df["tr"] = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
  df["atr14"] = df["tr"].rolling(window=ATR_PERIOD).mean()

  # 3. 20 根均量 (Volume MA20)
  df["vol_ma20"] = df["volume"].rolling(window=VOL_MA_PERIOD).mean()

  # 4. 盤中 VWAP（依當日/當盤累計）
  typical_price = (df["high"] + df["low"] + df["close"]) / 3
  cum_vol = df["volume"].cumsum()
  df["vwap"] = (typical_price * df["volume"]).cumsum() / cum_vol.replace(
      0, float("nan")
  )

  curr = df.iloc[-1]  # 剛收完的完整 1 分 K 棒
  now_ts = time.time()
  now_tw = get_tw_now().strftime("%Y-%m-%d %H:%M:%S")

  # K 棒實體長度與指標數值
  candle_body = curr["close"] - curr["open"]
  atr = curr["atr14"]
  vwap = curr["vwap"]
  vol_ratio = curr["volume"] / curr["vol_ma20"] if curr["vol_ma20"] > 0 else 0

  if pd.isna(atr) or pd.isna(vwap) or atr <= 0:
    return

  print(
      f"📊 [K棒收盤 {curr['minute']}] 收:{curr['close']:.0f} |"
      f" EMA9:{curr['ema9']:.0f} / EMA21:{curr['ema21']:.0f} | VWAP:{vwap:.0f} |"
      f" 實體:{candle_body:+.0f} (門檻±{ATR_MULTIPLIER*atr:.1f}) |"
      f" 量:{curr['volume']} ({vol_ratio:.2f}x)",
      flush=True,
  )

  # 【多頭趨勢確認】：EMA9 > EMA21 + 收盤價 > VWAP + 實體長紅 > 1.5*ATR + 爆量 >= 1.8x 均量
  is_bull_trend = (
      curr["ema9"] > curr["ema21"]
      and curr["close"] > vwap
      and candle_body > (ATR_MULTIPLIER * atr)
      and vol_ratio >= VOL_MULTIPLIER
  )

  # 【空頭趨勢確認】：EMA9 < EMA21 + 收盤價 < VWAP + 實體長黑 < -1.5*ATR + 爆量 >= 1.8x 均量
  is_bear_trend = (
      curr["ema9"] < curr["ema21"]
      and curr["close"] < vwap
      and candle_body < -(ATR_MULTIPLIER * atr)
      and vol_ratio >= VOL_MULTIPLIER
  )

  if is_bull_trend and (now_ts - last_alert_time["BULL"] > COOLDOWN_SECONDS):
    last_alert_time["BULL"] = now_ts
    msg = (
        f"🚀 <b>【台指期 多頭趨勢發動】</b>\n"
        f"合約：{symbol}\n"
        f"收盤價：<b>{curr['close']:,.0f}</b> 點 (VWAP: {vwap:,.0f})\n"
        f"均線：EMA9 {curr['ema9']:,.0f} > EMA21 {curr['ema21']:,.0f}\n"
        f"K棒實體：{candle_body:+.0f} 點 (ATR14: {atr:.1f})\n"
        f"量能倍數：{vol_ratio:.1f}x 均量 ({curr['volume']:,} 口)\n"
        f"台灣時間：{now_tw}"
    )
    send_telegram_alert(msg)

  elif is_bear_trend and (now_ts - last_alert_time["BEAR"] > COOLDOWN_SECONDS):
    last_alert_time["BEAR"] = now_ts
    msg = (
        f"🔻 <b>【台指期 空頭趨勢發動】</b>\n"
        f"合約：{symbol}\n"
        f"收盤價：<b>{curr['close']:,.0f}</b> 點 (VWAP: {vwap:,.0f})\n"
        f"均線：EMA9 {curr['ema9']:,.0f} < EMA21 {curr['ema21']:,.0f}\n"
        f"K棒實體：{candle_body:+.0f} 點 (ATR14: {atr:.1f})\n"
        f"量能倍數：{vol_ratio:.1f}x 均量 ({curr['volume']:,} 口)\n"
        f"台灣時間：{now_tw}"
    )
    send_telegram_alert(msg)


# ================= 6. 主監控迴圈（即時合成 1 分 K 棒） =================
def run_monitor():
  bars, last_alert_time = load_bars_cache()
  current_bar = None
  current_market_type = None
  prev_total_vol = None

  start_ts = time.time()
  start_str = get_tw_now().strftime("%Y-%m-%d %H:%M:%S")
  print(
      f"🚀 [{start_str} 台灣時間] 多重濾網監控啟動 (EMA9/21 + VWAP + ATR14 +"
      " VolMA20)...",
      flush=True,
  )

  while (time.time() - start_ts) < RUN_DURATION:
    price, contract, total_vol, market_type = get_txf_realtime_data()
    now_dt = get_tw_now()
    minute_key = now_dt.strftime("%Y-%m-%d %H:%M")

    if price is not None:
      # 換盤（日盤 ↔ 夜盤）時重置 VWAP/K 棒快取
      if current_market_type is not None and market_type != current_market_type:
        bars = []
        current_bar = None
        prev_total_vol = total_vol
      current_market_type = market_type

      # 計算這 3 秒內新增的成交口數
      if prev_total_vol is None or total_vol < prev_total_vol:
        delta_vol = 0
      else:
        delta_vol = total_vol - prev_total_vol
      prev_total_vol = total_vol

      if current_bar is None:
        current_bar = {
            "minute": minute_key,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": delta_vol,
        }
      elif current_bar["minute"] == minute_key:
        # 仍在同一分鐘內，更新高低收與量
        current_bar["high"] = max(current_bar["high"], price)
        current_bar["low"] = min(current_bar["low"], price)
        current_bar["close"] = price
        current_bar["volume"] += delta_vol
      else:
        # 跨分：將上一根完整的 1 分 K 棒存入陣列並進行嚴格指標判斷
        bars.append(current_bar)
        evaluate_trend_signal(bars, contract, last_alert_time)
        save_bars_cache(bars, last_alert_time)

        # 開啟新的一根 1 分 K 棒
        current_bar = {
            "minute": minute_key,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": delta_vol,
        }

      print(
          f"[{now_dt.strftime('%H:%M:%S')}] {contract} 現價: {price:,.0f} |"
          f" 本分累計量: {current_bar['volume']}口 | 已有K棒: {len(bars)}根",
          flush=True,
      )
    else:
      print(
          f"[{now_dt.strftime('%H:%M:%S')}] 目前無最新成交報價（休市或盤前）",
          flush=True,
      )

    time.sleep(POLL_INTERVAL)

  # 結束前保存一次快取
  save_bars_cache(bars, last_alert_time)


if __name__ == "__main__":
  run_monitor()
