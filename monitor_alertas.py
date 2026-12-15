import os
import json
import smtplib
import requests
import yfinance as yf
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

WATCHLIST_FILE = "watchlist_guardada.json"
STATE_FILE = "alertas_enviadas.json"

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def send_telegram(message: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": message, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=15)
        print(f"Telegram status: {r.status_code}")
    except Exception as e:
        print(f"Error Telegram: {e}")

def send_email(subject: str, body: str):
    smtp_server = os.environ.get("SMTP_SERVER", "smtp.gmail.com").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASSWORD", "").strip()
    email_to = os.environ.get("ALERT_EMAIL_TO", smtp_user).strip()

    if not smtp_user or not smtp_pass or not email_to:
        return

    msg = MIMEMultipart()
    msg["From"] = smtp_user
    msg["To"] = email_to
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    try:
        with smtplib.SMTP(smtp_server, smtp_port, timeout=20) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        print("Correo enviado correctamente.")
    except Exception as e:
        print(f"Error enviando correo: {e}")

def main():
    watchlist = load_json(WATCHLIST_FILE, [])
    if not watchlist:
        print("Watchlist vacía. Nada que monitorear.")
        return

    hoy = datetime.utcnow().strftime("%Y-%m-%d")
    sent_log = load_json(STATE_FILE, {})
    alertas = []

    for item in watchlist:
        ticker = item.get("Ticker")
        ideal = item.get("Precio_Ideal_Entrada")
        stop_loss = item.get("Stop_Loss", 0)
        resistencia = item.get("Resistencia")
        empresa = item.get("Empresa", ticker)

        if not ticker or not ideal:
            continue

        try:
            tk = yf.Ticker(ticker)
            hist = tk.history(period="5d")
            if hist.empty:
                continue
            live_price = round(float(hist["Close"].iloc[-1]), 2)
        except Exception as e:
            print(f"Error consultando {ticker}: {e}")
            continue

        print(f"{ticker}: Actual=${live_price} | Ideal=${ideal} | SL=${stop_loss}")

        alert_key = f"{ticker}_{hoy}"
        if alert_key in sent_log:
            continue

        if stop_loss < live_price <= ideal:
            msg = (
                f"🟢 *ZONA DE ENTRADA IDEAL (Ratio 1:3)*\n"
                f"• *Acción:* {empresa} ({ticker})\n"
                f"• *Precio Actual:* ${live_price}\n"
                f"• *Entrada Ideal:* <= ${ideal}\n"
                f"• *Stop Loss:* ${stop_loss}\n"
                f"• *Target / Resistencia:* ${resistencia}\n"
                f"👉 Verifica vela de rebote en soporte antes de ejecutar en Binance."
            )
            alertas.append(msg)
            sent_log[alert_key] = {"precio": live_price, "tipo": "ENTRADA_IDEAL"}

        elif live_price <= stop_loss and stop_loss > 0:
            msg = (
                f"🔴 *ALERTA SOPORTE PERFORADO (STOP LOSS)*\n"
                f"• *Acción:* {empresa} ({ticker})\n"
                f"• *Precio Actual:* ${live_price} (debajo de SL ${stop_loss})\n"
                f"⚠️ No entrar hasta que forme un nuevo piso técnico."
            )
            alertas.append(msg)
            sent_log[alert_key] = {"precio": live_price, "tipo": "STOP_PERFORADO"}

    if alertas:
        full_text = "📈 *RADAR DE ACCIONES - ALERTA DE PRECIO*\n\n" + "\n\n---\n\n".join(alertas)
        send_telegram(full_text)
        send_email(
            subject=f"📈 Alerta Screener: {len(alertas)} acción(es) en zona objetivo",
            body=full_text.replace("*", "")
        )
        save_json(STATE_FILE, sent_log)
    else:
        print("Ninguna acción alcanzó el precio ideal en esta revisión.")

if __name__ == "__main__":
    main()
