# --- 參數設定（可直接調整） ---
ONE_MIN_MOVE = 50       # 1 分鐘漲跌門檻 (點)
FIVE_MIN_MOVE = 100     # 5 分鐘漲跌門檻 (點)
VOL_MULT = 1.3          # 成交量倍數 (建議 1.2 ~ 1.5)
COOLDOWN_SEC = 120      # 同方向通知冷卻時間 (秒)，避免連續洗版
EXTREME_1M = 80         # 極端 1 分波動 (免等爆量直接響)
EXTREME_5M = 150        # 極端 5 分波動 (免等爆量直接響)

def check_alert(bars, last_alert_time):
    """
    bars: list of dict, 每根為 1 分 K，格式需含 'close' 與 'volume'
    至少需要 2 根即可開始判斷 1 分鐘波動；有 6 根可判斷 5 分鐘波動
    """
    import time
    now = time.time()
    if len(bars) < 2:
        return None, last_alert_time

    curr = bars[-1]
    prev_1m = bars[-2]
    diff_1m = curr["close"] - prev_1m["close"]

    # 計算均量（用已有的 K 棒計算，最多取前 20 根，不用等滿 25 根才啟動）
    vol_history = [b["volume"] for b in bars[:-1][-20:] if b["volume"] > 0]
    avg_vol_1m = sum(vol_history) / len(vol_history) if vol_history else 0
    vol_ratio_1m = (curr["volume"] / avg_vol_1m) if avg_vol_1m > 0 else 1.0

    # 檢查 5 分鐘波動與量能
    diff_5m = 0
    vol_ratio_5m = 1.0
    if len(bars) >= 6:
        diff_5m = curr["close"] - bars[-6]["close"]
        vol_5m_curr = sum(b["volume"] for b in bars[-5:])
        # 用更早的 5 分鐘平均量比較（若 K 棒夠多）
        if len(bars) >= 11:
            prev_5m_vols = [sum(b["volume"] for b in bars[i:i+5]) for i in range(-10, -5, 5)]
            avg_vol_5m = sum(prev_5m_vols) / len(prev_5m_vols) if prev_5m_vols else 0
            vol_ratio_5m = (vol_5m_curr / avg_vol_5m) if avg_vol_5m > 0 else 1.0

    # 判斷方向與觸發條件
    direction = None
    reason = ""

    if abs(diff_1m) >= EXTREME_1M:
        direction = "UP" if diff_1m > 0 else "DOWN"
        reason = f"🔥 1分極端波動 {diff_1m:+.0f} 點（量比 {vol_ratio_1m:.1f}x）"
    elif abs(diff_1m) >= ONE_MIN_MOVE and vol_ratio_1m >= VOL_MULT:
        direction = "UP" if diff_1m > 0 else "DOWN"
        reason = f"🚨 1分急{'漲' if diff_1m > 0 else '跌'} {diff_1m:+.0f} 點（量比 {vol_ratio_1m:.1f}x）"
    elif abs(diff_5m) >= EXTREME_5M:
        direction = "UP" if diff_5m > 0 else "DOWN"
        reason = f"🔥 5分極端波動 {diff_5m:+.0f} 點（5分量比 {vol_ratio_5m:.1f}x）"
    elif abs(diff_5m) >= FIVE_MIN_MOVE and vol_ratio_5m >= VOL_MULT:
        direction = "UP" if diff_5m > 0 else "DOWN"
        reason = f"⚠️ 5分急{'漲' if diff_5m > 0 else '跌'} {diff_5m:+.0f} 點（5分量比 {vol_ratio_5m:.1f}x）"

    if not direction:
        return None, last_alert_time

    # 冷卻檢查（同方向 COOLDOWN_SEC 秒內不重複洗版）
    last_ts = last_alert_time.get(direction, 0)
    if now - last_ts < COOLDOWN_SEC:
        return None, last_alert_time

    last_alert_time[direction] = now
    msg = f"{reason}\n現價：{curr['close']:.0f}（1分前：{prev_1m['close']:.0f}）"
    return msg, last_alert_time
