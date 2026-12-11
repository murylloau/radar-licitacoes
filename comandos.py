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
COTACOES = DADOS / "cotacoes.json"           # mensagem de cotacao -> licitacao (para ler a resposta com precos)
MARGEM = 0.30                                # 30% de lucro sobre o custo
IMPOSTO = 0.0                                # MEI paga o DAS fixo por mes, nao por venda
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


def reais(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def qtd(v):
    return f"{v:g}".replace(".", ",") if isinstance(v, (int, float)) else str(v or "?")


def cotar(chave, h):
    """Manda a mensagem pronta para o fornecedor e a ficha para responder com os precos."""
    itens = h.get("itens") or []
    if not itens:
        responder("Essa licitação não tem a lista de itens publicada. Abra o edital pelo link do aviso.")
        return None
    pedido = "\n".join(f"{n}. {d} — {qtd(q)} {u}" for n, (d, q, u, *_) in enumerate(itens, 1))
    texto_forn = (f"Olá! Preciso de cotação, com nota fiscal, dos itens abaixo, entrega em {h['local']}:\n\n"
                  f"{pedido}\n\nPode me passar o preço unitário de cada um e o prazo de entrega? Obrigado!")
    zap = "https://wa.me/?text=" + urllib.parse.quote(texto_forn)[:3500]
    tg("sendMessage", chat_id=CHAT, text=f"📲 <b>Mensagem para o fornecedor</b> (toque no botão ou copie):\n\n{html.escape(texto_forn)}",
       parse_mode="HTML", reply_markup=json.dumps({"inline_keyboard": [[{"text": "📲 Enviar no WhatsApp", "url": zap}]]}))
    linhas = [f"📝 <b>Cotação — {html.escape(h['orgao'][:50])}</b>", ""]
    for n, (d, q, u, maximo, pago) in enumerate(itens, 1):
        busca = "https://lista.mercadolivre.com.br/" + urllib.parse.quote(" ".join(d.split()[:6]))
        linhas.append(f"<b>{n}.</b> {html.escape(d[:70])} — {qtd(q)} {html.escape(u)}\n"
                      f"   Máx.: {reais(maximo) if maximo else 'sigiloso/—'} | Pago antes: {reais(pago) if pago else '—'}"
                      f" | <a href=\"{busca}\">ver preço no Mercado Livre</a>")
    linhas += ["", "✍️ Quando tiver o custo, <b>responda ESTA mensagem</b> com o preço de cada item, na ordem:",
               "<code>" + " ".join(f"{n}=0,00" for n in range(1, min(len(itens), 4) + 1)) + "</code>",
               f"Eu somo {int(MARGEM * 100)}% de lucro e digo se cabe no teto."]
    r = tg("sendMessage", chat_id=CHAT, text="\n".join(linhas)[:4096], parse_mode="HTML", disable_web_page_preview="true")
    return r["message_id"]


def calcular(h, texto):
    """Le "1=45 2=20,50" (ou so "45 20,50" na ordem) e monta a proposta com a margem."""
    itens = h.get("itens") or []
    custos = {}
    pares = re.findall(r"(\d+)\s*[=:-]\s*(?:r\$\s*)?([\d.]+(?:,\d+)?)", texto, re.I)
    if pares:
        custos = {int(n): float(v.replace(".", "").replace(",", ".")) for n, v in pares}
    else:
        valores = re.findall(r"[\d.]+(?:,\d+)?", texto)
        custos = {n: float(v.replace(".", "").replace(",", ".")) for n, v in enumerate(valores, 1)}
    linhas, total, ok_todos = [f"💰 <b>Proposta — {html.escape(h['orgao'][:50])}</b> (margem {int(MARGEM * 100)}%)", ""], 0, True
    for n, (d, q, u, maximo, _pago) in enumerate(itens, 1):
        if n not in custos:
            continue
        preco = round(custos[n] * (1 + MARGEM) / (1 - IMPOSTO), 2)
        cabe = maximo is None or preco <= maximo
        ok_todos &= cabe
        total += preco * (q or 0)
        sinal = "✅" if cabe else "❌ passa do teto"
        teto = reais(maximo) if maximo else "sigiloso"
        linhas.append(f"<b>{n}.</b> {html.escape(d[:50])}\n   custo {reais(custos[n])} → <b>ofertar {reais(preco)}</b> (máx. {teto}) {sinal}")
    if len(linhas) == 2:
        return "Não entendi os preços. Responda a mensagem da cotação assim: <code>1=45,00 2=20,50</code>"
    linhas += ["", f"Total da proposta: <b>{reais(total)}</b>",
               "✅ Vale a pena: todos os itens cabem no teto." if ok_todos else
               "⚠️ Algum item passa do teto: tire esse item da proposta ou negocie com o fornecedor.",
               "Lembre do frete na conta, se o fornecedor cobrar."]
    if h.get("plataforma"):
        linhas.append(f"🖥 Dar o lance em: {html.escape(h['plataforma'])}")
    return "\n".join(linhas)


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
cotacoes, mudou_cot = ler(COTACOES), False
for u in atualizacoes:
    cb = u.get("callback_query")
    if cb and str(cb["message"]["chat"]["id"]) == CHAT:
        acao, _, chave = cb.get("data", "").partition("|")
        if acao == "c":
            tg("answerCallbackQuery", callback_query_id=cb["id"], text="Montando a cotação...")
            h = ler(HISTORICO).get(chave)
            mid = cotar(chave, h) if h else responder("Não achei essa licitação no histórico.")
            if mid:
                cotacoes[str(mid)] = chave
                mudou_cot = True
            continue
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
        resp = str((u["message"].get("reply_to_message") or {}).get("message_id", ""))
        if resp in cotacoes:                   # resposta com os precos de uma cotacao
            h = ler(HISTORICO).get(cotacoes[resp])
            responder(calcular(h, u["message"].get("text", "")) if h else "Não achei essa licitação no histórico.")
        else:
            pedidos.append(u["message"].get("text", ""))

if mudou_cot:
    COTACOES.write_text(json.dumps(dict(list(cotacoes.items())[-300:]), indent=1), encoding="utf-8")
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
