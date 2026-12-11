"""Referência de preço: quanto o governo PAGOU (preço vencedor) em licitações passadas.

Junta, aos poucos, os preços homologados de licitações de informática já encerradas no PNCP
(arquivo dados/precos.json, guardado no cache do GitHub junto com a base).
Para cada item de uma licitação nova, procura itens parecidos já comprados e devolve a
mediana do preço pago."""
import json
import re
import time
import urllib.parse
from datetime import datetime, timedelta
from statistics import median

from produtos import categorias_do_item, normalizar

PALAVRAS_FORA = set("""de da do das dos com sem para por em e ou a o as os no na nos nas um uma tipo minimo maximo
cor preta preto branco branca unidade und un marca modelo referencia similar equivalente especificacao
caracteristicas aproximadamente igual superior ate cada item padrao conforme termo anexo minima""".split())


def palavras(texto):
    return {p for p in re.findall(r"[a-z0-9]+", normalizar(texto or "")) if len(p) > 1 and p not in PALAVRAS_FORA}


def unidade(u):
    return normalizar(u or "")[:2]


class Precos:
    def __init__(self, caminho):
        self.caminho = caminho
        try:
            d = json.loads(caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        self.vistos = d.get("vistos", {})          # licitacao encerrada ja lida -> data
        self.itens = d.get("itens", [])            # [descricao, categorias, unidade, pago, estimado, data, uf]
        self._indice = None

    def gravar(self):
        limite = (datetime.now() - timedelta(days=400)).date().isoformat()
        self.itens = [i for i in self.itens if i[5] >= limite]
        self.vistos = {k: v for k, v in self.vistos.items() if v >= limite}
        tmp = self.caminho.with_suffix(".tmp")
        tmp.write_text(json.dumps({"vistos": self.vistos, "itens": self.itens}, ensure_ascii=False,
                                  separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.caminho)

    # ---------------------------------------------------------- coleta (roda junto com o radar)
    def coletar(self, termos, baixar, lim_busca, lim_itens, api_busca, api_itens, log, minutos=15):
        """Le licitacoes encerradas (mais recentes primeiro) e guarda o preco vencedor dos itens
        de informatica. Para quando o tempo acaba; continua de onde parou na proxima vez."""
        fim, novas, pagina = time.monotonic() + minutos * 60, 0, 1
        while time.monotonic() < fim and pagina <= 20:
            for termo in termos:
                if time.monotonic() > fim:
                    break
                params = {"q": termo, "tipos_documento": "edital", "status": "encerradas",
                          "ordenacao": "-data", "pagina": pagina, "tam_pagina": 30}
                try:
                    dados = baixar(api_busca + "?" + urllib.parse.urlencode(params), lim_busca, tentativas=30) or {}
                except RuntimeError:
                    continue
                for ed in dados.get("items", []):
                    if time.monotonic() > fim:
                        break
                    partes = (ed.get("item_url") or "").strip("/").split("/")
                    if len(partes) != 4 or ed["item_url"] in self.vistos:
                        continue
                    _, cnpj, ano, seq = partes
                    url = api_itens.format(cnpj=cnpj, ano=ano, seq=seq)
                    try:
                        itens = baixar(f"{url}?pagina=1&tamanhoPagina=200", lim_itens) or []
                        achou = False
                        for i in itens:
                            if not i.get("temResultado") or i.get("materialOuServico") == "S":
                                continue
                            cats = categorias_do_item(i.get("descricao"))
                            if not cats:
                                continue
                            res = baixar(f"{url}/{i['numeroItem']}/resultados", lim_itens) or []
                            pagos = [r.get("valorUnitarioHomologado") for r in res if (r.get("valorUnitarioHomologado") or 0) > 0]
                            if pagos:
                                data = (res[0].get("dataResultado") or res[0].get("dataInclusao") or "")[:10] \
                                    or datetime.now().date().isoformat()
                                self.itens.append([(i.get("descricao") or "")[:300], cats, unidade(i.get("unidadeMedida")),
                                                   min(pagos), i.get("valorUnitarioEstimado") or None, data, ed.get("uf")])
                                novas += 1
                                achou = True
                        self.vistos[ed["item_url"]] = datetime.now().date().isoformat()
                        if achou:
                            self._indice = None
                    except RuntimeError:
                        continue
            pagina += 1
        log(f"  Preços: +{novas} itens com preço pago (total {len(self.itens)})")

    # ---------------------------------------------------------- consulta
    def referencia(self, descricao, cats, und):
        """Mediana do preço pago em itens parecidos: (valor, quantos) ou (None, 0)."""
        if self._indice is None:
            self._indice = [(palavras(i[0]), set(i[1]), i[2], i[3]) for i in self.itens]
        alvo, cats, und = palavras(descricao), set(cats or []), unidade(und)
        if not alvo:
            return None, 0
        notas = []
        for pal, c, u, pago in self._indice:
            if not (c & cats) or (und and u and und != u):
                continue
            nota = len(alvo & pal) / len(alvo | pal)
            if nota >= 0.3:
                notas.append((nota, pago))
        if not notas:
            return None, 0
        notas.sort(reverse=True)
        melhores = [p for _, p in notas[:7]]
        return median(melhores), len(melhores)
