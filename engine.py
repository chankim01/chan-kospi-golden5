# -*- coding: utf-8 -*-
"""
코스피 골든크로스 5 - 분석 엔진
실제 거래소 데이터를 읽어 조건에 맞는 종목을 고르고, 규칙 기반 매수/관망/매도 판정을 만든다.
화면(app.py)과 분리되어 있어 PC 콘솔에서도 단독 실행 가능: python engine.py
"""
import datetime as dt
import io
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import requests

# ───────────── 조건 (여기 숫자만 바꾸면 기준이 바뀝니다) ─────────────
MIN_MARKET_CAP = 20e12      # 시가총액 20조 원
MIN_TRADE_VALUE = 100e8     # 거래대금 100억 원
MIN_VOLUME = 100_000        # 거래량 10만 주
# ETF·ETN 제외 규칙 (종목명 기준). 브랜드명 뒤에 공백이 있는 경우만 잡아서 'HK이노엔' 같은 일반 종목은 살립니다.
ETF_NAME_RE = re.compile(r"^(KODEX|TIGER|ACE|KBSTAR|ARIRANG|HANARO|SOL|RISE|KOSEF|TIMEFOLIO|WOORI|KIWOOM|PLUS|HK)\s"
                         r"|인버스|레버리지|ETN", re.IGNORECASE)
CROSS_LOOKBACK = 5          # 최근 며칠 안의 상향 돌파를 인정할지
SPIKE_RATIO = 3.0           # 20일 평균 대비 이 배수 이상이면 '폭증'
TOP_N = 5
HISTORY_DAYS = 5 * 365 + 40  # 차트 5년 보기용 달력일

PRIORITY_SECTORS = {
    "005930": "반도체", "000660": "반도체", "042700": "반도체", "009150": "반도체·전자부품",
    "018260": "IT·사이버보안", "035420": "IT·플랫폼", "035720": "IT·플랫폼",
    "373220": "배터리", "006400": "배터리·전고체", "051910": "배터리 소재",
    "003670": "배터리 소재", "005490": "배터리 소재(리튬)", "096770": "배터리",
    "066970": "배터리 소재", "011790": "배터리 소재",
    "207940": "바이오", "068270": "바이오", "000100": "바이오", "128940": "바이오",
    "326030": "바이오", "302440": "바이오", "196170": "바이오",
    "034020": "환경·에너지", "009830": "환경·태양광", "010120": "전력·에너지",
    "267260": "전력·에너지", "298040": "전력·에너지",
}
NAME_KEYWORDS = {"반도체": "반도체", "하이닉스": "반도체", "바이오": "바이오", "셀트리온": "바이오",
                 "제약": "바이오", "약품": "바이오", "에너지": "에너지", "퓨처엠": "배터리 소재",
                 "SDS": "IT·사이버보안"}

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36",
      "Accept-Language": "ko-KR,ko;q=0.9", "Referer": "https://finance.naver.com/"}
DEBUG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "진단")


def save_debug(name, text):
    """실패한 응답을 진단 폴더에 저장 (원인 확인용)."""
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(os.path.join(DEBUG_DIR, name), "w", encoding="utf-8") as f:
            f.write(str(text)[:200000])
    except Exception:  # noqa: BLE001
        pass


def num(x):
    """'55,000' / '-1.2' / 55000 → float"""
    if x is None:
        return np.nan
    if isinstance(x, (int, float)):
        return float(x)
    t = re.sub(r"[^\d.\-]", "", str(x))
    try:
        return float(t) if t not in ("", "-", ".") else np.nan
    except ValueError:
        return np.nan


def hangeul_won(t):
    """'412조 3,456억' → 원 단위"""
    if not t:
        return np.nan
    jo = re.search(r"([\d,]+)\s*조", t)
    eok = re.search(r"([\d,]+)\s*억", t)
    v = (num(jo.group(1)) * 1e12 if jo else 0) + (num(eok.group(1)) * 1e8 if eok else 0)
    return v or np.nan


def pick(d, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def sector_of(code, name):
    if code in PRIORITY_SECTORS:
        return PRIORITY_SECTORS[code]
    for kw, sec in NAME_KEYWORDS.items():
        if kw in str(name):
            return sec
    return ""


# ═════════════════════════════ 데이터 출처 ═════════════════════════════
class KrxSource:
    """1순위: 한국거래소 정보데이터시스템 (pykrx)."""
    label = "한국거래소(KRX)"

    def __init__(self):
        from pykrx import stock
        self.s = stock

    def latest_date(self):
        return self.s.get_nearest_business_day_in_a_week()

    def snapshot(self, date, market="KOSPI"):
        cap = self.s.get_market_cap_by_ticker(date, market=market)
        if cap is None or cap.empty or cap["시가총액"].sum() == 0:
            raise RuntimeError("KRX 시가총액 데이터가 비어 있음")
        cap = cap.rename(columns={"종가": "close", "시가총액": "marcap", "거래량": "volume", "거래대금": "amount"})
        cap.index.name = "code"
        big = cap[cap["marcap"] >= 1e12].copy()   # 이름 조회를 줄이기 위해 1조 미만은 미리 제외
        big["name"] = [self.s.get_market_ticker_name(c) for c in big.index]
        return big[["name", "close", "marcap", "volume", "amount"]]

    def fundamentals(self, date, market="KOSPI"):
        f = self.s.get_market_fundamental_by_ticker(date, market=market)
        f.index.name = "code"
        return f[["BPS", "PER", "PBR", "EPS", "DIV"]]

    def history(self, code, start, end):
        df = self.s.get_market_ohlcv_by_date(start, end, code)
        df = df.rename(columns={"시가": "open", "고가": "high", "저가": "low", "종가": "close",
                                "거래량": "volume", "거래대금": "amount"})
        if "amount" not in df.columns or df["amount"].sum() == 0:
            df["amount"] = df["close"] * df["volume"]
        return df[["open", "high", "low", "close", "volume", "amount"]]


class NaverSource:
    """2순위: 네이버 증권 시가총액 순위 + 일봉 (KRX 접속이 안 될 때)."""
    label = "네이버 증권"

    def latest_date(self):
        return dt.date.today().strftime("%Y%m%d")

    def snapshot(self, date, market="KOSPI"):
        errors = []
        for fn in (lambda: self._snapshot_mobile(market), lambda: self._snapshot_html(market)):
            try:
                out = fn()
                out = out.dropna(subset=["close", "marcap"])
                if len(out) >= 10 and out["marcap"].max() > 1e12:   # 정상 데이터 확인
                    per = out["PER"] if "PER" in out.columns else pd.Series(dtype=float)
                    self._per = pd.concat([getattr(self, "_per", pd.Series(dtype=float)), per])
                    return out[["name", "close", "marcap", "volume", "amount"]]
                errors.append(f"{fn.__name__}: 데이터 형식이 예상과 다름({len(out)}행)")
            except Exception as e:  # noqa: BLE001
                errors.append(f"{fn.__name__}: {e}")
        raise RuntimeError(" / ".join(errors) + f"  (진단 파일: {DEBUG_DIR})")

    def _snapshot_mobile(self, market="KOSPI"):
        """네이버 모바일 증권 시가총액 순위 (JSON)."""
        rows = []
        for page in (1, 2, 3):
            url = f"https://m.stock.naver.com/api/stocks/marketValue/{market}?page={page}&pageSize=60"
            r = requests.get(url, headers=UA, timeout=10)
            try:
                data = r.json()
            except ValueError:
                save_debug("naver_mobile.txt", f"status={r.status_code}\n{r.text}")
                raise RuntimeError(f"JSON 아님(status {r.status_code})")
            items = data.get("stocks") if isinstance(data, dict) else data
            if not items:
                save_debug("naver_mobile.txt", json.dumps(data, ensure_ascii=False)[:20000])
                raise RuntimeError("종목 목록 없음")
            for it in items:
                code = pick(it, "itemCode", "reutersCode", "code")
                if not code or not re.fullmatch(r"\d{6}", str(code)[:6]):
                    continue
                if str(pick(it, "stockEndType", "stockType") or "").lower() == "etf":   # 네이버가 ETF로 표시한 경우 제외
                    continue
                close = num(pick(it, "closePrice", "nowVal", "currentPrice"))
                vol = num(pick(it, "accumulatedTradingVolume", "tradingVolume", "volume"))
                cap = hangeul_won(pick(it, "marketValueHangeul", "marketValueFullHangeul"))
                if pd.isna(cap):
                    mv = num(pick(it, "marketValue", "marketSum"))
                    cap = mv * 1e8 if mv < 1e10 else mv   # 억 단위면 환산
                rows.append({"code": str(code)[:6], "name": pick(it, "stockName", "itemName", "name"),
                             "close": close, "marcap": cap, "volume": vol, "amount": close * vol})
        if not rows:
            raise RuntimeError("파싱된 종목 없음")
        return pd.DataFrame(rows).drop_duplicates("code").set_index("code")

    def _snapshot_html(self, market="KOSPI"):
        """finance.naver.com 시가총액 페이지를 직접 해석 (표 읽기 라이브러리 없이)."""
        rows = []
        sosok = 0 if market == "KOSPI" else 1
        for page in (1, 2, 3):
            url = f"https://finance.naver.com/sise/sise_market_sum.naver?sosok={sosok}&page={page}"
            r = requests.get(url, headers=UA, timeout=10)
            r.encoding = "euc-kr"
            html = r.text
            heads = [re.sub(r"<[^>]+>|\s", "", h) for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]
            trs = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
            body = [t for t in trs if 'class="tltle"' in t]
            if not body:
                save_debug(f"naver_html_p{page}.txt", f"status={r.status_code}\n{html}")
                raise RuntimeError(f"종목 행 없음(status {r.status_code})")
            nums_heads = [h for h in heads if h not in ("N", "종목명", "토론실", "")]
            def col(name):
                return nums_heads.index(name) if name in nums_heads else None
            i_px, i_cap, i_vol, i_per = col("현재가"), col("시가총액"), col("거래량"), col("PER")
            for t in body:
                m = re.search(r'code=(\d{6})"[^>]*class="tltle">([^<]+)<', t)
                cells = [re.sub(r"<[^>]+>|\s", "", c) for c in re.findall(r'<td class="number"[^>]*>(.*?)</td>', t, re.S)]
                if not m or i_px is None or i_cap is None or len(cells) <= max(i_px, i_cap):
                    continue
                close = num(cells[i_px])
                vol = num(cells[i_vol]) if i_vol is not None and i_vol < len(cells) else np.nan
                rows.append({"code": m.group(1), "name": m.group(2).strip(), "close": close,
                             "marcap": num(cells[i_cap]) * 1e8, "volume": vol, "amount": close * vol,
                             "PER": num(cells[i_per]) if i_per is not None and i_per < len(cells) else np.nan})
        if not rows:
            raise RuntimeError("파싱된 종목 없음")
        return pd.DataFrame(rows).drop_duplicates("code").set_index("code")

    def fundamentals(self, date, market="KOSPI"):
        f = pd.DataFrame({"PER": getattr(self, "_per", pd.Series(dtype=float))})
        f = f[~f.index.duplicated()]
        for c in ["BPS", "PBR", "EPS", "DIV"]:
            f[c] = np.nan
        return f

    def history(self, code, start, end):
        errors = []
        for fn in (self._hist_fchart, self._hist_api):
            try:
                df = fn(code, start, end)
                df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end) + pd.Timedelta(days=1))]
                if len(df) >= 70:
                    df["amount"] = df["close"] * df["volume"]
                    return df[["open", "high", "low", "close", "volume", "amount"]]
                errors.append(f"{fn.__name__}: {len(df)}일치뿐")
            except Exception as e:  # noqa: BLE001
                errors.append(f"{fn.__name__}: {e}")
        raise RuntimeError(" / ".join(errors))

    def _hist_fchart(self, code, start, end):
        n = int((pd.Timestamp(end) - pd.Timestamp(start)).days * 0.7) + 30
        url = f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count={n}&requestType=0"
        r = requests.get(url, headers=UA, timeout=10)
        rows = re.findall(r'<item data="([^"]+)"', r.text)
        if not rows:
            save_debug(f"naver_fchart_{code}.txt", f"status={r.status_code}\n{r.text}")
            raise RuntimeError("일봉 없음")
        recs = []
        for row in rows:
            d, o, h, l, c, v = row.split("|")[:6]
            recs.append((pd.Timestamp(d), num(o), num(h), num(l), num(c), num(v)))
        return pd.DataFrame(recs, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")

    def _hist_api(self, code, start, end):
        url = (f"https://api.stock.naver.com/chart/domestic/item/{code}/day"
               f"?startDateTime={start}0000&endDateTime={end}2359")
        r = requests.get(url, headers=UA, timeout=10)
        data = r.json()
        items = data if isinstance(data, list) else (data.get("priceInfos") or data.get("items") or [])
        recs = []
        for it in items:
            d = pick(it, "localDate", "localTradedAt", "date")
            if not d:
                continue
            recs.append((pd.Timestamp(str(d)[:10].replace("-", "")),
                         num(pick(it, "openPrice", "open")), num(pick(it, "highPrice", "high")),
                         num(pick(it, "lowPrice", "low")), num(pick(it, "closePrice", "close")),
                         num(pick(it, "accumulatedTradingVolume", "volume"))))
        if not recs:
            save_debug(f"naver_api_{code}.txt", r.text)
            raise RuntimeError("일봉 없음")
        return pd.DataFrame(recs, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")


def naver_fundamental(code):
    """네이버 종목 페이지의 PER·EPS·PBR·배당수익률 (KRX 지표가 없을 때)."""
    r = requests.get(f"https://finance.naver.com/item/main.naver?code={code}", headers=UA, timeout=8)
    r.encoding = "euc-kr"
    out = {}
    for key, eid in (("PER", "_per"), ("EPS", "_eps"), ("PBR", "_pbr"), ("DIV", "_dvr")):
        m = re.search(rf'<em id="{eid}">([-\d.,]+)</em>', r.text)
        out[key] = float(m.group(1).replace(",", "")) if m else np.nan
    return out


def market_open(now=None):
    """한국 정규장(평일 09:00~15:30, 한국시간) 여부."""
    now = now or pd.Timestamp.now(tz="Asia/Seoul")
    return now.weekday() < 5 and dt.time(9, 0) <= now.time() <= dt.time(15, 30)


def _try(funcs, what):
    errors = []
    for label, fn in funcs:
        try:
            out = fn()
            if out is None or (hasattr(out, "empty") and out.empty):
                raise RuntimeError("빈 데이터")
            return label, out
        except Exception as e:  # noqa: BLE001
            errors.append(f"{label}: {e}")
    raise RuntimeError(f"{what} 가져오지 못했습니다.\n" + "\n".join(errors))


class Data:
    """장중에는 네이버 실시간 시세 우선, 장 마감 후에는 한국거래소 확정 데이터 우선."""

    def __init__(self):
        self.live = market_open()
        self.krx = self.naver = None
        try:
            if not (os.environ.get("KRX_ID") and os.environ.get("KRX_PW")):
                raise RuntimeError("KRX 로그인 정보 없음 → 네이버 데이터 사용")
            self.krx = KrxSource()
        except Exception:  # noqa: BLE001
            pass
        self.naver = NaverSource()
        self.date = None
        if self.krx:
            try:
                self.date = self.krx.latest_date()
            except Exception:  # noqa: BLE001  (KRX 로그인 없음·접속 불가 → 네이버로)
                self.krx = None
        if not self.date:
            today = pd.Timestamp.now(tz="Asia/Seoul")
            while today.weekday() >= 5:
                today -= pd.Timedelta(days=1)
            self.date = today.strftime("%Y%m%d")

    def snapshot(self, market="KOSPI"):
        order = [("네이버 증권(실시간)", lambda: self.naver.snapshot(self.date, market))]
        if self.krx:
            krx = ("한국거래소(KRX)", lambda: self.krx.snapshot(self.date, market))
            order = order + [krx] if self.live else [krx] + order
        return _try(order, "시세 데이터를")

    def fundamentals(self, market="KOSPI"):
        funcs = []
        if self.krx:
            d = pd.Timestamp(self.date)
            for back in range(0, 6):     # 장중엔 당일 값이 비어 있어 직전 거래일로
                ds = (d - pd.Timedelta(days=back)).strftime("%Y%m%d")
                funcs.append((f"KRX {ds}", lambda ds=ds: self.krx.fundamentals(ds, market).replace(0, np.nan).dropna(how="all")))
        funcs.append(("네이버", lambda: self.naver.fundamentals(self.date, market)))
        try:
            return _try(funcs, "투자지표를")[1]
        except Exception:  # noqa: BLE001
            return pd.DataFrame()

    def history(self, code, start, live_row=None):
        funcs = []
        if self.krx:
            funcs.append(("KRX", lambda: self.krx.history(code, start, self.date)))
        funcs.append(("네이버", lambda: self.naver.history(code, start, self.date)))
        h = _try(funcs, "일봉을")[1]
        if live_row is not None and self.live:   # 오늘 실시간 값을 마지막 봉에 반영
            today = pd.Timestamp(dt.date.today())
            c, v = live_row["close"], live_row["volume"]
            if h.index[-1].normalize() == today:
                h.loc[h.index[-1], ["close", "volume", "amount"]] = [c, v, live_row["amount"]]
                h.loc[h.index[-1], "high"] = max(h["high"].iloc[-1], c)
                h.loc[h.index[-1], "low"] = min(h["low"].iloc[-1], c)
            else:
                h.loc[today] = [c, c, c, c, v, live_row["amount"]]
        return h


# ═════════════════════════════ 뉴스 ═════════════════════════════
def fetch_news(name, limit=4):
    """구글 뉴스 RSS (키 불필요). 실패하면 빈 목록."""
    q = urllib.parse.quote(f"{name} 주가 when:3d")
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    try:
        r = requests.get(url, headers=UA, timeout=8)
        root = ET.fromstring(r.content)
    except Exception:  # noqa: BLE001
        return []
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        pub = it.findtext("pubDate") or ""
        try:
            when = pd.Timestamp(pub).tz_convert("Asia/Seoul").strftime("%m/%d %H:%M")
        except Exception:  # noqa: BLE001
            when = ""
        items.append({"title": title, "source": src, "when": when, "link": it.findtext("link") or ""})
        if len(items) >= limit:
            break
    return items


# ═════════════════════════════ 지표·신호 ═════════════════════════════
def add_indicators(h):
    h = h.copy()
    for k in (5, 20, 60):
        h[f"ma{k}"] = h["close"].rolling(k).mean()
    h["vma5"] = h["volume"].rolling(5).mean()
    h["vma20"] = h["volume"].rolling(20).mean()
    d = h["close"].diff()
    gain = d.clip(lower=0).rolling(14).mean()
    loss = (-d.clip(upper=0)).rolling(14).mean()
    h["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    return h


def cross_points(h, long_col):
    """5일선이 long_col 을 아래에서 위로 뚫은 날짜들."""
    diff = h["ma5"] - h[long_col]
    return h.index[(diff > 0) & (diff.shift(1) <= 0)]


def analyze(hist):
    h = add_indicators(hist).dropna(subset=["ma60", "vma20"])
    if len(h) < 15:
        return None
    last = h.iloc[-1]
    recent = h.index[-(CROSS_LOOKBACK):]
    cross20 = any(d in recent for d in cross_points(h, "ma20"))
    cross60 = any(d in recent for d in cross_points(h, "ma60"))
    above20, above60 = last["ma5"] > last["ma20"], last["ma5"] > last["ma60"]

    vol10 = h["volume"].iloc[-10:].astype(float).values
    slope = np.polyfit(np.arange(len(vol10)), vol10, 1)[0]
    vol_ratio = last["volume"] / last["vma20"] if last["vma20"] else np.nan
    vol_rising = last["vma5"] > last["vma20"] and slope > 0
    spike = vol_ratio >= SPIKE_RATIO
    gradual = vol_rising and not spike
    disparity = (last["close"] / last["ma20"] - 1) * 100     # 20일 이격도(%)
    dead20 = any(d in recent for d in h.index[((h["ma5"] - h["ma20"]) < 0) & ((h["ma5"] - h["ma20"]).shift(1) >= 0)])

    score = 0.0
    score += 3 if (cross20 and cross60) else 2 if (cross20 or cross60) else 0
    score += 1 if (above20 and above60) else 0
    score += 2 if gradual else (0.5 if vol_rising else 0)
    score -= 1 if spike else 0
    score += 1 if last["close"] > last["ma60"] else 0
    core = above20 and above60 and (cross20 or cross60) and gradual

    sig = []
    if cross20: sig.append("5일선 20일선 상향 돌파")
    if cross60: sig.append("5일선 60일선 상향 돌파")
    if above20 and above60 and not (cross20 or cross60): sig.append("5일선이 20·60일선 위 유지")
    if gradual: sig.append("거래량 완만한 증가")
    if spike: sig.append(f"거래량 폭증({vol_ratio:.1f}배)")
    return {"score": score, "core": bool(core), "cross20": cross20, "cross60": cross60,
            "above20": bool(above20), "above60": bool(above60), "gradual": bool(gradual),
            "spike": bool(spike), "vol_ratio": vol_ratio, "disparity": disparity,
            "rsi": last["rsi"], "dead20": dead20, "below60": last["close"] < last["ma60"],
            "signals": sig}


def verdict(a, f):
    """규칙 기반 판정. 반환: (판정, 근거 목록, 위험요인 목록)"""
    pros, cons = [], []
    per = f.get("PER", np.nan)
    pbr = f.get("PBR", np.nan)

    if a["cross20"] and a["cross60"]: pros.append("5일선이 20일·60일선을 모두 뚫고 올라감")
    elif a["cross20"] or a["cross60"]: pros.append("5일선이 " + ("20일선" if a["cross20"] else "60일선") + "을 상향 돌파")
    if a["gradual"]: pros.append(f"거래량이 서서히 증가 (20일 평균 대비 {a['vol_ratio']:.1f}배)")
    if pd.notna(per) and 0 < per <= 15: pros.append(f"PER {per:.1f}배로 부담 적은 수준")
    if pd.notna(pbr) and 0 < pbr <= 1.2: pros.append(f"PBR {pbr:.2f}배로 자산가치 대비 저평가")

    if a["spike"]: cons.append(f"거래량이 평소의 {a['vol_ratio']:.1f}배로 급증 — 단기 과열 가능")
    if a["disparity"] >= 10: cons.append(f"주가가 20일선보다 {a['disparity']:.1f}% 높아 추격 매수 부담")
    if pd.notna(a["rsi"]) and a["rsi"] >= 70: cons.append(f"RSI {a['rsi']:.0f}로 과매수 구간")
    if pd.notna(per) and per <= 0: cons.append("적자(PER 음수) 기업")
    if pd.notna(per) and per >= 40: cons.append(f"PER {per:.0f}배로 고평가 부담")
    if a["dead20"]: cons.append("최근 5일선이 20일선 아래로 내려간 적 있음(데드크로스)")
    if a["below60"]: cons.append("주가가 60일선 아래")

    sell = (a["below60"] or a["dead20"]) and not a["above20"]
    if sell:
        v = "매도"
    elif a["core"] and len(cons) == 0:
        v = "매수"
    elif a["core"] and len(cons) == 1 and not a["spike"]:
        v = "매수"
    else:
        v = "관망"
    return v, pros or ["뚜렷한 긍정 신호 없음"], cons or ["특이 위험 신호 없음"]


# ═════════════════════════════ 메인 스캔 ═════════════════════════════
MARKET_LABEL = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}


def scan(progress=None, with_news=True, data=None, markets=("KOSPI",), min_cap=20e12):
    t0 = time.time()
    data = data or Data()
    markets = tuple(markets)
    parts, src_label = [], ""
    for m in markets:
        src_label, snap_m = data.snapshot(m)
        snap_m = snap_m.copy()
        snap_m["market"] = m
        parts.append(snap_m)
    snap = pd.concat(parts)
    snap = snap[~snap.index.duplicated()]
    snap = snap[~snap["name"].astype(str).str.contains(ETF_NAME_RE)]   # ETF·ETN 제외
    date = data.date
    big = snap[snap["marcap"] >= min_cap]
    pool = big[(big["amount"] >= MIN_TRADE_VALUE) & (big["volume"] >= MIN_VOLUME)]
    fund = pd.concat([data.fundamentals(m) for m in markets])
    fund = fund[~fund.index.duplicated()]
    start = (pd.Timestamp(date) - pd.Timedelta(days=HISTORY_DAYS)).strftime("%Y%m%d")
    rows, hists, hist_errors = [], {}, []
    for i, (code, r) in enumerate(pool.iterrows()):
        if progress: progress(i / max(len(pool), 1), f"{r['name']} 분석 중…")
        try:
            hist = data.history(code, start, r)
        except Exception as e:  # noqa: BLE001
            hist_errors.append(f"{r['name']}: {e}")
            continue
        a = analyze(hist)
        if a is None:
            continue
        sec = sector_of(code, r["name"])
        a["score"] += 1 if sec else 0
        f = fund.loc[code].to_dict() if code in fund.index else {}
        if pd.isna(f.get("PBR", np.nan)) or pd.isna(f.get("EPS", np.nan)):
            try:
                nf = naver_fundamental(code)
                f = {**f, **{k: v for k, v in nf.items() if pd.isna(f.get(k, np.nan))}}
                if pd.isna(f.get("BPS", np.nan)) and f.get("PBR"):
                    f["BPS"] = r["close"] / f["PBR"]
            except Exception:  # noqa: BLE001
                pass
        v, pros, cons = verdict(a, f)
        rows.append({"code": code, "name": r["name"], "sector": sec or "기타", "market": MARKET_LABEL.get(r["market"], r["market"]), "close": r["close"],
                     "marcap": r["marcap"], "volume": r["volume"], "amount": r["amount"],
                     "PER": f.get("PER", np.nan), "PBR": f.get("PBR", np.nan), "EPS": f.get("EPS", np.nan),
                     "BPS": f.get("BPS", np.nan), "DIV": f.get("DIV", np.nan),
                     "verdict": v, "pros": pros, "cons": cons, **a})
        hists[code] = hist

    if not rows and hist_errors:
        raise RuntimeError("일봉(과거 시세)을 가져오지 못했습니다. " + hist_errors[0] + f"  (진단 파일: {DEBUG_DIR})")
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(["core", "score", "amount"], ascending=False).reset_index(drop=True)
    top = df.head(TOP_N).copy()
    if with_news and not top.empty:
        top["news"] = [fetch_news(n) for n in top["name"]]
    elif not top.empty:
        top["news"] = [[] for _ in range(len(top))]
    return {"source": src_label, "live": data.live, "date": date, "run_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "market_label": " + ".join(MARKET_LABEL.get(m, m) for m in markets), "min_cap": min_cap,
            "n_all": len(snap), "n_big": len(big), "n_pool": len(pool), "n_core": int(df["core"].sum()) if not df.empty else 0,
            "top": top, "all": df, "hists": {c: hists[c] for c in top["code"]} if not top.empty else {},
            "elapsed": time.time() - t0}


def claude_prompt(res):
    """채팅창에 붙여넣을 상담용 요약문."""
    L = [f"아래는 {res['date']} {res.get('market_label', '코스피')} 스크리너 결과입니다 (데이터: {res['source']}, 실행 {res['run_at']}).",
         f"조건: 시총 {res.get('min_cap', 20e12)/1e12:.0f}조↑, 거래대금 100억↑, 거래량 10만주↑, 5일선이 20·60일선 상향 돌파, 거래량 완만 증가.",
         "각 종목에 대해 지금 매수·관망·매도 중 무엇이 나을지, 근거와 위험요인을 함께 자세히 의견 주세요.", ""]
    for i, r in enumerate(res["top"].itertuples(), 1):
        L.append(f"[{i}] {r.name}({r.code}) / {r.market} / {r.sector} / 규칙 판정: {r.verdict}")
        L.append(f"  현재가 {r.close:,.0f}원, 시총 {r.marcap/1e12:,.1f}조, 거래대금 {r.amount/1e8:,.0f}억, "
                 f"거래량 20일평균 대비 {r.vol_ratio:.1f}배, 20일 이격도 {r.disparity:+.1f}%, RSI {fmt(r.rsi,0)}")
        L.append(f"  PER {fmt(r.PER)} / PBR {fmt(r.PBR)} / EPS {fmt(r.EPS,0)} / BPS {fmt(r.BPS,0)} / 배당 {fmt(r.DIV)}%")
        L.append(f"  신호: {', '.join(r.signals) or '-'}")
        for n in r.news[:3]:
            L.append(f"  뉴스: {n['title']} ({n['source']} {n['when']})")
        L.append("")
    return "\n".join(L)


def fmt(v, d=2):
    return "N/A" if v is None or pd.isna(v) else f"{v:,.{d}f}"


if __name__ == "__main__":
    res = scan(progress=lambda p, m: print(f"\r{p*100:5.1f}% {m}        ", end=""))
    print(f"\n데이터 {res['source']} / 기준일 {res['date']} / 시총20조↑ {res['n_big']} → 1차통과 {res['n_pool']} → 조건충족 {res['n_core']}")
    print(claude_prompt(res))
