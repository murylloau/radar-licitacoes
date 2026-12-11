#!/usr/bin/env python3
"""
RADAR DE LICITACOES DE INFORMATICA

1. Pesquisa no PNCP (Portal Nacional de Contratacoes Publicas) editais que
   estao RECEBENDO PROPOSTAS no Brasil inteiro, usando os termos do config.json.
2. Para cada edital novo, baixa a lista de ITENS e confere, item por item, se
   ha produto de informatica (regras em produtos.py). Servicos sao ignorados.
3. Para os de informatica, busca o numero do processo e a plataforma da disputa.
4. Gera relatorio.html (abrir no navegador) e relatorio.csv (Excel) e envia no
   Telegram somente as licitacoes que ainda nao foram avisadas.

Nunca envia propostas nem participa de nada: apenas pesquisa e avisa.

Uso:  python3 buscar_licitacoes.py                  (execucao normal)
      python3 buscar_licitacoes.py --sem-telegram     (nao envia nada no Telegram)
      python3 buscar_licitacoes.py --uma-vez-por-dia  (usado pelo agendador: 1x por dia util)

Roda no computador (Telegram em telegram.json) ou no GitHub Actions (Telegram nos
segredos TELEGRAM_TOKEN e TELEGRAM_CHAT_ID).
"""
import csv
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

from precos import Precos
from produtos import VERSAO_REGRAS, categorias_do_item, categorias_do_texto, normalizar

PASTA = Path(__file__).resolve().parent
CONFIG = PASTA / "config.json"
TELEGRAM = PASTA / "telegram.json"
BASE = PASTA / "dados" / "base.json"            # cache das analises (grande; no GitHub fica no cache do Actions)
ESTADO = PASTA / "dados" / "estado.json"        # controle de ativacao/execucao (pequeno; vai para o repositorio)
HISTORICO = PASTA / "dados" / "historico.json"  # licitacoes avisadas uma a uma (para o botao Historico)
PRECOS = PASTA / "dados" / "precos.json"        # precos pagos em licitacoes passadas (cache do Actions)
AVISADOS = PASTA / "dados" / "avisados.json"    # licitacoes ja avisadas -> prazo (pequeno; vai para o repositorio)
REL_HTML = PASTA / "relatorio.html"
REL_CSV = PASTA / "relatorio.csv"

API_BUSCA = "https://pncp.gov.br/api/search/"
API_ITENS = "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens"
API_DETALHE = "https://pncp.gov.br/api/consulta/v1/orgaos/{cnpj}/compras/{ano}/{seq}"
POR_PAGINA = 500
TEMPO_MAX_DETALHES = 10 * 60      # segundos por execucao buscando processo/plataforma
SITUACOES_IGNORADAS = {"Revogada", "Anulada", "Suspensa"}
UF_NOME = {"GO": "GOIÁS", "DF": "DISTRITO FEDERAL"}


def log(msg):
    print(f"[{datetime.now():%d/%m %H:%M:%S}] {msg}", flush=True)


# ------------------------------------------------------------------ rede
class Limitador:
    """Espaca as requisicoes para o PNCP nao nos bloquear (erro 429).
    Se ele reclamar, todo mundo pausa e passa a ir mais devagar."""

    def __init__(self, intervalo, maximo=5.0):
        self.intervalo, self.maximo = intervalo, maximo
        self.trava = threading.Lock()
        self.proximo = 0.0

    def vez(self):
        with self.trava:
            agora = time.monotonic()
            inicio = max(agora, self.proximo)
            self.proximo = inicio + self.intervalo
        time.sleep(max(0.0, inicio - time.monotonic()))

    def bloqueado(self, pausa=30):
        with self.trava:
            self.intervalo = min(self.intervalo * 1.5, self.maximo)
            self.proximo = max(self.proximo, time.monotonic() + pausa)


LIM_BUSCA = Limitador(0.3)
LIM_ITENS = Limitador(0.15)
LIM_DETALHE = Limitador(1.5, maximo=10.0)


def baixar_json(url, limitador, tentativas=40):
    """O PNCP recusa muitas conexoes (recusa rapida, ~0,1s) e bloqueia quem pede demais (429).
    Insistimos com calma; se nao der, desistimos e a proxima execucao tenta de novo."""
    for n in range(tentativas):
        limitador.vez()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "radar-licitacoes/2.1"})
            with urllib.request.urlopen(req, timeout=40) as r:
                corpo, status = r.read(), r.status
            if status == 204:
                return []
            if corpo:
                return json.loads(corpo)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                limitador.bloqueado()
                continue
        except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError, OSError):
            pass
        time.sleep(min(0.5 + n * 0.25, 5))
    raise RuntimeError("PNCP nao respondeu")


# ------------------------------------------------------------------ util
def data(txt):
    if not txt:
        return None
    try:
        return datetime.fromisoformat(str(txt)[:19])
    except ValueError:
        return None


def reais(v):
    if not v:
        return None
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def qtd(v):
    if v is None:
        return "?"
    return f"{v:,.0f}".replace(",", ".") if float(v).is_integer() else f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def ler_json(caminho, padrao):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return padrao


def gravar_json(caminho, dados, compacto=False):
    """compacto=True para o arquivo grande; os pequenos ficam 1 item por linha (bom para o git)."""
    caminho.parent.mkdir(exist_ok=True)
    tmp = caminho.with_suffix(".tmp")
    if compacto:
        texto = json.dumps(dados, ensure_ascii=False, separators=(",", ":"))
    else:
        texto = json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True)
    tmp.write_text(texto, encoding="utf-8")
    tmp.replace(caminho)


def config_telegram():
    """No GitHub vem dos segredos (variaveis de ambiente); no computador, do telegram.json."""
    tg = ler_json(TELEGRAM, {})
    token = os.environ.get("TELEGRAM_TOKEN") or tg.get("token")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or tg.get("chat_id")
    return {"token": token, "chat_id": chat_id} if token and chat_id else {}


# ------------------------------------------------------------------ etapa 1: busca
def buscar_termo(termo, ufs):
    """Retorna (editais, completo). Se o PNCP cair no meio, devolve o que ja conseguiu."""
    resultados, pagina = [], 1
    while True:
        params = {"q": termo, "tipos_documento": "edital", "status": "recebendo_proposta",
                  "ordenacao": "-data", "pagina": pagina, "tam_pagina": POR_PAGINA}
        if ufs:
            params["ufs"] = ",".join(ufs)
        try:
            dados = baixar_json(API_BUSCA + "?" + urllib.parse.urlencode(params), LIM_BUSCA, tentativas=60) or {}
        except RuntimeError:
            return resultados, False
        itens = dados.get("items", [])
        resultados.extend(itens)
        if not itens or pagina * POR_PAGINA >= dados.get("total", 0):
            return resultados, True
        pagina += 1


def coletar_candidatos(cfg, agora):
    ufs = [u.upper() for u in cfg.get("estados") or []]
    candidatos, falhas = {}, []
    for termo in cfg["buscas"]:
        itens, completo = buscar_termo(termo, ufs)
        if not completo:
            falhas.append(termo)
            log(f"  busca '{termo}': INCOMPLETA (PNCP instavel) - fica para a proxima execucao")
        novos = 0
        for it in itens:
            chave = it.get("numero_controle_pncp")
            if not chave or chave in candidatos:
                continue
            if it.get("cancelado") or it.get("situacao_nome") in SITUACOES_IGNORADAS:
                continue
            prazo = data(it.get("data_fim_vigencia"))
            if prazo and prazo < agora:
                continue
            partes = (it.get("item_url") or "").strip("/").split("/")
            if len(partes) != 4:
                continue
            candidatos[chave] = {
                "chave": chave, "cnpj": partes[1], "ano": partes[2], "seq": partes[3],
                "numero": it.get("numero"),
                "uf": it.get("uf") or "", "municipio": it.get("municipio_nome") or "",
                "orgao": it.get("orgao_nome") or "", "unidade": it.get("unidade_nome") or "",
                "esfera": it.get("esfera_nome") or "",
                "objeto": (it.get("description") or it.get("title") or "").strip(),
                "modalidade": it.get("modalidade_licitacao_nome") or "",
                "situacao": it.get("situacao_nome") or "",
                "abertura": it.get("data_inicio_vigencia"),
                "prazo": it.get("data_fim_vigencia"),
                "publicado": it.get("data_publicacao_pncp"),
                "valor_global": it.get("valor_global"),
            }
            novos += 1
        log(f"  busca '{termo}': {len(itens)} editais abertos ({novos} novos nesta rodada)")
    return candidatos, falhas


# ------------------------------------------------------------------ etapa 2: itens
def analisar_itens(c):
    """Baixa a lista de itens do edital e decide se ha produto de informatica."""
    url = API_ITENS.format(cnpj=c["cnpj"], ano=c["ano"], seq=c["seq"])
    itens, pagina = [], 1
    while True:
        lote = baixar_json(f"{url}?pagina={pagina}&tamanhoPagina=500", LIM_ITENS)
        if not lote:
            break
        itens.extend(lote)
        if len(lote) < 500:
            break
        pagina += 1

    interesse, soma_geral = [], 0.0
    for i in itens:
        sig = bool(i.get("orcamentoSigiloso"))
        if not sig:
            soma_geral += i.get("valorTotal") or 0
        if i.get("materialOuServico") == "S":
            continue
        cats = categorias_do_item(i.get("descricao"))
        if cats:
            interesse.append({
                "n": i.get("numeroItem"), "descricao": (i.get("descricao") or "").strip(),
                "categorias": cats, "quantidade": i.get("quantidade"),
                "unidade": (i.get("unidadeMedida") or "").strip(),
                "valor_unit": None if sig else (i.get("valorUnitarioEstimado") or None),
                "valor_total": None if sig else (i.get("valorTotal") or None),
                "sigiloso": sig,
                "beneficio": i.get("tipoBeneficio"),   # 1 = exclusiva ME/EPP, 3 = cota reservada ME/EPP
            })

    # Sem lista de itens publicada: decide pelo texto do objeto.
    pelo_objeto = [] if itens else categorias_do_texto(c["objeto"])
    cats = sorted({k for i in interesse for k in i["categorias"]} | set(pelo_objeto))
    # Guarda as descricoes dos materiais: se a lista de produtos mudar, reconfere sem baixar de novo.
    textos = sorted({normalizar(i["descricao"].strip()).strip() for i in itens
                     if i.get("materialOuServico") != "S" and i.get("descricao")})
    return {
        "texto_itens": "\n".join(textos)[:20000],
        "regras": VERSAO_REGRAS,
        "relevante": bool(cats),
        "categorias": cats,
        "itens_interesse": interesse,
        "total_itens_edital": len(itens),
        "valor_itens_soma": soma_geral or None,
        "valor_interesse": sum(i["valor_total"] or 0 for i in interesse) or None,
        "encerramento": c["prazo"],
        "detalhe_ok": False,
        "analisado_em": datetime.now().isoformat(timespec="seconds"),
    }


# ------------------------------------------------------------------ etapa 3: detalhes (opcional)
def completar_detalhe(c, a):
    """Numero do processo, plataforma da disputa e valor estimado oficial."""
    d = baixar_json(API_DETALHE.format(cnpj=c["cnpj"], ano=c["ano"], seq=c["seq"]), LIM_DETALHE, tentativas=8) or {}
    a.update({
        "processo": d.get("processo"),
        "plataforma": d.get("linkSistemaOrigem"),
        "srp": d.get("srp"),
        "valor_oficial": d.get("valorTotalEstimado") or None,
        "abertura": d.get("dataAberturaProposta") or a.get("abertura"),
        "encerramento": d.get("dataEncerramentoProposta") or a.get("encerramento"),
        "detalhe_ok": True,
    })


CAMPOS_DETALHE = ("processo", "plataforma", "srp", "valor_oficial", "abertura", "encerramento", "detalhe_ok")


def precisa_reanalisar(entrada, objeto):
    """A lista de produtos (produtos.py) mudou desde a ultima analise deste edital?
    Reconfere com os itens guardados. So manda baixar de novo se aparecer item NOVO de
    interesse (para pegar quantidade e valor); se for so remocao, ajusta aqui mesmo."""
    a = entrada["analise"]
    if any("beneficio" not in i for i in a.get("itens_interesse") or []):
        return True                           # analise antiga, sem a informacao de ME/EPP
    if a.get("regras") == VERSAO_REGRAS:
        return False
    if "texto_itens" not in a:
        return True
    if a["total_itens_edital"]:
        casam = {l for l in a["texto_itens"].split("\n") if l and categorias_do_item(l)}
        antigas = {normalizar(i["descricao"].strip()).strip() for i in a["itens_interesse"]}
        if casam - antigas:
            return True                       # item novo de interesse: baixa de novo
        mantidos = []
        for i in a["itens_interesse"]:
            i["categorias"] = categorias_do_item(i["descricao"])
            if i["categorias"]:
                mantidos.append(i)
        a["itens_interesse"] = mantidos
        a["categorias"] = sorted({k for i in mantidos for k in i["categorias"]})
        a["valor_interesse"] = sum(i["valor_total"] or 0 for i in mantidos) or None
    else:
        a["categorias"] = sorted(categorias_do_texto(objeto))
    a["relevante"] = bool(a["categorias"])
    a["regras"] = VERSAO_REGRAS
    return False


# ------------------------------------------------------------------ montagem da licitacao final
def montar(c, a, prioritarios):
    prazo = data(a.get("encerramento")) or data(c["prazo"])
    abertura = data(a.get("abertura")) or data(c.get("abertura"))
    dias = (prazo.date() - datetime.now().date()).days if prazo else None
    if a.get("detalhe_ok"):
        processo_txt = a.get("processo") or "não informado"
    else:
        processo_txt = "ver no edital"
    return {**c, **a,
            "link": f"https://pncp.gov.br/app/editais/{c['cnpj']}/{c['ano']}/{c['seq']}",
            "prioritario": c["uf"] in prioritarios,
            "prazo_dt": prazo,
            "prazo_txt": f"{prazo:%d/%m/%Y %H:%M}" if prazo else "não informado",
            "abertura_txt": f"{abertura:%d/%m/%Y %H:%M}" if abertura else "não informado",
            "dias": dias,
            "dias_txt": "" if dias is None else "encerra hoje" if dias == 0 else "encerra amanhã" if dias == 1 else f"faltam {dias} dias",
            "valor_estimado": a.get("valor_oficial") or a.get("valor_itens_soma") or c.get("valor_global") or None,
            "numero_compra": c.get("numero") or "?",
            "processo_txt": processo_txt,
            "objeto_completo": c["objeto"]}


def texto_valor_item(i):
    if i["sigiloso"]:
        return "valor sigiloso"
    if i["valor_unit"]:
        return f"{reais(i['valor_unit'])} un. (total {reais(i['valor_total'])})" if i["valor_total"] else f"{reais(i['valor_unit'])} un."
    return "valor não informado"


def texto_valor_total(l):
    if l.get("valor_estimado"):
        t = reais(l["valor_estimado"])
        if l.get("valor_interesse") and round(l["valor_interesse"], 2) != round(l["valor_estimado"], 2):
            t += f" (itens de informática: {reais(l['valor_interesse'])})"
        return t
    if l["itens_interesse"] and all(i["sigiloso"] for i in l["itens_interesse"]):
        return "sigiloso (o órgão não divulgou)"
    return "não informado"


# ------------------------------------------------------------------ telegram
def mensagem_telegram(l):
    e = html.escape
    cab = "⭐ " if l["prioritario"] else ""
    linhas = [cab + f"🏛 <b>{e(l['orgao'])}</b>", f"📍 {e(l['municipio'])} / {e(l['uf'])}", "🛒 <b>Produtos:</b>"]
    if l["itens_interesse"]:
        for i in l["itens_interesse"][:8]:
            linhas.append(f"  • {e(i['descricao'][:70])} — {qtd(i['quantidade'])} {e(i['unidade'])}")
            maximo = "sigiloso" if i.get("sigiloso") else reais(i["valor_unit"]) if i.get("valor_unit") else "não informado"
            pago = f"~{reais(i['pago_antes'])} ({i['pago_n']} licit.)" if i.get("pago_antes") else "sem referência ainda"
            linhas.append(f"     💰 Máx.: <b>{maximo}</b> | Pago antes: {pago}")
        if len(l["itens_interesse"]) > 8:
            linhas.append(f"  … e mais {len(l['itens_interesse']) - 8} itens")
    else:
        linhas.append(f"  {e(l['objeto_completo'][:200])}")
    linhas += [
        f"📅 <b>Início:</b> {l['abertura_txt']}",
        f"⏰ <b>Encerra:</b> {l['prazo_txt']} ({l['dias_txt']})",
        f"🔗 <a href=\"{l['link']}\">Ver licitação (PNCP, portal oficial)</a>",
    ]
    if l.get("plataforma"):
        site = urllib.parse.urlparse(l["plataforma"]).netloc.removeprefix("www.") or "site"
        linhas.append(f"🖥 Onde dar o lance: <a href=\"{e(l['plataforma'])}\">{e(site)}</a>")
    return "\n".join(linhas)


def enviar_telegram(tg, texto, botoes=None):
    dados = {"chat_id": tg["chat_id"], "text": texto[:4096], "parse_mode": "HTML", "disable_web_page_preview": "true"}
    if botoes:
        dados["reply_markup"] = json.dumps({"inline_keyboard": botoes})
    corpo = urllib.parse.urlencode(dados).encode()
    for _ in range(4):
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{tg['token']}/sendMessage", corpo, timeout=30) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except urllib.error.HTTPError as err:
            if err.code == 429:          # muitas mensagens: o Telegram pede para esperar
                time.sleep(int(json.loads(err.read()).get("parameters", {}).get("retry_after", 5)) + 1)
                continue
            log(f"Telegram recusou: {err.code} {err.read()[:200]!r}")
            return False
        except Exception as err:  # noqa: BLE001
            log(f"Telegram erro: {type(err).__name__}")
        time.sleep(3)
    return False


class Progresso:
    """Uma mensagem no Telegram que vai sendo atualizada como tela de carregamento."""
    def __init__(self, tg):
        self.tg, self.id, self.ultima = tg, None, 0
        self.inicio = time.monotonic()

    def _chamar(self, metodo, dados):
        try:
            corpo = urllib.parse.urlencode(dados).encode()
            with urllib.request.urlopen(f"https://api.telegram.org/bot{self.tg['token']}/{metodo}", corpo, timeout=20) as r:
                return json.loads(r.read()).get("result")
        except Exception:  # noqa: BLE001  (progresso nunca derruba a busca)
            return None

    def mostrar(self, etapa, feito=None, total=None, extra="", forcar=False):
        if not self.tg or (not forcar and time.monotonic() - self.ultima < 20):
            return
        self.ultima = time.monotonic()
        linhas = ["🔎 <b>Radar buscando licitações...</b>", "", etapa]
        if feito is not None and total:
            pct = int(feito * 100 / total)
            linhas.append(f"{'▓' * (pct // 10)}{'░' * (10 - pct // 10)} {pct}%  ({feito}/{total})")
        if extra:
            linhas.append(extra)
        linhas.append(f"\n⏱ {int((time.monotonic() - self.inicio) // 60)} min rodando")
        dados = {"chat_id": self.tg["chat_id"], "text": "\n".join(linhas), "parse_mode": "HTML"}
        if self.id is None:
            r = self._chamar("sendMessage", dados)
            self.id = r and r.get("message_id")
        else:
            self._chamar("editMessageText", {**dados, "message_id": self.id})


def enviar_documento(tg, caminho, nome, legenda):
    """Manda um arquivo (o relatorio) no Telegram; no celular ele abre no navegador."""
    if not caminho.exists() or caminho.stat().st_size > 45 * 1024 * 1024:
        return False
    fronteira = "radar" + os.urandom(8).hex()
    partes = [f'--{fronteira}\r\nContent-Disposition: form-data; name="{campo}"\r\n\r\n{valor}\r\n'.encode()
              for campo, valor in (("chat_id", tg["chat_id"]), ("caption", legenda[:1024]), ("parse_mode", "HTML"))]
    partes.append(f'--{fronteira}\r\nContent-Disposition: form-data; name="document"; filename="{nome}"\r\n'
                  f'Content-Type: text/html\r\n\r\n'.encode() + caminho.read_bytes() + b"\r\n")
    req = urllib.request.Request(f"https://api.telegram.org/bot{tg['token']}/sendDocument",
                                 b"".join(partes) + f"--{fronteira}--\r\n".encode(),
                                 {"Content-Type": f"multipart/form-data; boundary={fronteira}"})
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except urllib.error.HTTPError as err:
            if err.code == 429:
                time.sleep(int(json.loads(err.read()).get("parameters", {}).get("retry_after", 5)) + 1)
                continue
            log(f"Telegram recusou o arquivo: {err.code}")
            return False
        except Exception as err:  # noqa: BLE001
            log(f"Telegram erro ao mandar o arquivo: {type(err).__name__}")
        time.sleep(3)
    return False


def resumo_brasil(novas):
    """Uma mensagem so com as licitacoes novas fora dos estados prioritarios."""
    e = html.escape
    por_uf = Counter(l["uf"] for l in novas)
    por_cat = Counter(c for l in novas for c in l["categorias"])
    maiores = sorted((l for l in novas if l.get("valor_interesse")), key=lambda l: -l["valor_interesse"])[:5]
    linhas = [f"🇧🇷 <b>Resumo do Brasil</b>: {len(novas)} licitações novas em outros estados", "",
              "<b>Por estado:</b> " + ", ".join(f"{e(uf)} {n}" for uf, n in por_uf.most_common()), "",
              "<b>Por produto:</b>"]
    linhas += [f"  • {e(c)}: {n}" for c, n in por_cat.most_common(10)]
    if maiores:
        linhas += ["", "💰 <b>Maiores valores nos itens de interesse:</b>"]
        linhas += [f"  • {e(l['uf'])}, {e(l['municipio'])}: {reais(l['valor_interesse'])}, prazo {l['prazo_txt'][:5]}, "
                   f"<a href=\"{l['link']}\">ver edital</a>" for l in maiores]
    linhas += ["", "📎 A lista completa, com todos os links, vem no arquivo abaixo (abra no navegador)."]
    return "\n".join(linhas)


# ------------------------------------------------------------------ relatorio
def gerar_html(lics, agora, novos, falhas):
    """Painel facil de ler (celular e computador): um cartao por licitacao, com preco por item."""
    e = html.escape
    cartoes = []
    for l in lics:
        linhas = []
        for i in l["itens_interesse"][:20]:
            maximo = "sigiloso" if i.get("sigiloso") else (reais(i.get("valor_unit")) or "—")
            pago = f"{reais(i['pago_antes'])}<small> ({i['pago_n']})</small>" if i.get("pago_antes") else "—"
            linhas.append(f"<tr><td>{e(i['descricao'][:110])}</td><td class=n>{qtd(i['quantidade'])} {e(i['unidade'][:6])}</td>"
                          f"<td class=n><b>{maximo}</b></td><td class=n>{pago}</td></tr>")
        if len(l["itens_interesse"]) > 20:
            linhas.append(f"<tr><td colspan=4><small>… e mais {len(l['itens_interesse']) - 20} itens</small></td></tr>")
        dias = l["dias"]
        cor = "ur" if dias is not None and dias <= 3 else "ok"
        tabela = (f"<table><tr><th>Produto</th><th>Qtd</th><th>Máx. edital</th><th>Pago antes</th></tr>{''.join(linhas)}</table>"
                  if linhas else f"<p>{e(l['objeto_completo'][:300])}</p>")
        cartoes.append(f"""<article data-uf="{l['uf']}" data-d="{dias if dias is not None else 999}" class="{'go' if l['prioritario'] else ''}{' nv' if l['chave'] in novos else ''}">
<div class=top><span class="pz {cor}">⏰ {l['dias_txt'] or 'prazo ?'}</span>{'<span class=novo>NOVO</span>' if l['chave'] in novos else ''}</div>
<h2>{'⭐ ' if l['prioritario'] else ''}{e(l['orgao'])}</h2>
<div class=mu>📍 {e(l['municipio'])}/{l['uf']} · 📅 {l['abertura_txt']} até <b>{l['prazo_txt']}</b></div>
{tabela}
<a class=bt href="{l['link']}" target="_blank">Abrir licitação</a></article>""")
    aviso = f'<p class=av>⚠️ O PNCP falhou em algumas buscas; a lista pode estar incompleta.</p>' if falhas else ""
    return f"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Radar de Licitações</title>
<style>
:root{{--bg:#f3f4f6;--cd:#fff;--tx:#111827;--mu:#6b7280;--bd:#e5e7eb;--ac:#2563eb;--ur:#dc2626;--ok:#059669;--hl:#fef3c7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1115;--cd:#1a1d23;--tx:#e5e7eb;--mu:#9ca3af;--bd:#2d323b;--ac:#60a5fa;--ur:#f87171;--ok:#34d399;--hl:#3b3212}}}}
*{{box-sizing:border-box}} body{{margin:0;font:15px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--tx)}}
.wr{{max-width:900px;margin:auto;padding:16px}} h1{{font-size:20px;margin:0 0 2px}} .mu,small{{color:var(--mu)}}
.f{{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0;position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:2}}
.f button{{border:1px solid var(--bd);background:var(--cd);color:var(--tx);border-radius:999px;padding:8px 14px;font:inherit;cursor:pointer}}
.f button.on{{background:var(--ac);border-color:var(--ac);color:#fff}} .f input{{flex:1 1 100%;padding:10px 12px;border:1px solid var(--bd);border-radius:10px;background:var(--cd);color:var(--tx);font:inherit}}
article{{background:var(--cd);border:1px solid var(--bd);border-radius:14px;padding:14px;margin:0 0 12px}}
article.go{{border-left:5px solid #f59e0b}} h2{{font-size:16px;margin:6px 0 2px}}
.top{{display:flex;gap:8px;align-items:center}} .pz{{font-weight:700;font-size:13px}} .pz.ur{{color:var(--ur)}} .pz.ok{{color:var(--ok)}}
.novo{{background:var(--ok);color:#fff;font-size:11px;font-weight:700;padding:2px 7px;border-radius:6px}}
table{{width:100%;border-collapse:collapse;margin:10px 0;font-size:14px}} th{{text-align:left;font-size:11px;text-transform:uppercase;color:var(--mu);border-bottom:1px solid var(--bd);padding:4px}}
td{{padding:6px 4px;border-bottom:1px solid var(--bd);vertical-align:top}} td.n{{white-space:nowrap;text-align:right}} th:not(:first-child){{text-align:right}}
.bt{{display:block;text-align:center;background:var(--ac);color:#fff;text-decoration:none;padding:10px;border-radius:10px;font-weight:600}}
.av{{background:var(--hl);padding:8px 12px;border-radius:8px}}
@media (max-width:560px){{table,tbody,tr{{display:block}} tr:first-child{{display:none}} tr{{padding:6px 0;border-bottom:1px solid var(--bd)}} td{{display:inline-block;border:0;padding:1px 6px 1px 0}} td:first-child{{display:block;font-weight:600}} td.n:nth-child(3)::before{{content:"Máx: "}} td.n:nth-child(4)::before{{content:"Pago antes: "}}}}
</style></head><body><div class=wr>
<h1>📋 Radar de Licitações</h1>
<div class=mu>Atualizado {agora:%d/%m/%Y %H:%M} · só online e com itens para ME/EPP (MEI) · <b>Máx.</b> = teto do edital · <b>Pago antes</b> = preço que ganhou em licitações parecidas</div>{aviso}
<div class=f><button data-v=go class=on>⭐ Goiás</button><button data-v=br>Brasil</button><button data-v=ur>⏰ Até 3 dias</button><button data-v=nv>Novas</button>
<input id=q placeholder="Buscar produto, cidade ou órgão..."></div>
<p class=mu id=ct></p>{''.join(cartoes)}</div>
<script>
const bs=[...document.querySelectorAll('.f button')],q=document.getElementById('q'),cs=[...document.querySelectorAll('article')];let m='go',x={{ur:0,nv:0}};
bs.forEach(b=>b.onclick=()=>{{const v=b.dataset.v;if(v==='go'||v==='br'){{m=v;bs.slice(0,2).forEach(o=>o.classList.toggle('on',o===b))}}else{{x[v]^=1;b.classList.toggle('on')}}f()}});
function f(){{const t=q.value.toLowerCase();let n=0;cs.forEach(c=>{{const ok=(m==='br'||c.classList.contains('go'))&&(!x.ur||+c.dataset.d<=3)&&(!x.nv||c.classList.contains('nv'))&&(!t||c.textContent.toLowerCase().includes(t));c.style.display=ok?'':'none';n+=ok}});document.getElementById('ct').textContent=n+' licitações'}}
q.oninput=f;f();
</script></body></html>"""


def gerar_csv(lics):
    with REL_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["UF", "Municipio", "Orgao", "Categorias", "Objeto", "Itens de interesse (qtd / valor)",
                    "Valor estimado", "Abertura propostas", "Prazo final propostas", "Modalidade",
                    "Compra", "Processo", "Link PNCP", "Plataforma"])
        for l in lics:
            itens = " | ".join(f"{i['descricao'][:80]} = {qtd(i['quantidade'])} {i['unidade']} ({texto_valor_item(i)})"
                               for i in l["itens_interesse"])
            w.writerow([l["uf"], l["municipio"], l["orgao"], ", ".join(l["categorias"]), l["objeto_completo"], itens,
                        texto_valor_total(l), l["abertura_txt"], l["prazo_txt"], l["modalidade"],
                        f"{l['numero_compra']}/{l['ano']}", l["processo_txt"], l["link"], l.get("plataforma") or ""])


# ------------------------------------------------------------------ principal
def main():
    sem_telegram = "--sem-telegram" in sys.argv
    cfg = ler_json(CONFIG, None)
    if cfg is None:
        sys.exit("ERRO: o config.json sumiu ou tem erro de digitacao (virgula ou aspas). Desfaca a ultima alteracao.")
    prioritarios = {u.upper() for u in cfg.get("estados_prioritarios") or []}
    agora = datetime.now()
    estado = ler_json(ESTADO, {})      # controle do Telegram (ativacao, ultimo envio) e da execucao diaria
    if "--uma-vez-por-dia" in sys.argv:
        # O agendador chama varias vezes por dia: so roda em dia util (seg-sex) e uma vez por dia.
        # Se a execucao falhar (sem internet, PNCP fora do ar), a chamada seguinte tenta de novo.
        if agora.weekday() >= 5 or estado.get("ultima_execucao_ok") == agora.date().isoformat():
            log("Já rodou hoje (ou é fim de semana): nada a fazer.")
            return
    if os.environ.get("GITHUB_OUTPUT"):            # avisa o GitHub que houve execucao (para guardar o cache)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("rodou=true\n")
    base = ler_json(BASE, {})          # chave -> {"analise", "visto", "edital"}
    avisados = ler_json(AVISADOS, {})  # chave -> prazo final (para limpar depois)
    for k, v in base.items():          # a versao antiga guardava o aviso dentro da base
        if v.pop("notificado", False):
            avisados.setdefault(k, v["analise"].get("encerramento"))

    prog = Progresso(None if sem_telegram else config_telegram())
    prog.mostrar("1/4 Pesquisando editais abertos no PNCP...", forcar=True)

    # ---- 1. busca
    log("Etapa 1/4: pesquisando editais abertos no PNCP...")
    candidatos, falhas = coletar_candidatos(cfg, agora)
    log(f"  {len(candidatos)} editais candidatos (sem repetição)")

    # ---- 2. itens
    pendentes = [c for k, c in candidatos.items() if k not in base or precisa_reanalisar(base[k], c["objeto"])]
    log(f"Etapa 2/4: conferindo os itens de {len(pendentes)} editais (novos ou afetados por mudança na lista de produtos)...")
    feitos = relevantes = 0
    prog.mostrar(f"2/4 Conferindo itens: {len(candidatos)} editais encontrados", 0, len(pendentes), forcar=True)
    inicio = time.monotonic()

    def tarefa(c):
        try:
            return c, analisar_itens(c)
        except RuntimeError:
            return c, None              # tenta de novo na proxima execucao

    with ThreadPoolExecutor(max_workers=8) as ex:
        for futuro in as_completed([ex.submit(tarefa, c) for c in pendentes]):
            c, a = futuro.result()
            feitos += 1
            if a is not None:
                antigo = base.get(c["chave"])
                if antigo and antigo["analise"].get("detalhe_ok"):
                    for campo in CAMPOS_DETALHE:          # nao perde processo/plataforma ja buscados
                        a[campo] = antigo["analise"].get(campo)
                base[c["chave"]] = {"analise": a,
                                    "visto": antigo["visto"] if antigo else agora.date().isoformat(),
                                    "edital": c if a["relevante"] else None}
                relevantes += a["relevante"]
            prog.mostrar("2/4 Conferindo os itens dos editais", feitos, len(pendentes),
                         f"💻 {relevantes} com informática")
            if feitos % 200 == 0:
                faltam = (len(pendentes) - feitos) / (feitos / (time.monotonic() - inicio)) / 60
                log(f"  {feitos}/{len(pendentes)} conferidos, {relevantes} com informática (faltam ~{faltam:.0f} min)")
                gravar_json(BASE, base, compacto=True)
    gravar_json(BASE, base, compacto=True)
    log(f"  {relevantes} editais novos com itens de informática")

    # ---- seleciona as licitacoes de informatica abertas
    selecionados = {}
    for k, c in candidatos.items():
        if k in base and base[k]["analise"]["relevante"]:
            base[k]["edital"] = c                      # dados mais recentes (prazo, situacao)
            selecionados[k] = c
    if falhas:
        # Alguma busca falhou: mantem as ja conhecidas que nao apareceram desta vez
        # (provavelmente sumiram so por causa da falha do PNCP).
        for k, v in base.items():
            if k not in selecionados and v["analise"]["relevante"] and v.get("edital"):
                selecionados[k] = v["edital"]
    # So o que MEI pode disputar sem concorrer com empresa grande: itens exclusivos ou com cota para ME/EPP
    if cfg.get("somente_me_epp", True):
        selecionados = {k: c for k, c in selecionados.items()
                        if any(i.get("beneficio") in (1, 3) for i in base[k]["analise"]["itens_interesse"])}
    # So licitacoes online: tira as presenciais (precisa ir pessoalmente) e os leiloes (o governo vendendo)
    selecionados = {k: c for k, c in selecionados.items()
                    if not re.search(r"presencial|leil", c.get("modalidade") or "", re.I)}
    selecionados = {k: c for k, c in selecionados.items()
                    if not data(base[k]["analise"].get("encerramento") or c["prazo"])
                    or data(base[k]["analise"].get("encerramento") or c["prazo"]) >= agora}

    # ---- 3. detalhes (processo e plataforma), com limite de tempo
    falta = [k for k in selecionados if not base[k]["analise"].get("detalhe_ok")]
    falta.sort(key=lambda k: (k in avisados, selecionados[k]["uf"] not in prioritarios,
                              selecionados[k]["prazo"] or "9999"))
    log(f"Etapa 3/4: buscando processo e plataforma de {len(falta)} licitações (máx. {TEMPO_MAX_DETALHES // 60} min)...")
    prog.mostrar("3/4 Buscando processo e plataforma", 0, len(falta), forcar=True)
    limite, completados = time.monotonic() + TEMPO_MAX_DETALHES, 0
    for k in falta:
        if time.monotonic() > limite:
            break
        try:
            completar_detalhe(selecionados[k], base[k]["analise"])
            completados += 1
            prog.mostrar("3/4 Buscando processo e plataforma", completados, len(falta))
        except RuntimeError:
            pass
    gravar_json(BASE, base, compacto=True)
    log(f"  {completados} completadas" + (f", {len(falta) - completados} ficam para a próxima execução" if completados < len(falta) else ""))

    lics = [montar(c, base[k]["analise"], prioritarios) for k, c in selecionados.items()]
    lics.sort(key=lambda l: (not l["prioritario"], l["prazo_dt"] or datetime.max))
    if cfg.get("somente_me_epp", True):
        for l in lics:                        # mostra so os itens que MEI disputa
            l["itens_interesse"] = [i for i in l["itens_interesse"] if i.get("beneficio") in (1, 3)]
    a_notificar = [l for l in lics if l["chave"] not in avisados]

    # ---- referencia de preco: coleta precos pagos em licitacoes encerradas e compara item a item
    precos = Precos(PRECOS)
    prog.mostrar("3/4 Juntando preços pagos em licitações passadas...", forcar=True)
    precos.coletar(cfg["buscas"], baixar_json, LIM_BUSCA, LIM_ITENS, API_BUSCA, API_ITENS, log,
                   minutos=cfg.get("minutos_precos", 15))
    precos.gravar()
    for l in lics:
        for i in l["itens_interesse"]:
            i["pago_antes"], i["pago_n"] = precos.referencia(i["descricao"], i["categorias"], i["unidade"])

    # ---- 4. relatorio e avisos
    log("Etapa 4/4: relatório e avisos")
    prog.mostrar(f"✅ Busca concluída: {len(lics)} licitações de informática abertas. Enviando avisos...", forcar=True)
    REL_HTML.write_text(gerar_html(lics, agora, {l["chave"] for l in a_notificar}, falhas), encoding="utf-8")
    gerar_csv(lics)

    tg = config_telegram()
    enviados = 0
    hoje = agora.date().isoformat()
    resumidas = []

    def marcar(l):
        avisados[l["chave"]] = l.get("encerramento") or l.get("prazo")

    if sem_telegram or not tg:
        log("  Telegram não configurado/desligado: nada enviado")
    else:
        siglas = ", ".join(sorted(prioritarios)) or "-"
        # "prioritarios": uma mensagem por licitacao so dos estados prioritarios; as novas do resto
        # do Brasil vao juntas num resumo diario com o relatorio em anexo. "todos": uma por licitacao.
        todos = str(cfg.get("alertas_individuais", "prioritarios")).strip().lower() == "todos"
        individuais = [l for l in a_notificar if todos or l["prioritario"]]
        resumidas = [l for l in a_notificar if not (todos or l["prioritario"])]
        primeira = not estado.get("telegram_ativado_em")
        if primeira:
            # Primeiro envio: evita centenas de mensagens de uma vez. Manda as dos estados
            # prioritarios; as outras vao no arquivo do relatorio.
            como = ("cada licitação NOVA do Brasil chega aqui, uma por mensagem" if todos else
                    f"cada licitação NOVA de {siglas} chega aqui, uma por mensagem, e as novas do resto "
                    f"do Brasil chegam juntas num resumo, com o arquivo completo")
            if enviar_telegram(tg, f"✅ <b>Radar de Licitações ativado!</b>\n\n"
                                   f"Hoje há <b>{len(lics)}</b> licitações abertas com produtos que você vende, "
                                   f"<b>{sum(l['prioritario'] for l in lics)}</b> em {siglas}.\n"
                                   f"Agora vou te mandar as de {siglas}. As do resto do Brasil estão no "
                                   f"arquivo que vem no final.\n\n"
                                   f"Daqui pra frente, todo dia útil, {como}."):
                estado["telegram_ativado_em"] = agora.isoformat(timespec="seconds")
                estado["ultimo_envio"] = hoje
                individuais = [l for l in a_notificar if l["prioritario"]]
                resumidas = [l for l in a_notificar if not l["prioritario"]]
            else:
                individuais = resumidas = []      # Telegram fora do ar: tenta tudo de novo na proxima execucao
        historico = ler_json(HISTORICO, {})
        for l in individuais:
            botoes = [[{"text": "📝 Cotar", "callback_data": f"c|{l['chave']}"[:64]}],
                      [{"text": "🏆 Ganhei", "callback_data": f"g|{l['chave']}"[:64]},
                       {"text": "❌ Perdi", "callback_data": f"p|{l['chave']}"[:64]}]]
            if enviar_telegram(tg, mensagem_telegram(l), botoes):
                marcar(l)
                historico[l["chave"]] = {
                    "orgao": l["orgao"], "local": f"{l['municipio']}/{l['uf']}",
                    "produtos": ", ".join(sorted({i["descricao"][:40] for i in l["itens_interesse"]}))[:200]
                                or l["objeto_completo"][:200],
                    "inicio": l["abertura_txt"], "prazo": l.get("encerramento") or l.get("prazo"),
                    "prazo_txt": l["prazo_txt"], "link": l["link"], "avisado": hoje,
                    "plataforma": l.get("plataforma"),
                    "itens": [[i["descricao"][:90], i["quantidade"], i["unidade"],
                               None if i.get("sigiloso") else i.get("valor_unit"), i.get("pago_antes")]
                              for i in l["itens_interesse"][:25]]}
                gravar_json(HISTORICO, historico)
                enviados += 1
                estado["ultimo_envio"] = hoje
                gravar_json(AVISADOS, avisados)
            time.sleep(1.2)
        if resumidas or (primeira and estado.get("telegram_ativado_em")):
            # No primeiro envio o resumo nao e necessario: a mensagem de ativacao ja deu os numeros.
            if primeira or enviar_telegram(tg, resumo_brasil(resumidas)):
                for l in resumidas:
                    marcar(l)
                estado["ultimo_envio"] = hoje
                legenda = (f"📊 <b>Relatório completo</b>: {len(lics)} licitações abertas ({agora:%d/%m %H:%M}).\n"
                           f"Abra no navegador. Dá para filtrar por estado, por produto e só as novas.")
                if not enviar_documento(tg, REL_HTML, f"radar-licitacoes-{agora:%d-%m}.html", legenda):
                    log("  não consegui mandar o arquivo do relatório")
            else:
                resumidas = []
        # Sinal de vida: se a execucao do dia nao teve nada novo, avisa que o radar rodou.
        # Se num dia util nao chegar NENHUMA mensagem, e porque o radar nao rodou (veja a aba Actions no GitHub).
        if estado.get("telegram_ativado_em") and estado.get("ultimo_envio") != agora.date().isoformat():
            aviso_falha = f"\n⚠️ O PNCP falhou em {len(falhas)} buscas; tento de novo mais tarde." if falhas else ""
            if enviar_telegram(tg, f"🟢 Radar rodou hoje às {agora:%H:%M}. Nenhuma licitação nova desde o último aviso.\n"
                                   f"{len(lics)} licitações de informática seguem abertas no Brasil "
                                   f"({sum(l['prioritario'] for l in lics)} em {siglas}).{aviso_falha}"):
                estado["ultimo_envio"] = hoje
        gravar_json(AVISADOS, avisados)
        gravar_json(ESTADO, estado)
        log(f"  Telegram: {enviados} alerta(s) individual(is), {len(resumidas)} no resumo do Brasil")

    # limpeza: esquece editais encerrados ha mais de 60 dias
    limite_dt = (agora - timedelta(days=60)).isoformat()
    for k in [k for k, v in base.items() if (v["analise"].get("encerramento") or "9999") < limite_dt]:
        del base[k]
    for k in [k for k, prazo in avisados.items() if (prazo or "9999") < limite_dt]:
        del avisados[k]
    gravar_json(BASE, base, compacto=True)
    gravar_json(AVISADOS, avisados)

    # Execucao do dia so conta como feita se o PNCP respondeu a maior parte das buscas.
    if candidatos and len(falhas) <= len(cfg["buscas"]) // 2:
        estado["ultima_execucao_ok"] = agora.date().isoformat()
    gravar_json(ESTADO, estado)

    log(f"PRONTO: {len(lics)} licitações de informática abertas | {len(a_notificar)} novas | {enviados} avisadas no Telegram"
        + (f" | buscas com falha: {', '.join(falhas)}" if falhas else ""))
    log(f"Relatório: {REL_HTML}")


if __name__ == "__main__":
    main()
