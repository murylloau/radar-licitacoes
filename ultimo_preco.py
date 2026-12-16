"""Para cada produto das licitações abertas no histórico, procura no PNCP quanto o governo
PAGOU de verdade (preço homologado) nas compras mais recentes do mesmo produto:
primeiro no próprio órgão, depois em Goiás e, se não achar, no Brasil.

Gera dados/ultimo_preco.json. Só lê dados públicos, não envia nada a ninguém."""
import json
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

from buscar_licitacoes import API_BUSCA, API_ITENS, LIM_BUSCA, LIM_ITENS, baixar_json, log
from produtos import normalizar

PASTA = Path(__file__).resolve().parent
HIST = PASTA / "dados" / "historico.json"
SAIDA = PASTA / "dados" / "ultimo_preco.json"
API_PUBLICACAO = "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao"
MAX_REFS = 6                 # quantas vendas recentes guardar por produto
MAX_EDITAIS = 60             # editais encerrados lidos por busca
TEMPO_MAX = 50 * 60

# produto -> (texto da busca no PNCP, grupos de palavras que o item comprado precisa ter)
# Cada grupo é "qualquer uma destas palavras".
REGRAS = [
    (r"pen ?drive.*\b8 ?gb", "pen drive 8gb", [["pen", "pendrive"], ["8gb", "8"]]),
    (r"pen ?drive.*\b16 ?gb", "pen drive 16gb", [["pen", "pendrive"], ["16gb", "16"]]),
    (r"pen ?drive.*\b32 ?gb", "pen drive 32gb", [["pen", "pendrive"], ["32gb", "32"]]),
    (r"mouse pad", "mouse pad", [["mouse"], ["pad", "mousepad"]]),
    (r"^mouse", "mouse com fio usb", [["mouse"], ["usb", "fio"]]),
    (r"apoio punho", "apoio de punho teclado", [["apoio"], ["punho"]]),
    (r"teclado.*sem fio", "teclado sem fio", [["teclado"], ["sem"], ["fio"]]),
    (r"teclado", "teclado usb", [["teclado"], ["usb", "fio"]]),
    (r"estacao de trabalho", "computador desktop", [["computador", "desktop", "microcomputador", "estacao"]]),
    (r"desktop", "computador desktop", [["computador", "desktop", "microcomputador"]]),
    (r"tablet", "tablet", [["tablet"]]),
    (r"notebook", "notebook", [["notebook"]]),
    (r"monitor portatil|filmadora", "filmadora", [["filmadora"]]),
    (r"monitor", "monitor 24 polegadas", [["monitor"], ["23", "24", "238", "polegadas"]]),
    (r"impressora.*3 ?d", "impressora 3d", [["impressora"], ["3d"]]),
    (r"tanque|eco ?tank|jato tinta|colorida", "multifuncional tanque de tinta", [["multifuncional", "impressora"], ["tanque", "ecotank", "tinta"]]),
    (r"laser|brother", "multifuncional laser", [["multifuncional", "impressora"], ["laser"]]),
    (r"scanner", "scanner", [["scanner"]]),
    (r"curta distancia", "projetor", [["projetor"]]),
    (r"projetor", "projetor multimidia", [["projetor", "datashow"]]),
    (r"caixa (de som|acustica)", "caixa de som amplificada", [["caixa"], ["som", "acustica"]]),
    (r"nobreak|estabilizador", "nobreak", [["nobreak"]]),
]


def palavras(t):
    return set(re.findall(r"[a-z0-9]+", normalizar(t or "")))


def regra(descricao):
    d = normalizar(descricao or "")
    for padrao, busca, grupos in REGRAS:
        if re.search(padrao, d):
            return busca, grupos
    return None, None


def combina(descricao, grupos):
    p = palavras(descricao)
    return all(any(g in p for g in grupo) for grupo in grupos)


def parecido(a, b):
    pa, pb = palavras(a), palavras(b)
    return len(pa & pb) / max(1, len(pa | pb))


_cache_itens = {}


def itens_da_compra(cnpj, ano, seq):
    chave = (cnpj, str(ano), str(seq))
    if chave not in _cache_itens:
        url = API_ITENS.format(cnpj=cnpj, ano=ano, seq=seq)
        try:
            _cache_itens[chave] = baixar_json(f"{url}?pagina=1&tamanhoPagina=500", LIM_ITENS, tentativas=15) or []
        except RuntimeError:
            _cache_itens[chave] = []
    return _cache_itens[chave]


def vendas_na_compra(cnpj, ano, seq, grupos, info):
    """Itens desta compra que batem com o produto e já têm preço homologado."""
    achados = []
    for i in itens_da_compra(cnpj, ano, seq):
        if not isinstance(i, dict) or not i.get("temResultado") or i.get("materialOuServico") == "S":
            continue
        if not combina(i.get("descricao"), grupos):
            continue
        url = API_ITENS.format(cnpj=cnpj, ano=ano, seq=seq) + f"/{i['numeroItem']}/resultados"
        try:
            res = baixar_json(url, LIM_ITENS, tentativas=15) or []
        except RuntimeError:
            continue
        for r in res:
            v = r.get("valorUnitarioHomologado") or 0
            if v <= 0:
                continue
            achados.append({
                "valor": round(float(v), 2),
                "data": (r.get("dataResultado") or r.get("dataInclusao") or info.get("data") or "")[:10],
                "orgao": info.get("orgao", ""),
                "cidade": info.get("cidade", ""),
                "uf": info.get("uf", ""),
                "descricao": (i.get("descricao") or "")[:200],
                "quantidade": i.get("quantidade"),
                "estimado": i.get("valorUnitarioEstimado"),
                "fornecedor": r.get("nomeRazaoSocialFornecedor") or "",
                "link": f"https://pncp.gov.br/app/editais/{cnpj}/{ano}/{seq}",
                "cnpj_orgao": cnpj,
            })
    return achados


def compras_do_orgao(cnpj):
    """Compras do próprio órgão no último ano (pregão eletrônico e dispensa)."""
    fim = datetime.now()
    ini = fim - timedelta(days=364)
    compras = []
    for modalidade in (6, 8):
        pagina = 1
        while pagina <= 6:
            params = {"dataInicial": ini.strftime("%Y%m%d"), "dataFinal": fim.strftime("%Y%m%d"),
                      "codigoModalidadeContratacao": modalidade, "cnpj": cnpj,
                      "pagina": pagina, "tamanhoPagina": 50}
            try:
                d = baixar_json(API_PUBLICACAO + "?" + urllib.parse.urlencode(params), LIM_BUSCA, tentativas=15) or {}
            except RuntimeError:
                break
            for c in d.get("data") or []:
                u = c.get("unidadeOrgao") or {}
                compras.append({"cnpj": cnpj, "ano": c.get("anoCompra"), "seq": c.get("sequencialCompra"),
                                "objeto": c.get("objetoCompra") or "",
                                "info": {"orgao": (c.get("orgaoEntidade") or {}).get("razaoSocial", ""),
                                         "cidade": u.get("municipioNome", ""), "uf": u.get("ufSigla", ""),
                                         "data": (c.get("dataEncerramentoProposta") or "")[:10]}})
            if not d.get("paginasRestantes"):
                break
            pagina += 1
    return compras


def editais_encerrados(busca, uf):
    vistos, pagina = [], 1
    while len(vistos) < MAX_EDITAIS and pagina <= 4:
        params = {"q": busca, "tipos_documento": "edital", "status": "encerradas",
                  "ordenacao": "-data", "pagina": pagina, "tam_pagina": 30}
        if uf:
            params["ufs"] = uf
        try:
            d = baixar_json(API_BUSCA + "?" + urllib.parse.urlencode(params), LIM_BUSCA, tentativas=20) or {}
        except RuntimeError:
            break
        itens = d.get("items") or []
        for ed in itens:
            partes = (ed.get("item_url") or "").strip("/").split("/")
            if len(partes) != 4:
                continue
            _, cnpj, ano, seq = partes
            vistos.append({"cnpj": cnpj, "ano": ano, "seq": seq,
                           "info": {"orgao": ed.get("orgao_nome") or "", "cidade": ed.get("municipio_nome") or "",
                                    "uf": ed.get("uf") or "", "data": (ed.get("data_publicacao_pncp") or "")[:10]}})
        if not itens:
            break
        pagina += 1
    return vistos


def main():
    inicio = time.monotonic()
    hist = json.loads(HIST.read_text(encoding="utf-8"))
    agora = datetime.now().isoformat()
    abertas = sorted(((k, v) for k, v in hist.items() if (v.get("prazo") or "") > agora), key=lambda x: x[1]["prazo"])
    saida = {"gerado_em": agora, "licitacoes": []}
    orgaos_cache = {}
    for chave, lic in abertas:
        cnpj, resto = chave.split("-", 1)
        _, seqano = resto.split("-", 1)
        seq, ano = seqano.split("/")
        seq = str(int(seq))
        log(f"== {lic['orgao']} ({lic['local']}) prazo {lic['prazo_txt']}")
        itens_edital = [i for i in itens_da_compra(cnpj, ano, seq) if isinstance(i, dict)]
        reg = {"chave": chave, "orgao": lic["orgao"], "local": lic["local"], "prazo": lic["prazo_txt"],
               "link": lic["link"], "plataforma": lic.get("plataforma"), "itens": []}
        # itens do edital que o radar marcou como informática
        marcados = [d for d, *_ in lic["itens"]]
        for i in itens_edital:
            desc = (i.get("descricao") or "").strip()
            if not any(parecido(desc[:90], m) > 0.6 or desc[:60] == m[:60] for m in marcados):
                continue
            busca, grupos = regra(desc)
            item = {"numero": i.get("numeroItem"), "descricao": desc[:400], "quantidade": i.get("quantidade"),
                    "unidade": i.get("unidadeMedida"), "maximo": i.get("valorUnitarioEstimado"),
                    "sigiloso": bool(i.get("orcamentoSigiloso")), "beneficio": i.get("tipoBeneficioNome"),
                    "vendas": []}
            reg["itens"].append(item)
            if not busca or time.monotonic() - inicio > TEMPO_MAX:
                continue
            vendas = []
            # 1) o próprio órgão
            if cnpj not in orgaos_cache:
                orgaos_cache[cnpj] = compras_do_orgao(cnpj)
            proprias = orgaos_cache[cnpj]
            if len(proprias) <= 250:
                for c in proprias:
                    if str(c["seq"]) == seq and str(c["ano"]) == str(ano):
                        continue
                    vendas += vendas_na_compra(c["cnpj"], c["ano"], c["seq"], grupos, c["info"])
            # 2) Goiás  3) Brasil
            for uf in ("GO", None):
                if len(vendas) >= MAX_REFS:
                    break
                for ed in editais_encerrados(busca, uf):
                    if ed["cnpj"] == cnpj and str(ed["seq"]) == seq and str(ed["ano"]) == str(ano):
                        continue
                    vendas += vendas_na_compra(ed["cnpj"], ed["ano"], ed["seq"], grupos, ed["info"])
                    if len(vendas) >= MAX_REFS * 2:
                        break
            unicos = {}
            for v in vendas:
                unicos[(v["link"], v["descricao"][:60], v["valor"])] = v
            vendas = list(unicos.values())
            for v in vendas:
                v["mesmo_orgao"] = v["cnpj_orgao"] == cnpj
                v["parecido"] = round(parecido(desc, v["descricao"]), 2)
            # próprio órgão primeiro, depois os mais recentes
            vendas.sort(key=lambda v: (v["mesmo_orgao"], v["data"]), reverse=True)
            item["vendas"] = vendas[:MAX_REFS]
            log(f"   item {item['numero']}: {desc[:50]} -> {len(vendas)} vendas")
        saida["licitacoes"].append(reg)
        SAIDA.write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")
    log("Pronto.")


if __name__ == "__main__":
    sys.exit(main())
