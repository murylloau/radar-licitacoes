"""Analisa uma licitacao PNCP enviada pelo usuario no Telegram."""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from precos import Precos
from produtos import categorias_do_item

API_ITENS = "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens"


def baixar(url):
    req = urllib.request.Request(url, headers={"User-Agent": "radar-licitacoes/2.1"})
    with urllib.request.urlopen(req, timeout=35) as r:
        return json.loads(r.read())


def identificar(link):
    texto = urllib.parse.unquote((link or "").strip())
    m = re.search(r"(\d{14})[/-](\d{4})[/-](\d{1,6})(?:\D|$)", texto)
    if not m:
        raise ValueError("Não consegui identificar CNPJ, ano e sequência. Envie o link público do PNCP.")
    return tuple(m.groups())


def reais(v):
    if v is None:
        return "não informado"
    return "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def analisar(link, caminho_precos):
    cnpj, ano, seq = identificar(link)
    url = API_ITENS.format(cnpj=cnpj, ano=ano, seq=seq)
    try:
        dados = baixar(url + "?pagina=1&tamanhoPagina=500")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError("O PNCP não encontrou essa contratação. Confira o link.") from e
        raise
    if isinstance(dados, dict):
        itens = dados.get("itens") or dados.get("data") or dados.get("items") or dados.get("resultado") or []
        total_paginas = int(dados.get("totalPaginas") or dados.get("total_paginas") or 1)
        for pagina in range(2, min(total_paginas, 20) + 1):
            proxima = baixar(url + f"?pagina={pagina}&tamanhoPagina=500")
            lote = (proxima.get("itens") or proxima.get("data") or proxima.get("items") or []) if isinstance(proxima, dict) else (proxima or [])
            if not lote:
                break
            itens.extend(lote)
    else:
        itens = dados or []
    if not itens:
        return "Não encontrei itens publicados para essa licitação."
    historico = Precos(caminho_precos)
    linhas = ["<b>📊 Análise da licitação</b>", f'<a href="{html.escape(link, quote=True)}">Abrir edital no PNCP</a>', ""]
    total = 0
    for item in itens:
        if item.get("materialOuServico") == "S":
            continue
        descricao = (item.get("descricao") or "").strip()
        if not descricao:
            continue
        estimado = item.get("valorUnitarioEstimado") or None
        quantidade = item.get("quantidade")
        unidade = item.get("unidadeMedida") or "un."
        categorias = categorias_do_item(descricao)
        pago, n = historico.referencia(descricao, categorias, unidade) if categorias else (None, 0)
        linhas.append(f"<b>Item {html.escape(str(item.get('numeroItem') or '?'))}:</b> {html.escape(descricao[:180])}")
        linhas.append(f"Quantidade: {html.escape(str(quantidade if quantidade is not None else '?'))} {html.escape(str(unidade))}")
        linhas.append(f"Preço unitário estimado no edital: <b>{reais(estimado)}</b>")
        linhas.append(f"Mediana paga em compras anteriores: <b>{reais(pago) if pago else 'sem histórico comparável'}</b>" + (f" ({n} referências)" if n else ""))
        linhas.append("")
        total += 1
    if not total:
        return "A contratação foi localizada, mas não encontrei itens de material para analisar."
    linhas.append("<i>O valor estimado do edital não é necessariamente o teto final do lance. O histórico é uma mediana de itens semelhantes do PNCP, não cotação atual de fornecedor. Confira especificações, frete e tributos antes de definir seu preço.</i>")
    return "\n".join(linhas)[:3900]
