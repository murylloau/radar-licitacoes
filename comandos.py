"""Atende os botões do Telegram. Roda no GitHub a cada ~10 minutos (.github/workflows/comandos.yml).
  🔎 Buscar licitações -> dispara a busca
  📊 Histórico         -> abertas, encerradas, ganhas e perdidas
  🏆 Ganhei / ❌ Perdi  (embaixo de cada aviso) -> marca o resultado"""
import html
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

TOKEN, CHAT = os.environ["TELEGRAM_TOKEN"], str(os.environ["TELEGRAM_CHAT_ID"])
DADOS = Path(__file__).resolve().parent / "dados"
HISTORICO, RESULTADOS = DADOS / "historico.json", DADOS / "resultados.json"
PENDENTE = DADOS / "analise_pendente.json"
BUSCAR, HIST, ANALISAR = "🔎 Buscar licitações", "📊 Histórico", "🧮 Analisar licitação"
PAINEL = "https://murylloau.github.io/radar-licitacoes/"
TECLADO = json.dumps({"keyboard": [[{"text": "📋 Painel", "web_app": {"url": PAINEL}}], [{"text": BUSCAR}, {"text": HIST}], [{"text": ANALISAR}]],
                      "resize_keyboard": True, "is_persistent": True})


def tg(metodo, **dados):
    corpo = urllib.parse.urlencode(dados).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/{metodo}", corpo, timeout=30) as r:
        return json.loads(r.read())["result"]


def ler(caminho):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def responder(texto):
    tg("sendMessage", chat_id=CHAT, text=texto[:4096], parse_mode="HTML",
       disable_web_page_preview="true", reply_markup=TECLADO)


def radar_rodando():
    saida = subprocess.run(["gh", "run", "list", "--workflow", "radar.yml", "--json", "status", "-L", "5"],
                           capture_output=True, text=True).stdout or "[]"
    return any(r["status"] in ("in_progress", "queued", "waiting") for r in json.loads(saida))


def botoes(chave, resultado):
    g = "✅ 🏆 Ganhei" if resultado == "ganha" else "🏆 Ganhei"
    p = "✅ ❌ Perdi" if resultado == "perdida" else "❌ Perdi"
    return json.dumps({"inline_keyboard": [[{"text": g, "callback_data": f"g|{chave}"[:64]},
                                            {"text": p, "callback_data": f"p|{chave}"[:64]}]]})


def texto_historico():
    hist, res, agora = ler(HISTORICO), ler(RESULTADOS), datetime.now().isoformat()
    grupos = {"aberta": [], "encerrada": [], "ganha": [], "perdida": []}
    for k, h in hist.items():
        r = res.get(k, {}).get("resultado")
        grupos[r or ("aberta" if (h.get("prazo") or "9999") >= agora else "encerrada")].append(h)
    titulos = {"aberta": "🟢 Em aberto", "encerrada": "⚪ Encerradas", "ganha": "🏆 Ganhas", "perdida": "❌ Perdidas"}
    partes = ["📊 <b>Histórico de licitações</b>",
              " | ".join(f"{titulos[g]}: <b>{len(v)}</b>" for g, v in grupos.items())]
    for g in ("aberta", "ganha", "perdida", "encerrada"):
        lista = sorted(grupos[g], key=lambda h: h.get("prazo") or "", reverse=g != "aberta")[:8]
        if lista:
            partes.append(f"\n<b>{titulos[g]}</b>")
            for h in lista:
                partes.append(f"• {html.escape(h['orgao'][:45])} ({h['local']}) — encerra {h['prazo_txt']}"
                              f" — <a href=\"{h['link']}\">ver</a>")
    if not hist:
        partes.append("\nAinda não há licitações no histórico. Elas entram quando o radar avisa uma licitação.")
    partes.append("\nPara marcar ganha ou perdida, use os botões embaixo de cada aviso.")
    return "\n".join(partes)


atualizacoes = tg("getUpdates", timeout=0)

resultados, mudou, pedidos = ler(RESULTADOS), False, []
for u in atualizacoes:
    cb = u.get("callback_query")
    if cb and str(cb["message"]["chat"]["id"]) == CHAT:
        acao, _, chave = cb.get("data", "").partition("|")
        novo = {"g": "ganha", "p": "perdida"}.get(acao)
        if resultados.get(chave, {}).get("resultado") == novo:
            resultados.pop(chave, None)    # apertou de novo: desmarca
            novo = None
        elif novo:
            resultados[chave] = {"resultado": novo, "em": datetime.now().date().isoformat()}
        mudou = True
        tg("answerCallbackQuery", callback_query_id=cb["id"],
           text={"ganha": "🏆 Marcada como GANHA", "perdida": "❌ Marcada como PERDIDA"}.get(novo, "Desmarcada"))
        try:
            tg("editMessageReplyMarkup", chat_id=CHAT, message_id=cb["message"]["message_id"],
               reply_markup=botoes(chave, novo))
        except Exception:  # noqa: BLE001
            pass
    elif "message" in u and str(u["message"]["chat"]["id"]) == CHAT:
        pedidos.append(u["message"].get("text", ""))

if mudou:
    RESULTADOS.write_text(json.dumps(resultados, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")

pendente = ler(PENDENTE)
if any(p == ANALISAR or p.startswith("/analisar") for p in pedidos):
    PENDENTE.parent.mkdir(exist_ok=True)
    PENDENTE.write_text(json.dumps({"aguardando_link": True}), encoding="utf-8")
    responder("🧮 <b>Analisar licitação</b>\nEnvie agora o link público da licitação no PNCP. Vou listar os itens, o preço unitário estimado no edital e a mediana paga em compras públicas anteriores, quando houver histórico comparável.")
elif pendente.get("aguardando_link") and pedidos:
    link = next((p.strip() for p in reversed(pedidos) if "pncp.gov.br" in p or re.search(r"\d{14}\D+\d{4}\D+\d+", p)), None)
    if link:
        try:
            from analisar_licitacao import analisar
            responder(analisar(link, DADOS / "precos.json"))
            PENDENTE.write_text(json.dumps({"aguardando_link": False}), encoding="utf-8")
        except Exception as e:
            responder("⚠️ Não consegui concluir a análise: " + str(e)[:700] + "\nConfira o link e tente novamente.")
    else:
        responder("Ainda estou aguardando o link do PNCP. Envie o endereço completo da licitação.")
elif any(p == HIST or p.startswith("/historico") for p in pedidos):
    responder(texto_historico())
if any(p == BUSCAR or p.startswith("/buscar") for p in pedidos):
    if radar_rodando():
        responder("⏳ Já tem uma busca rodando. A tela de carregamento mostra o andamento.")
    else:
        subprocess.run(["gh", "workflow", "run", "radar.yml", "-f", "telegram=true"], check=True)
        responder("✅ Busca iniciada! Em instantes aparece a tela de carregamento.")
elif pedidos and not any(p in (HIST, ANALISAR) or p.startswith(("/historico", "/analisar")) for p in pedidos) and not pendente.get("aguardando_link"):
    responder(f"Use os botões: {BUSCAR}, {HIST} ou {ANALISAR}.")
print(f"{len(pedidos)} mensagem(ns), resultados alterados: {mudou}")


# Confirma as atualizações somente depois de processá-las, evitando perder mensagens em falhas.
if atualizacoes:
    tg("getUpdates", offset=atualizacoes[-1]["update_id"] + 1, timeout=0)
