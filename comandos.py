"""Confere se você apertou o botão no Telegram e, se sim, dispara a busca.
Roda no GitHub a cada ~10 minutos (arquivo .github/workflows/comandos.yml)."""
import json
import os
import subprocess
import urllib.parse
import urllib.request

TOKEN, CHAT = os.environ["TELEGRAM_TOKEN"], str(os.environ["TELEGRAM_CHAT_ID"])
BOTAO = "🔎 Buscar licitações"
TECLADO = json.dumps({"keyboard": [[{"text": BOTAO}]], "resize_keyboard": True, "is_persistent": True})


def tg(metodo, **dados):
    corpo = urllib.parse.urlencode(dados).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/{metodo}", corpo, timeout=30) as r:
        return json.loads(r.read())["result"]


def responder(texto):
    tg("sendMessage", chat_id=CHAT, text=texto, reply_markup=TECLADO)


def radar_rodando():
    saida = subprocess.run(["gh", "run", "list", "--workflow", "radar.yml", "--json", "status", "-L", "5"],
                           capture_output=True, text=True).stdout or "[]"
    return any(r["status"] in ("in_progress", "queued", "waiting") for r in json.loads(saida))


atualizacoes = tg("getUpdates", timeout=0)
pedidos = [u["message"].get("text", "") for u in atualizacoes
           if "message" in u and str(u["message"]["chat"]["id"]) == CHAT]
if atualizacoes:                           # confirma a leitura para não repetir na próxima vez
    tg("getUpdates", offset=atualizacoes[-1]["update_id"] + 1, timeout=0)

if any(p == BOTAO or p.startswith("/buscar") for p in pedidos):
    if radar_rodando():
        responder("⏳ Já tem uma busca rodando. A tela de carregamento mostra o andamento.")
    else:
        subprocess.run(["gh", "workflow", "run", "radar.yml", "-f", "telegram=true"], check=True)
        responder("✅ Busca iniciada! Em instantes aparece a tela de carregamento.")
elif pedidos:
    responder(f"Para procurar licitações agora, aperte o botão {BOTAO} aqui embaixo.")
print(f"{len(pedidos)} mensagem(ns) lida(s)")
