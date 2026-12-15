import os
import json
import time
import hmac
import base64
import hashlib
import requests
import pandas as pd
import numpy as np
import yfinance as yf
import streamlit as st
import plotly.graph_objects as go
from datetime import datetime
from google import genai
from google.genai import types

# ==============================================================================
# CONFIGURACIÓN DE PÁGINA Y RUTAS ABSOLUTAS
# ==============================================================================
st.set_page_config(
    page_title="Screener Acciones (Binance + Gemini)",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded"
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WATCHLIST_FILE = os.path.join(BASE_DIR, "watchlist_guardada.json")

# ==============================================================================
# GESTIÓN DE CREDENCIALES (LOCAL .streamlit/secrets.toml O STREAMLIT CLOUD)
# ==============================================================================
def get_secret(key: str, default: str = "") -> str:
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default

default_gemini_key = get_secret("GEMINI_API_KEY", "")
default_binance_key = get_secret("BINANCE_API_KEY", "")
default_binance_secret = get_secret("BINANCE_API_SECRET", "")
github_token = get_secret("GITHUB_TOKEN", "")
github_repo = get_secret("GITHUB_REPO", "")  # Formato: "usuario/repositorio"

def sync_watchlist_to_github(items: list):
    """Sincroniza watchlist_guardada.json con GitHub para que GitHub Actions envíe alertas al celular."""
    if not github_token or not github_repo:
        return False, "Sin credenciales de GitHub configuradas (solo guardado local)."

    url = f"https://api.github.com/repos/{github_repo}/contents/watchlist_guardada.json"
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json"
    }

    sha = None
    try:
        r_get = requests.get(url, headers=headers, timeout=10)
        if r_get.status_code == 200:
            sha = r_get.json().get("sha")
    except Exception:
        pass

    content_str = json.dumps(items, indent=2, ensure_ascii=False)
    content_b64 = base64.b64encode(content_str.encode("utf-8")).decode("utf-8")

    payload = {
        "message": f"Actualizar watchlist ({datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC)",
        "content": content_b64
    }
    if sha:
        payload["sha"] = sha

    try:
        r_put = requests.put(url, headers=headers, json=payload, timeout=15)
        if r_put.status_code in (200, 201):
            return True, "Sincronizada con GitHub (alertas automáticas activas)."
        return False, f"Error GitHub HTTP {r_put.status_code}: {r_put.text}"
    except Exception as e:
        return False, f"Error conectando a GitHub: {e}"

def load_watchlist() -> list:
    if os.path.exists(WATCHLIST_FILE):
        try:
            with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []

def save_watchlist(items: list):
    with open(WATCHLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    return sync_watchlist_to_github(items)

def add_to_watchlist(item: dict):
    wl = load_watchlist()
    wl = [x for x in wl if x["Ticker"] != item["Ticker"]]
    wl.append(item)
    return save_watchlist(wl)

def remove_from_watchlist(ticker: str):
    wl = [x for x in load_watchlist() if x["Ticker"] != ticker]
    return save_watchlist(wl)

if "scan_results" not in st.session_state:
    st.session_state.scan_results = None
if "scan_mode_msg" not in st.session_state:
    st.session_state.scan_mode_msg = ""
if "last_processed_custom" not in st.session_state:
    st.session_state.last_processed_custom = ""

st.title("📈 Analizador de Acciones: Value + Rebote en Piso")
st.caption("Detecta empresas rentables que cayeron por coyuntura, valida su suelo técnico y envía alertas de entrada 1:3")

# ==============================================================================
# BARRA LATERAL
# ==============================================================================
with st.sidebar:
    st.header("🔑 1. Credenciales API")
    gemini_api_key = st.text_input("Gemini API Key (AI Studio)", value=default_gemini_key, type="password")
    binance_api_key = st.text_input("Binance API Key (Solo lectura)", value=default_binance_key, type="password")
    binance_api_secret = st.text_input("Binance Secret Key", value=default_binance_secret, type="password")
    modelo_gemini = st.selectbox(
        "Modelo Gemini",
        options=["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
        index=0
    )

    st.divider()
    st.header("🔎 2. Tickers Adicionales / Nuevos")
    extra_tickers_input = st.text_input(
        "Escribe ticker(s) y presiona Enter:",
        placeholder="Ej: NVDA o PLTR, ARM, TSM",
        help="Al presionar Enter, analiza ÚNICAMENTE los tickers escritos aquí de forma inmediata."
    )

    st.divider()
    st.header("💰 3. Gestión de Capital (Binance)")
    capital_total = st.number_input("Capital Total Disponible (USD)", min_value=10.0, value=200.0, step=10.0)
    riesgo_pct = st.slider("Riesgo máximo por operación (%)", min_value=1.0, max_value=5.0, value=3.0, step=0.5)
    comision_fija = 0.35

    st.divider()
    st.header("📉 4. Filtro de Caída Coyuntural (Pullback)")
    min_drop_pct = st.slider("Caída mínima desde máximo 52 sem. (%)", min_value=0.0, max_value=50.0, value=10.0, step=2.0)
    only_rebound = st.checkbox("Priorizar las que ya muestran piso/rebote", value=False)

    st.divider()
    st.header("📊 5. Parámetros Fundamentales (Calidad)")
    min_vol = st.number_input("Volumen medio diario mínimo", value=200000, step=50000)
    max_per = st.slider("PER Máximo (Precio barato)", min_value=5.0, max_value=45.0, value=28.0, step=1.0)
    min_roe = st.slider("ROE Mínimo (%)", min_value=5.0, max_value=30.0, value=15.0, step=1.0)
    min_op_margin = st.slider("Margen Operativo Mínimo (%)", min_value=5.0, max_value=30.0, value=10.0, step=1.0)
    max_de = st.slider("Deuda / Patrimonio Máx (D/E)", min_value=0.1, max_value=2.5, value=1.5, step=0.1)
    min_cr = st.slider("Ratio Corriente Mínimo", min_value=0.5, max_value=3.0, value=1.0, step=0.1)
    min_growth = st.slider("Crecimiento Anual Mínimo (%)", min_value=0.0, max_value=25.0, value=8.0, step=1.0)

DEFAULT_BINANCE_STOCKS = [
    "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA", "AVGO", "TSM", "AMD",
    "QCOM", "INTC", "TXN", "AMAT", "LRCX", "KLAC", "MU", "MRVL", "ARM", "ANET",
    "ORCL", "CRM", "ADBE", "NOW", "INTU", "PANW", "CRWD", "PLTR", "SNOW", "CSCO", "IBM",
    "BRK-B", "JPM", "BAC", "WFC", "GS", "MS", "V", "MA", "AXP", "PYPL", "SQ", "BLK", "SCHW",
    "WMT", "COST", "HD", "LOW", "MCD", "SBUX", "NKE", "DIS", "NFLX", "UBER", "ABNB", "MELI",
    "PG", "KO", "PEP", "PM",
    "UNH", "LLY", "JNJ", "ABBV", "MRK", "PFE", "TMO", "ABT", "ISRG", "AMGN",
    "CAT", "DE", "GE", "HON", "BA", "LMT", "RTX", "UPS", "UNP",
    "XOM", "CVX", "COP", "SLB", "NEE"
]

def get_binance_us_stocks(api_key: str, api_secret: str) -> list:
    if not api_key or not api_secret:
        return DEFAULT_BINANCE_STOCKS

    base_url = "https://api.binance.com"
    endpoint = "/sapi/v1/equity/market/exchangeInfo"
    timestamp = int(time.time() * 1000)
    query_string = f"timestamp={timestamp}"
    signature = hmac.new(api_secret.encode("utf-8"), query_string.encode("utf-8"), hashlib.sha256).hexdigest()

    headers = {"X-MBX-APIKEY": api_key}
    url = f"{base_url}{endpoint}?{query_string}&signature={signature}"

    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            symbols = [item["baseAsset"] for item in data.get("symbols", []) if item.get("status") == "TRADING"]
            return list(dict.fromkeys(symbols + DEFAULT_BINANCE_STOCKS)) if symbols else DEFAULT_BINANCE_STOCKS
        return DEFAULT_BINANCE_STOCKS
    except Exception:
        return DEFAULT_BINANCE_STOCKS

def analyze_fundamentals(tickers: list) -> pd.DataFrame:
    records = []
    progress = st.progress(0, text="Analizando estados financieros, ratios y retrocesos...")

    for i, ticker in enumerate(tickers):
        progress.progress((i + 1) / len(tickers), text=f"Evaluando: {ticker} ({i+1}/{len(tickers)})...")
        try:
            tk = yf.Ticker(ticker)
            info = tk.info

            price = info.get("currentPrice") or info.get("regularMarketPrice")
            if not price:
                hist_p = tk.history(period="5d")
                if not hist_p.empty:
                    price = float(hist_p["Close"].iloc[-1])
            if not price:
                continue

            high_52w = info.get("fiftyTwoWeekHigh") or price
            drop_from_high_pct = round(((high_52w - price) / high_52w) * 100, 1) if high_52w > price else 0.0

            avg_vol = info.get("averageVolume", 0) or 0
            per = info.get("trailingPE")
            forward_per = info.get("forwardPE")
            peg = info.get("pegRatio")
            roe = (info.get("returnOnEquity") or 0) * 100
            op_margin = (info.get("operatingMargins") or 0) * 100
            de_ratio = (info.get("debtToEquity") or 0) / 100.0
            current_ratio = info.get("currentRatio") or 0
            rev_growth = (info.get("revenueGrowth") or 0) * 100
            eps_growth = (info.get("earningsGrowth") or 0) * 100
            eps = info.get("trailingEps") or 0
            fcf = info.get("freeCashflow") or 0
            sector = info.get("sector", "N/A")
            industry = info.get("industry", "N/A")
            name = info.get("shortName", ticker)

            g = min(max(eps_growth, rev_growth, 5.0), 25.0)
            graham_value = eps * (8.5 + 2 * g) if eps > 0 else 0
            margin_of_safety = ((graham_value - price) / graham_value * 100) if graham_value > 0 else -100

            records.append({
                "Ticker": ticker,
                "Empresa": name,
                "Sector": sector,
                "Industria": industry,
                "Precio": round(price, 2),
                "Max_52_Sem": round(high_52w, 2),
                "Caida_Desde_Max_%": drop_from_high_pct,
                "Volumen": avg_vol,
                "PER": round(per, 2) if per else None,
                "Forward_PER": round(forward_per, 2) if forward_per else None,
                "PEG": round(peg, 2) if peg else None,
                "ROE_%": round(roe, 2),
                "Margen_Op_%": round(op_margin, 2),
                "Deuda_Patrimonio": round(de_ratio, 2),
                "Ratio_Corriente": round(current_ratio, 2),
                "Crec_Ventas_%": round(rev_growth, 2),
                "Crec_EPS_%": round(eps_growth, 2),
                "FCF_Positivo": fcf > 0,
                "Valor_Graham": round(graham_value, 2),
                "Margen_Seguridad_%": round(margin_of_safety, 1)
            })
        except Exception:
            continue

    progress.empty()
    return pd.DataFrame(records)

def analyze_technicals(ticker: str, capital: float, risk_pct: float, fixed_fee: float) -> dict:
    tk = yf.Ticker(ticker)
    hist = tk.history(period="6mo", interval="1d")
    if hist.empty or len(hist) < 5:
        return {"valido": False, "motivo": "Datos históricos insuficientes", "hist": None}

    close = hist["Close"]
    open_p = hist["Open"]
    low = hist["Low"]
    high = hist["High"]
    volume = hist["Volume"]

    hist["EMA_20"] = close.ewm(span=min(20, len(hist)), adjust=False).mean()
    hist["SMA_50"] = close.rolling(window=min(50, len(hist)), min_periods=1).mean()

    current_price = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    ema20 = float(hist["EMA_20"].iloc[-1])
    sma50 = float(hist["SMA_50"].iloc[-1])

    rsi_win = min(14, max(2, len(hist) - 1))
    delta = close.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=rsi_win, min_periods=1).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_win, min_periods=1).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_series = 100 - (100 / (1 + rs))
    rsi = float(rsi_series.iloc[-1]) if not pd.isna(rsi_series.iloc[-1]) else 50.0
    prev_rsi = float(rsi_series.iloc[-2]) if len(rsi_series) >= 2 and not pd.isna(rsi_series.iloc[-2]) else rsi

    lookback = min(40, len(hist))
    recent_low = float(low.iloc[-lookback:].min())
    recent_high = float(high.iloc[-lookback:].max())

    dist_soporte_pct = ((current_price - recent_low) / recent_low) * 100 if recent_low > 0 else 100
    cerca_soporte = dist_soporte_pct <= 5.0

    last_low = float(low.iloc[-1])
    last_high = float(high.iloc[-1])
    last_open = float(open_p.iloc[-1])
    rango_vela = max(last_high - last_low, 0.001)
    mecha_inferior_pct = (min(last_open, current_price) - last_low) / rango_vela
    vela_rebote = (current_price > prev_close) or (mecha_inferior_pct >= 0.45)

    rsi_girando = (rsi > prev_rsi) and (rsi < 50)
    vol_avg_20 = float(volume.iloc[-min(20, len(hist)):].mean())
    vol_alto = float(volume.iloc[-1]) > vol_avg_20

    senales_piso = sum([cerca_soporte, vela_rebote, rsi_girando, vol_alto])
    cuchillo_cayendo = (current_price < ema20) and (current_price < sma50) and (rsi < 35) and not vela_rebote

    if cuchillo_cayendo:
        estado_piso = "🔪 Cayendo sin piso (Esperar freno)"
        piso_confirmado = False
    elif senales_piso >= 3 and current_price >= recent_low:
        estado_piso = f"🟢 Piso Confirmado + Rebote ({senales_piso}/4 señales)"
        piso_confirmado = True
    elif senales_piso == 2:
        estado_piso = f"🟡 Formando Suelo ({senales_piso}/4 señales - Vigilar)"
        piso_confirmado = False
    else:
        estado_piso = f"⚪ Sin confirmación de suelo ({senales_piso}/4 señales)"
        piso_confirmado = False

    entry_price = current_price
    stop_loss = round(recent_low * 0.985, 2)
    risk_per_share = entry_price - stop_loss

    ideal_entry = round((recent_high + 3 * stop_loss) / 4.0, 2)
    descuento_necesario_pct = round(((current_price - ideal_entry) / current_price) * 100, 1) if current_price > ideal_entry else 0.0

    if risk_per_share <= 0:
        return {
            "valido": False,
            "motivo": "Precio perforando el soporte estructural",
            "Estado_Piso": "🔴 Perforó Soporte",
            "Piso_Confirmado": False,
            "Precio_Actual": round(current_price, 2),
            "Soporte": round(recent_low, 2),
            "Resistencia": round(recent_high, 2),
            "Stop_Loss": stop_loss,
            "Precio_Ideal_Entrada": ideal_entry,
            "Descuento_Necesario_%": descuento_necesario_pct,
            "hist": hist
        }

    target_1_3 = round(entry_price + (risk_per_share * 3), 2)
    rr_possible = recent_high >= target_1_3

    ref_entry = entry_price if rr_possible else max(ideal_entry, stop_loss * 1.01)
    ref_risk = max(ref_entry - stop_loss, 0.01)
    max_dollar_risk = capital * (risk_pct / 100.0)
    risk_pct_of_trade = ref_risk / ref_entry
    recommended_position_usd = round(min(capital, max_dollar_risk / risk_pct_of_trade), 2)
    fee_impact_pct = round((fixed_fee / recommended_position_usd) * 100, 2) if recommended_position_usd > 0 else 100

    return {
        "valido": not cuchillo_cayendo and rr_possible,
        "cuchillo_cayendo": cuchillo_cayendo,
        "Estado_Piso": estado_piso,
        "Piso_Confirmado": piso_confirmado,
        "Senales_Piso": senales_piso,
        "Precio_Actual": round(current_price, 2),
        "EMA_20": round(ema20, 2),
        "SMA_50": round(sma50, 2),
        "RSI_14": round(rsi, 1),
        "Soporte": round(recent_low, 2),
        "Resistencia": round(recent_high, 2),
        "Stop_Loss": stop_loss,
        "Target_1_3": target_1_3,
        "Precio_Ideal_Entrada": ideal_entry,
        "Descuento_Necesario_%": descuento_necesario_pct,
        "Cumple_Ratio_1_3": rr_possible,
        "Inversion_Sugerida_USD": recommended_position_usd,
        "Impacto_Comision_%": fee_impact_pct,
        "hist": hist
    }

def plot_candlestick_chart(ticker: str, tech: dict) -> go.Figure:
    hist = tech["hist"]
    fig = go.Figure()

    fig.add_trace(go.Candlestick(x=hist.index, open=hist["Open"], high=hist["High"], low=hist["Low"], close=hist["Close"], name="Precio"))
    fig.add_trace(go.Scatter(x=hist.index, y=hist["EMA_20"], mode="lines", line=dict(color="#3b82f6", width=1.5), name="EMA 20"))
    fig.add_trace(go.Scatter(x=hist.index, y=hist["SMA_50"], mode="lines", line=dict(color="#f59e0b", width=1.5), name="SMA 50"))

    fig.add_hline(y=tech["Resistencia"], line_dash="dot", line_color="#10b981", annotation_text=f"🎯 Resistencia / Target (${tech['Resistencia']})", annotation_position="top right")
    if "Precio_Ideal_Entrada" in tech:
        fig.add_hline(y=tech["Precio_Ideal_Entrada"], line_dash="dash", line_color="#a855f7", annotation_text=f"💎 Entrada Ideal 1:3 (${tech['Precio_Ideal_Entrada']})", annotation_position="top left")
    fig.add_hline(y=tech["Soporte"], line_dash="dot", line_color="#93c5fd", annotation_text=f"Soporte (${tech['Soporte']})", annotation_position="bottom right")
    fig.add_hline(y=tech["Stop_Loss"], line_dash="dash", line_color="#ef4444", annotation_text=f"🛑 Stop Loss (${tech['Stop_Loss']})", annotation_position="bottom left")

    fig.update_layout(
        title=f"Gráfico Técnico Diario: {ticker}",
        yaxis_title="Precio (USD)",
        xaxis_rangeslider_visible=False,
        template="plotly_dark",
        height=440,
        margin=dict(l=15, r=15, t=45, b=15),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
    )
    return fig

def run_gemini_qualitative_analysis(api_key: str, model_name: str, row: dict, tech: dict) -> str:
    client = genai.Client(api_key=api_key)
    prompt = f"""
    Actúa como un analista financiero experto en Value Investing y detección de oportunidades tras correcciones de mercado.
    Evalúa esta empresa:

    - Empresa: {row['Empresa']} ({row['Ticker']})
    - Sector / Industria: {row['Sector']} / {row['Industria']}
    - Precio actual: ${row['Precio']} | Máximo 52 sem: ${row['Max_52_Sem']} (Caída: -{row['Caida_Desde_Max_%']}%) | Valor Graham: ${row['Valor_Graham']}
    - Ratios: PER={row['PER']}, Forward PER={row['Forward_PER']}, PEG={row['PEG']}, ROE={row['ROE_%']}%, Margen Op={row['Margen_Op_%']}%, Deuda/Patrimonio={row['Deuda_Patrimonio']}, FCF Positivo={row['FCF_Positivo']}
    - Crecimiento: Ventas={row['Crec_Ventas_%']}%, EPS={row['Crec_EPS_%']}%
    - Lectura de Piso Técnico: {tech.get('Estado_Piso')} | RSI={tech.get('RSI_14')} | Soporte=${tech.get('Soporte')} | Resistencia=${tech.get('Resistencia')} | Entrada Ideal 1:3=${tech.get('Precio_Ideal_Entrada')}

    Responde de forma directa y estructurada:
    1. **Motivo de la caída o contexto reciente:** ¿Qué está impulsando el precio últimamente? Diferencia claramente si es una **reacción temporal / macro / coyuntural** (oportunidad de compra) o un **deterioro estructural del negocio** (trampa de valor).
    2. **Ventaja competitiva (Moat) y salud financiera:** ¿Tiene solidez para mantener o recuperar su tendencia alcista?
    3. **Validación del momento de entrada:** Considerando que su estado técnico es "{tech.get('Estado_Piso')}", ¿ya es momento preciso de entrar o conviene esperar confirmación adicional?
    4. **Veredicto Final:** Concluye con **COMPRAR EN REBOTE**, **PONER EN WATCHLIST (ESPERAR PISO)** o **DESCARTAR** en máximo 4 líneas.
    """
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.2)
    )
    return response.text

def process_candidates_list(candidates_df: pd.DataFrame, custom_set: set, apply_rebound_filter: bool) -> list:
    processed = []
    for idx, (_, row) in enumerate(candidates_df.iterrows()):
        row_dict = row.to_dict()
        tech = analyze_technicals(row_dict["Ticker"], capital_total, riesgo_pct, comision_fija)

        if apply_rebound_filter and not tech.get("Piso_Confirmado") and row_dict["Ticker"] not in custom_set:
            continue

        ia_text = None
        if gemini_api_key:
            with st.spinner(f"Gemini evaluando fundamentales y piso de {row_dict['Ticker']}..."):
                try:
                    ia_text = run_gemini_qualitative_analysis(gemini_api_key, modelo_gemini, row_dict, tech)
                    if idx < len(candidates_df) - 1:
                        time.sleep(12)
                except Exception as e:
                    ia_text = f"Error consultando Gemini: {e}"

        processed.append({
            "row": row_dict,
            "tech": tech,
            "ia_text": ia_text,
            "is_custom": row_dict["Ticker"] in custom_set
        })
    return processed

# ==============================================================================
# PESTAÑAS PRINCIPALES
# ==============================================================================
tab_scanner, tab_watchlist = st.tabs(["🔍 Escáner de Rebote y Valor", "⭐ Watchlist Guardada"])

with tab_scanner:
    custom_tickers = [t.strip().upper() for t in extra_tickers_input.split(",") if t.strip()]
    custom_key_str = ",".join(custom_tickers)

    if custom_tickers and custom_key_str != st.session_state.last_processed_custom:
        st.session_state.last_processed_custom = custom_key_str
        with st.spinner(f"Analizando únicamente: {', '.join(custom_tickers)}..."):
            df_direct = analyze_fundamentals(custom_tickers)

        if df_direct.empty:
            st.error(f"No se encontraron datos financieros para: {', '.join(custom_tickers)}.")
            st.session_state.scan_results = []
            st.session_state.scan_mode_msg = ""
        else:
            processed_direct = process_candidates_list(df_direct, set(custom_tickers), apply_rebound_filter=False)
            st.session_state.scan_results = processed_direct
            st.session_state.scan_mode_msg = f"🎯 Análisis directo exclusivo para: **{', '.join(custom_tickers)}**"

    elif not custom_tickers and st.session_state.last_processed_custom != "":
        st.session_state.last_processed_custom = ""

    if st.button("🚀 Buscar Oportunidades en Retroceso (Mercado Completo)", type="primary", use_container_width=True):
        with st.spinner("Sincronizando catálogo amplio de acciones..."):
            base_tickers = get_binance_us_stocks(binance_api_key, binance_api_secret)

        all_tickers = list(dict.fromkeys(custom_tickers + base_tickers))
        st.success(f"Evaluando {len(all_tickers)} empresas en busca de calidad en retroceso...")

        df_all = analyze_fundamentals(all_tickers)

        if df_all.empty:
            st.error("No se pudieron descargar datos financieros.")
            st.stop()

        df_custom = df_all[df_all["Ticker"].isin(custom_tickers)].copy()

        df_quality = df_all[
            (df_all["Volumen"] >= min_vol) &
            (df_all["Caida_Desde_Max_%"] >= min_drop_pct) &
            (df_all["ROE_%"] >= min_roe) &
            (df_all["Margen_Op_%"] >= min_op_margin) &
            (df_all["Deuda_Patrimonio"] <= max_de) &
            (df_all["Ratio_Corriente"] >= min_cr) &
            ((df_all["Crec_Ventas_%"] >= min_growth) | (df_all["Crec_EPS_%"] >= min_growth)) &
            (df_all["FCF_Positivo"] == True)
        ].copy()

        df_cheap = df_quality[df_quality["PER"].notna() & (df_quality["PER"] <= max_per)].copy()

        if df_cheap.empty:
            mode_msg = (
                f"⚠️ Ninguna empresa cumplió simultáneamente caída >= {min_drop_pct}% y PER <= {max_per}. "
                "Mostrando las empresas de alta calidad en retroceso más cercanas para Watchlist."
            )
            candidates = df_quality.sort_values(by=["Caida_Desde_Max_%", "ROE_%"], ascending=False)
        else:
            mode_msg = f"✅ Se encontraron {len(df_cheap)} empresas de alta calidad en retroceso (>= {min_drop_pct}% desde máximos)."
            candidates = df_cheap.sort_values(by=["Margen_Seguridad_%", "Caida_Desde_Max_%"], ascending=False)

        if not df_custom.empty:
            candidates = pd.concat([df_custom, candidates]).drop_duplicates(subset=["Ticker"], keep="first")

        candidates = candidates.head(12)
        processed_list = process_candidates_list(candidates, set(custom_tickers), apply_rebound_filter=only_rebound)
        processed_list.sort(key=lambda x: (x["is_custom"], x["tech"].get("Senales_Piso", 0)), reverse=True)

        st.session_state.scan_results = processed_list
        st.session_state.scan_mode_msg = mode_msg

    if st.session_state.scan_results is not None:
        results = st.session_state.scan_results
        if not results:
            st.info("Ninguna acción cumplió todos los filtros hoy. Escribe un ticker arriba y presiona Enter o flexibiliza los parámetros.")
        else:
            if st.session_state.scan_mode_msg.startswith("⚠️"):
                st.warning(st.session_state.scan_mode_msg)
            else:
                st.success(st.session_state.scan_mode_msg)

            summary_rows = []
            for item in results:
                r = item["row"]
                t = item["tech"]
                summary_rows.append({
                    "Ticker": r["Ticker"],
                    "Empresa": r["Empresa"],
                    "Precio": r["Precio"],
                    "Caida_Max_52s_%": f"-{r['Caida_Desde_Max_%']}%",
                    "Estado_Piso": t.get("Estado_Piso", "N/A"),
                    "Entrada_Ideal_1_3": t.get("Precio_Ideal_Entrada", "N/A"),
                    "PER": r["PER"],
                    "ROE_%": r["ROE_%"],
                    "Valor_Graham": r["Valor_Graham"]
                })

            st.dataframe(pd.DataFrame(summary_rows), use_container_width=True)

            st.divider()
            st.subheader("🎯 Diagnóstico de Piso Técnico, Ratio 1:3 y Causa de Caída (Gemini)")

            for item in results:
                row = item["row"]
                tech = item["tech"]
                ia_text = item["ia_text"]
                ticker = row["Ticker"]
                badge = "🆕 Búsqueda Directa | " if item.get("is_custom") else ""

                with st.expander(
                    f"{badge}📌 {ticker} - {row['Empresa']} | -{row['Caida_Desde_Max_%']}% desde máx | {tech.get('Estado_Piso', '')}",
                    expanded=True
                ):
                    c1, c2, c3, c4, c5 = st.columns(5)
                    c1.metric("Precio Actual", f"${row['Precio']}", f"-{row['Caida_Desde_Max_%']}% vs Máx 52s", delta_color="inverse")
                    c2.metric("💎 Entrada Ideal 1:3", f"${tech.get('Precio_Ideal_Entrada', 'N/A')}", f"-{tech.get('Descuento_Necesario_%', 0)}% vs actual", delta_color="off")
                    c3.metric("Soporte / Stop Loss", f"${tech.get('Soporte', 'N/A')}", f"SL: ${tech.get('Stop_Loss', 'N/A')}", delta_color="inverse")
                    c4.metric("Resistencia / Target", f"${tech.get('Resistencia', 'N/A')}", f"RSI: {tech.get('RSI_14', 'N/A')}")
                    c5.metric("Inversión Sugerida", f"${tech.get('Inversion_Sugerida_USD', 0)}", f"Comisión: {tech.get('Impacto_Comision_%', 0)}%")

                    if st.button(f"⭐ Guardar {ticker} en Watchlist", key=f"save_{ticker}"):
                        synced, sync_msg = add_to_watchlist({
                            "Ticker": ticker,
                            "Empresa": row["Empresa"],
                            "Precio_Registro": row["Precio"],
                            "Valor_Graham": row["Valor_Graham"],
                            "Precio_Ideal_Entrada": tech.get("Precio_Ideal_Entrada"),
                            "Soporte": tech.get("Soporte"),
                            "Stop_Loss": tech.get("Stop_Loss"),
                            "Resistencia": tech.get("Resistencia"),
                            "Fecha_Guardado": datetime.now().strftime("%Y-%m-%d %H:%M")
                        })
                        if synced:
                            st.success(f"✅ {ticker} guardada y sincronizada con GitHub para alarmas automáticas.")
                        else:
                            st.success(f"✅ {ticker} guardada en Watchlist. ({sync_msg})")

                    if tech.get("hist") is not None and "Stop_Loss" in tech:
                        fig = plot_candlestick_chart(ticker, tech)
                        st.plotly_chart(fig, use_container_width=True)
                    elif tech.get("motivo"):
                        st.info(f"ℹ️ Gráfico técnico no disponible aún: {tech['motivo']}.")

                    if tech.get("Piso_Confirmado") and tech.get("Cumple_Ratio_1_3"):
                        st.success(f"🎯 **MOMENTO ÓPTIMO DETECTADO:** {tech.get('Estado_Piso')} y el recorrido hasta resistencia (${tech.get('Resistencia')}) cumple el **Ratio 1:3**.")
                    elif tech.get("Piso_Confirmado") and not tech.get("Cumple_Ratio_1_3"):
                        st.info(f"🟡 **Rebote en curso, pero ajustado de recorrido:** {tech.get('Estado_Piso')}, aunque para lograr Ratio 1:3 limpio lo ideal es entrar cerca de **${tech.get('Precio_Ideal_Entrada')}**.")
                    elif tech.get("cuchillo_cayendo"):
                        st.error("🔪 **Cuchillo cayendo:** Sigue bajando sin vela de rechazo ni freno en soporte. Esperar a que haga suelo.")
                    else:
                        st.warning(
                            f"⏳ **Esperando confirmación de piso:** {tech.get('Estado_Piso')}. "
                            f"Zona de soporte en **${tech.get('Soporte')}** y entrada ideal 1:3 en **${tech.get('Precio_Ideal_Entrada')}**."
                        )

                    if tech.get("Impacto_Comision_%", 0) > 1.5:
                        st.warning(
                            f"💸 **Alerta de Comisión Binance:** Invertir ${tech['Inversion_Sugerida_USD']} implica $0.35 USD de comisión fija "
                            f"({tech['Impacto_Comision_%']}%). Procura órdenes de al menos $35–$50 USD."
                        )

                    if ia_text:
                        st.markdown(ia_text)
                    else:
                        st.info("💡 Ingresa tu **Gemini API Key** en el menú lateral para que evalúe si la caída es temporal o estructural.")

with tab_watchlist:
    st.subheader("⭐ Tu Watchlist Guardada (Seguimiento de Precios Ideales)")
    if github_token and github_repo:
        st.caption(f"🟢 Sincronización activa con GitHub (`{github_repo}`) para alarmas automáticas.")
    else:
        st.caption("⚪ Modo local (configura `GITHUB_TOKEN` y `GITHUB_REPO` en Secrets para alarmas automáticas en nube).")

    wl_items = load_watchlist()

    if not wl_items:
        st.info("Aún no tienes acciones guardadas. Ejecuta el escáner y haz clic en **⭐ Guardar en Watchlist**.")
    else:
        if st.button("🔄 Actualizar Precios en Tiempo Real", use_container_width=True):
            updated_rows = []
            for item in wl_items:
                try:
                    tk = yf.Ticker(item["Ticker"])
                    hist = tk.history(period="5d")
                    live_price = round(float(hist["Close"].iloc[-1]), 2) if not hist.empty else item["Precio_Registro"]
                except Exception:
                    live_price = item["Precio_Registro"]

                ideal = item.get("Precio_Ideal_Entrada") or live_price
                dist_pct = round(((live_price - ideal) / ideal) * 100, 2) if ideal else 0

                if live_price <= ideal and live_price > item.get("Stop_Loss", 0):
                    estado = "🟢 EN ZONA DE ENTRADA IDEAL"
                elif live_price <= item.get("Stop_Loss", 0):
                    estado = "🔴 PERFORÓ STOP LOSS (REVISAR)"
                else:
                    estado = f"⏳ Esperando (-{dist_pct}% para entrada)"

                updated_rows.append({
                    "Ticker": item["Ticker"],
                    "Empresa": item["Empresa"],
                    "Precio_Actual": live_price,
                    "Precio_Ideal_Entrada": ideal,
                    "Soporte": item.get("Soporte"),
                    "Stop_Loss": item.get("Stop_Loss"),
                    "Resistencia_Target": item.get("Resistencia"),
                    "Valor_Graham": item.get("Valor_Graham"),
                    "Estado": estado,
                    "Guardado_El": item.get("Fecha_Guardado")
                })

            st.dataframe(pd.DataFrame(updated_rows), use_container_width=True)
        else:
            st.dataframe(pd.DataFrame(wl_items), use_container_width=True)

        st.divider()
        col_del1, col_del2 = st.columns([3, 1])
        ticker_to_del = col_del1.selectbox("Seleccionar acción para quitar de la Watchlist:", [x["Ticker"] for x in wl_items])
        if col_del2.button("🗑️ Eliminar", use_container_width=True):
            remove_from_watchlist(ticker_to_del)
            st.rerun()
