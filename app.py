# -*- coding: utf-8 -*-
"""
코스피 골든크로스 5 - 모바일 웹앱
실행:  streamlit run app.py --server.address 0.0.0.0
PC 브라우저: http://localhost:8501   휴대폰(같은 와이파이): http://<PC의 IP>:8501
"""
import time

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import engine as E

st.set_page_config(page_title="코스피 골든크로스 5", page_icon="📈", layout="centered")

st.markdown("""
<style>
.block-container{padding-top:1.2rem;padding-bottom:3rem;max-width:860px}
h1{font-size:1.45rem!important;letter-spacing:-.02em;padding:0!important}
[data-testid="stToolbar"]{display:none}
.badge{display:inline-block;padding:3px 12px;border-radius:6px;color:#fff;font-weight:700;font-size:1rem}
.b-매수{background:#e3120b}.b-관망{background:#2e6f8e}.b-매도{background:#1f5fbf}
.kpi{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:#d4dce1;border:1px solid #d4dce1;margin:.4rem 0 .8rem}
.kpi div{background:var(--background-color,#fff);padding:6px 8px}
.kpi span{display:block;font-size:.78rem;opacity:.7}.kpi b{font-size:1rem;white-space:nowrap}
.px{font-size:1.6rem;font-weight:700}.up{color:#e3120b}.dn{color:#1f5fbf}
.small{font-size:.85rem;opacity:.75}
.news a{text-decoration:none}.news li{margin:.25rem 0}
</style>""", unsafe_allow_html=True)

PERIODS = {"1개월": 22, "6개월": 126, "1년": 250, "2년": 500, "5년": 1250}


MARKETS = {"코스피": ("KOSPI",), "코스닥": ("KOSDAQ",), "코스피+코스닥": ("KOSPI", "KOSDAQ")}
CAPS = {"1조 이상": 1e12, "5조 이상": 5e12, "10조 이상": 10e12, "20조 이상": 20e12, "30조 이상": 30e12, "50조 이상": 50e12}


@st.cache_data(ttl=90, show_spinner=False)
def run_scan(_stamp, markets, min_cap):
    bar = st.progress(0.0, "한국거래소·네이버 증권에서 실제 시세를 읽는 중…")
    res = E.scan(progress=lambda p, m: bar.progress(min(p, 1.0), m), markets=markets, min_cap=min_cap)
    bar.empty()
    return res


def fmt(v, d=2, unit=""):
    return "N/A" if v is None or pd.isna(v) else f"{v:,.{d}f}{unit}"


def make_chart(hist, days):
    h = E.add_indicators(hist)          # 이평선은 전체 기간으로 계산한 뒤 잘라서 표시
    h = h.iloc[-days:]
    up = h["close"] >= h["open"]
    col = np.where(up, "#e3120b", "#1f5fbf")
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.03,
                        row_heights=[0.6, 0.2, 0.2])
    fig.add_trace(go.Candlestick(x=h.index, open=h["open"], high=h["high"], low=h["low"], close=h["close"],
                                 increasing_line_color="#e3120b", increasing_fillcolor="#e3120b",
                                 decreasing_line_color="#1f5fbf", decreasing_fillcolor="#1f5fbf",
                                 name="주가", showlegend=False), 1, 1)
    for k, c in ((5, "#f28c28"), (20, "#2a9d5c"), (60, "#8a5cc2")):
        fig.add_trace(go.Scatter(x=h.index, y=h[f"ma{k}"], name=f"{k}일선", line=dict(color=c, width=1.6)), 1, 1)
    for col_name, c, nm in (("ma20", "#2a9d5c", "5↗20 돌파"), ("ma60", "#8a5cc2", "5↗60 돌파")):
        pts = [d for d in E.cross_points(h, col_name) if d in h.index]
        if pts:
            fig.add_trace(go.Scatter(x=pts, y=h.loc[pts, "low"] * 0.985, mode="markers", name=nm,
                                     marker=dict(symbol="triangle-up", size=11, color=c)), 1, 1)
    fig.add_trace(go.Bar(x=h.index, y=h["volume"], marker_color=col, name="거래량", showlegend=False), 2, 1)
    fig.add_trace(go.Scatter(x=h.index, y=h["vma20"], name="거래량 20일평균",
                             line=dict(color="gray", width=1), showlegend=False), 2, 1)
    fig.add_trace(go.Bar(x=h.index, y=h["amount"] / 1e8, marker_color="#8c8c8c", name="거래대금(억)",
                         showlegend=False), 3, 1)
    fig.add_hline(y=E.MIN_TRADE_VALUE / 1e8, line_dash="dot", line_color="#e3120b", line_width=1, row=3, col=1)
    fig.update_yaxes(title_text="주가", row=1, col=1, tickformat=",")
    fig.update_yaxes(title_text="거래량", row=2, col=1)
    fig.update_yaxes(title_text="대금(억)", row=3, col=1, tickformat=",")
    fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])], rangeslider_visible=False,
                     tickformat="%y.%m.%d" if days <= 130 else "%y.%m")
    fig.update_layout(height=580, margin=dict(l=4, r=4, t=48, b=8), hovermode="x unified",
                      legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0, font=dict(size=11)), dragmode="pan")
    return fig


def period_picker(key):
    opts = list(PERIODS)
    if hasattr(st, "segmented_control"):
        v = st.segmented_control("차트 기간", opts, default="6개월", key=key, label_visibility="collapsed")
        return v or "6개월"
    return st.radio("차트 기간", opts, index=1, horizontal=True, key=key, label_visibility="collapsed")


# ───────────────────────── 화면 ─────────────────────────
st.title("오늘의 코스피 골든크로스 5")
st.caption("거래대금 100억↑ · 거래량 10만주↑ · 5일선이 20·60일선 상향 돌파 · 거래량 완만 증가")

f1, f2 = st.columns([1, 1])
market_choice = f1.radio("시장", list(MARKETS), index=0, horizontal=True)
cap_choice = f2.selectbox("시가총액 기준", list(CAPS), index=0)

c1, c2 = st.columns([1, 1], vertical_alignment="center")
if c1.button("🔄 지금 시장 다시 읽기", width="stretch"):
    st.session_state["stamp"] = time.time()
auto = c2.toggle("장중 2분마다 자동 갱신", value=False)
st.session_state.setdefault("stamp", time.time())

try:
    res = run_scan(st.session_state["stamp"], MARKETS[market_choice], CAPS[cap_choice])
except Exception as e:  # noqa: BLE001
    st.error(f"실제 시장 데이터를 가져오지 못했습니다.\n\n{e}")
    st.stop()

if auto and res["live"] and hasattr(st, "fragment"):
    @st.fragment(run_every="120s")
    def _auto():
        if time.time() - st.session_state["stamp"] > 110:
            st.session_state["stamp"] = time.time()
            st.rerun()
    _auto()

state = "🟢 장중 실시간" if res["live"] else "⚪ 장 마감 기준"
st.markdown(f"<div class='small'>{state} · {res['market_label']} · 데이터 {res['source']} · 기준일 {res['date']} · 실행 {res['run_at']}<br>"
            f"시총 {cap_choice} {res['n_big']}종목 → 거래 기준 통과 {res['n_pool']}종목 → 모든 조건 충족 {res['n_core']}종목</div>",
            unsafe_allow_html=True)

top = res["top"]
if top.empty:
    st.warning("지금 조건을 통과한 종목이 없습니다.")
    st.stop()
if res["n_core"] < len(top):
    st.info(f"모든 조건을 충족한 종목은 {res['n_core']}개입니다. 나머지는 점수가 높은 '△ 근접' 종목입니다.")

tabs = st.tabs([f"{i}. {n}" for i, n in enumerate(top["name"], 1)])
for tab, r in zip(tabs, top.itertuples()):
    with tab:
        star = "★ 조건 충족" if r.core else "△ 근접"
        chg = ""
        hist = res["hists"][r.code]
        if len(hist) >= 2:
            p = (hist["close"].iloc[-1] / hist["close"].iloc[-2] - 1) * 100
            chg = f"<span class='{'up' if p >= 0 else 'dn'}'>{'▲' if p >= 0 else '▼'} {abs(p):.2f}%</span>"
        st.markdown(f"**{r.name}** <span class='small'>({r.code}) · {r.sector} · {star} · 점수 {r.score:.1f}</span><br>"
                    f"<span class='px'>{r.close:,.0f}원</span> {chg} &nbsp; <span class='badge b-{r.verdict}'>{r.verdict}</span>",
                    unsafe_allow_html=True)

        slot = st.empty()                                   # 차트 자리를 먼저 잡고
        days = PERIODS[period_picker(f"p_{r.code}")]        # 기간 버튼은 차트 밑에
        slot.plotly_chart(make_chart(hist, days), width="stretch", key=f"c_{r.code}",
                          config={"displayModeBar": False, "scrollZoom": True})

        st.markdown(f"""<div class='kpi'>
<div><span>PER</span><b>{fmt(r.PER, 1, '배')}</b></div><div><span>PBR</span><b>{fmt(r.PBR, 2, '배')}</b></div>
<div><span>EPS</span><b>{fmt(r.EPS, 0, '원')}</b></div><div><span>BPS</span><b>{fmt(r.BPS, 0, '원')}</b></div>
<div><span>배당수익률</span><b>{fmt(r.DIV, 2, '%')}</b></div><div><span>시가총액</span><b>{r.marcap/1e12:,.1f}조</b></div>
<div><span>거래대금</span><b>{r.amount/1e8:,.0f}억</b></div><div><span>거래량(20일평균比)</span><b>{r.vol_ratio:.1f}배</b></div>
<div><span>RSI · 20일 이격</span><b>{fmt(r.rsi, 0)} · {r.disparity:+.1f}%</b></div></div>""", unsafe_allow_html=True)

        st.markdown(f"##### 판정: {r.verdict}")
        st.markdown("**근거**\n" + "\n".join(f"- {x}" for x in r.pros))
        st.markdown("**위험요인**\n" + "\n".join(f"- {x}" for x in r.cons))

        st.markdown("##### 최근 뉴스 (3일)")
        if r.news:
            st.markdown("<ul class='news'>" + "".join(
                f"<li><a href='{n['link']}' target='_blank'>{n['title']}</a><br><span class='small'>{n['source']} {n['when']}</span></li>"
                for n in r.news) + "</ul>", unsafe_allow_html=True)
        else:
            st.caption("뉴스를 가져오지 못했습니다.")

st.divider()
with st.expander("💬 Claude와 자세히 상의하기 (복사해서 채팅에 붙여넣기)"):
    st.caption("오른쪽 위 복사 아이콘을 누른 뒤 Claude 채팅창에 붙여넣으면 종목별로 자세한 의견을 들을 수 있습니다.")
    st.code(E.claude_prompt(res), language=None)

with st.expander("📋 1차 통과 종목 전체 보기"):
    a = res["all"]
    if not a.empty:
        show = a[["name", "market", "sector", "verdict", "score", "core", "close", "amount", "vol_ratio", "PER", "PBR"]].copy()
        show["amount"] = (show["amount"] / 1e8).round(0)
        show.columns = ["종목", "시장", "섹터", "판정", "점수", "조건충족", "현재가", "거래대금(억)", "거래량배수", "PER", "PBR"]
        st.dataframe(show, hide_index=True, width="stretch")

st.caption("규칙에 따른 참고 정보이며 투자 권유가 아닙니다. 매매 판단과 책임은 본인에게 있습니다. "
           "무료 데이터 특성상 시세가 거래소 체결보다 약간 늦을 수 있습니다.")
