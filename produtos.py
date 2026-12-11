"""
Categorias de produtos monitorados e seus sinonimos.

Cada categoria tem:
  - "sim": padroes que indicam o produto (expressoes regulares, SEM acento, minusculo)
  - "nao": padroes que, se aparecerem no mesmo item, descartam (ex: monitor cardiaco)

Para adicionar um sinonimo, basta colocar mais um texto na lista "sim".
"""
import hashlib
import json
import re
import unicodedata

CATEGORIAS = {
    "Computador/Desktop": {
        "sim": [r"\bcomputador", r"\bdesktop", r"\bmicrocomputador", r"\bmini ?pc\b", r"\ball[ -]?in[ -]?one\b",
                r"\bworkstation\b", r"\bcpu\b", r"\bthin ?client\b"],
        "nao": [r"de bordo", r"\bcpu (de|para) (ar|veicul)", r"servico", r"manutencao", r"locacao",
                r"\b(para|p/|de uso em) (o )?(micro)?computador", r"\b(para|p/) (cpu|desktop)",
                r"\b(mesa|cadeira|bancada|armario|movel|moveis|capa|lona|carrinho)s? (de|para|p/) (o )?(micro)?computador"],
    },
    "Notebook": {
        "sim": [r"\bnotebook", r"\blaptop", r"\bchromebook", r"\bultrabook", r"\bnetbook"],
        # so descarta ACESSORIO para notebook ("mochila para notebook"); "com suporte a Wi-Fi" continua valendo
        "nao": [r"\b(mochila|bolsa|maleta|case|capa|pelicula|suporte|base|carregador|fonte|bateria|cooler|cadeado|trava|"
                r"teclado|mouse|mesa|carrinho|armario)s?( \w+){0,2} (para|de|p/) (o |os )?notebooks?"],
    },
    "Monitor": {
        "sim": [r"\bmonitor(es)?\b"],
        # "monitor com suporte ajustavel" e "monitor para CFTV/monitoramento" continuam valendo
        "nao": [r"multiparam", r"cardi", r"fetal", r"sinais vitais", r"glic", r"pressao", r"oximetr", r"\bbebe",
                r"apneia", r"\becg\b", r"desfibril", r"hospitalar", r"paciente",
                r"monitor(a|es)? (de|para) (alunos|creche|transporte|onibus|escolar)",
                r"temperatura", r"umidade", r"\bgas(es)?\b", r"radiac", r"\bholter", r"\bmapa\b",
                r"\b(suporte|braco|base|pedestal)s?( \w+){0,2} (para|de|p/) (\d+ )?monitor"],
    },
    "Teclado": {
        "sim": [r"\bteclado"],
        "nao": [r"musical", r"arranjador", r"sintetizador", r"instrumento", r"\bteclas? (de|para) piano"],
    },
    "Mouse": {
        "sim": [r"\bmouses?\b(?![ -]?pads?)"],
        "nao": [],
    },
    "Mousepad": {
        "sim": [r"\bmouse[ -]?pads?\b", r"\bmousepads?\b", r"tapete (de|para) mouse", r"apoio (de|para) mouse",
                r"\bbase (de|para) mouse"],
        "nao": [],
    },
    "Caixa de som": {
        "sim": [r"\bcaixas? de som\b", r"\bcaixas? acustica", r"\bcaixas? (de som )?(para|p/) (computador|pc|notebook)",
                r"\bsoundbar", r"\bcaixas? amplificada", r"\bcaixas? de som portat",
                r"\balto[ -]?falantes? (para|de|p/) (computador|pc|notebook)"],
        "nao": [r"servico", r"locacao"],
    },
    "SSD/HD/Armazenamento": {
        # "HD" sozinho so conta se tiver cara de disco (capacidade, SATA, externo...): webcam/monitor "HD" nao
        "sim": [r"\bssd\b", r"\bhdd\b", r"disco rigido", r"hard ?disk", r"\bnvme\b", r"\bm\.2\b",
                r"\bpen ?drive", r"\bhd (externo|interno|sata|portatil|de \d)", r"disco (solido|externo)",
                r"\bhd\b.{0,25}\b\d+ ?(gb|tb)\b", r"\b\d+ ?(gb|tb)\b.{0,25}\bhd\b",
                r"\bcartao de memoria", r"\bmicro ?sd\b"],
        "nao": [r"\bhdmi"],
    },
    "Memoria RAM": {
        "sim": [r"memoria ram", r"\bddr ?[2345]\b", r"\bso-?dimm", r"\bdimm\b", r"\bpentes? de memoria",
                r"memoria (para|de|p/) (computador|notebook|desktop|servidor|pc)"],
        "nao": [r"cartao de memoria"],
    },
    "Processador": {
        "sim": [r"\bprocessador(es)? (intel|amd|core|ryzen|xeon|para computador|para desktop|de computador)",
                r"\bintel core i[3579]\b", r"\bryzen [3579]\b"],
        "nao": [r"alimento", r"cozinha", r"industrial", r"liquidificador", r"carne", r"legume"],
    },
    "Placa-mae": {
        "sim": [r"placa[ -]?mae", r"\bmotherboard"],
        "nao": [],
    },
    "Placa de video": {
        "sim": [r"placa de video", r"placa grafica", r"\bgpu\b", r"\bgeforce", r"\bradeon"],
        "nao": [],
    },
    "Fonte/Gabinete": {
        "sim": [r"fonte (de alimentacao )?(atx|para computador|para pc|para desktop|de computador|real)",
                r"\bfonte\b.{0,40}\b(atx|80 ?plus|pfc ativo|\d{3,4} ?w(atts)? reais?)\b",
                r"\bfonte (de alimentacao )?(para|p/) (computador|pc|desktop|cpu|gabinete)",
                r"fonte atx", r"gabinete (atx|para computador|para pc|para cpu|de computador|micro|gamer|mid ?tower|torre)",
                r"\b(fonte|carregador)( universal)? (para|de|p/) notebooks?"],
        "nao": [r"fonte de agua", r"bebedouro"],
    },
    "Cabos e adaptadores": {
        "sim": [r"\bcabos? (hdmi|vga|dvi|usb|displayport|display port|tipo ?c|type ?c|p2|de forca (para|de) (computador|pc|monitor))",
                r"\badaptador (hdmi|vga|dvi|usb|displayport|tipo ?c|type ?c|bluetooth|wireless|wi-?fi|de rede|de video)",
                r"\bconversor (hdmi|vga|usb|dvi|displayport)", r"\bhub usb", r"\bextensor usb",
                r"\bcabo extensor usb", r"\bdocking", r"\bswitch (hdmi|kvm)"],
        "nao": [],
    },
    "Rede (switch, roteador, cabo)": {
        # So o simples de comprar: switch, roteador e cabo de rede (inclui patch cord, que e cabo pronto)
        "sim": [r"\bswitch(es)?\b", r"\broteador(es)?\b", r"\brouter\b",
                r"\bcabos? (de rede|utp|ftp|lan|par trancado)", r"\bcabos?\b.{0,30}\bcat ?\.? ?[56]a?e?\b",
                r"\bpatch ?cords?\b"],
        "nao": [r"servico", r"mao de obra", r"instalacao (de|do|da)", r"nintendo", r"madeira", r"tupia",
                r"marcenaria", r"\bswitch (hdmi|kvm)"],
    },
    "Perifericos": {
        "sim": [r"\bwebcam", r"\bweb cam", r"\bcamera web\b", r"\bcamera (para|de) (videoconferencia|computador|pc|notebook)",
                r"\bheadset", r"\bheadphones?", r"\bfone(s)? de ouvido",
                r"\bmicrofones? (usb|de mesa|condensador|para (computador|pc|notebook|videoconferencia))", r"\bnobreak",
                r"\bno-break", r"\bestabilizador", r"\bmesa digitalizadora", r"\bleitor de (codigo de barras|cartao)",
                r"\bscanner", r"\bcaneta (laser|apresentadora)", r"\bapresentador (de slides|multimidia|laser)"],
        "nao": [r"ressonancia", r"tomograf", r"scanner (corporal|veicular|intraoral|3d odonto)", r"\bdental", r"\bodonto"],
    },
    "Acessorios de informatica": {
        "sim": [r"\b(suporte|braco|base|pedestal)s?( \w+){0,2} (para|de|p/) (\d+ )?(monitor|notebook|cpu)",
                r"\bmochila (para|de) notebook", r"\bfiltro de linha",
                r"\bregua (de energia|de tomadas)", r"\blimpa ?telas?", r"\bteclado numerico", r"\bcooler (para|de) (processador|notebook|pc)",
                r"\bpasta termica", r"\bapoio de punho", r"\bkit (teclado|mouse)", r"\bbase (refrigerada|para notebook)",
                r"\bcapa (para|de) notebook", r"\bbateria (para|de) notebook"],
        "nao": [],
    },
    "Lampada": {
        "sim": [r"\blampadas?\b"],
        "nao": [r"farol", r"\bh ?(1|3|4|7|11|27)\b", r"automotiv", r"veicul", r"\bmoto(cicleta)?s?\b", r"pisca",
                r"lanterna", r"fotopolimeriz", r"cirurg", r"odonto", r"microscop", r"oftalm", r"laringoscop",
                r"otoscop", r"\bfenda\b", r"germicida", r"ultravioleta", r"\buv\b", r"aquario", r"chocadeira"],
    },
    "Impressora": {
        "sim": [r"\bimpressoras?\b", r"\bmultifuncion(al|ais)\b.{0,40}\b(laser|jato de tinta|tanque de tinta|monocromatic|colorid|copiadora)",
                r"\bplotters?\b", r"\bcopiadoras?\b"],
        # suprimento e acessorio (toner, cartucho, papel, cabo...) e servico (locacao, outsourcing) nao entram
        "nao": [r"^\s*(toner|cartucho|refil|tinta|garrafa|cilindro|fusor|tambor|fita|papel|cabeca|kit|rolete|unidade|"
                r"bobina|etiqueta|cabo|suporte|capa|mesa|carrinho|placa|peca|bandeja|chip)", r"servico", r"locacao",
                r"outsourcing", r"manutencao", r"\bimpressao (de|em) "],
    },
    "Tablet": {
        "sim": [r"\btablets?\b", r"\bipad\b"],
        "nao": [r"^\s*(capa|case|pelicula|suporte|carregador|caneta|carrinho|armario|maleta|mochila|cabo|teclado|"
                r"estojo|bolsa|fonte|bateria)", r"servico", r"locacao"],
    },
    "Projetor": {
        "sim": [r"\bprojetor(es)?\b", r"\bdata ?show\b"],
        # "projetor de LED 100W" de iluminacao (holofote) e acessorios nao entram
        "nao": [r"^\s*(lampada|tela|suporte|controle|cabo|capa|bolsa|filtro|maleta|mesa)", r"iluminacao", r"holofote",
                r"refletor", r"\bip ?6[5-8]\b", r"\bprojetor(es)? (de )?led\b.{0,20}\b\d{2,3} ?w\b",
                r"projetor de perfil", r"servico", r"locacao"],
    },
}

_COMPILADO = {
    nome: ([re.compile(p) for p in c["sim"]], [re.compile(p) for p in c["nao"]])
    for nome, c in CATEGORIAS.items()
}


def normalizar(txt):
    txt = unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", txt.lower())


PECAS = {"Processador", "Memoria RAM", "SSD/HD/Armazenamento", "Placa-mae", "Placa de video", "Fonte/Gabinete"}


def categorias_do_texto(texto):
    """Lista de categorias que o texto menciona (vazia = nao e de interesse)."""
    t = normalizar(texto)
    achou = []
    for nome, (sim, nao) in _COMPILADO.items():
        if any(p.search(t) for p in sim) and not any(p.search(t) for p in nao):
            achou.append(nome)
    # "Notebook processador Intel Core, SSD 256GB": as pecas sao so a configuracao do equipamento
    if "Computador/Desktop" in achou or "Notebook" in achou:
        achou = [c for c in achou if c not in PECAS]
    return achou


_ROTULOS = re.compile(r"^\s*(c[oó]digo[^:\n]*:\s*\S+\s*)?(especifica[cç][aã]o\s*:\s*)?", re.I)


def categorias_do_item(texto, ate=40):
    """Para um ITEM de edital: so vale a categoria que aparece logo no comeco da descricao
    (o produto em si). Evita "mesa ... sem porta-teclado" ou "sanduicheira ... lampada piloto"."""
    texto = (texto or "").strip()
    inteiro = categorias_do_texto(texto)
    if not inteiro:
        return []
    t = normalizar(_ROTULOS.sub("", texto))
    cedo = []
    for nome in inteiro:
        posicoes = [m.start() for p in _COMPILADO[nome][0] for m in [p.search(t)] if m]
        if posicoes and min(posicoes) <= ate:
            cedo.append(nome)
    return cedo


# Muda sozinha quando a lista acima muda: o robo entao reconfere os editais ja vistos.
REVISAO_LOGICA = 2
VERSAO_REGRAS = hashlib.md5(
    json.dumps([REVISAO_LOGICA, CATEGORIAS, sorted(PECAS)], sort_keys=True).encode()).hexdigest()[:10]


if __name__ == "__main__":
    # Teste das regras: rode "python3 produtos.py" depois de mudar a lista. Tudo tem que dar OK.
    for d, esperado in [("Mesa de escritorio com gaveteiro, sem porta teclado, chapa MDP", []),
                        ("Sanduicheira 800W antiaderente, lampada piloto, guarda fio", []),
                        ("Autoclave horizontal digital, painel digital em teclado de membrana", []),
                        ("Codigo GHC: 27019\nEspecificacao: CAIXA DE SOM P/COMPUTADOR 3W RMS USB", ["Caixa de som"]),
                        ("Teclado USB ABNT2 preto", ["Teclado"])]:
        obtido = categorias_do_item(d)
        print(("OK  " if set(obtido) >= set(esperado) and (esperado or not obtido) else "FALHOU ") + d[:50], obtido)
    CASOS = [  # (descricao do item, categorias esperadas)
        ("Notebook 15,6 Intel Core i5, 8GB, SSD 256GB, com suporte a Wi-Fi 6", ["Notebook"]),
        ("Monitor LED 24 polegadas com suporte de altura ajustavel", ["Monitor"]),
        ("Monitor LED 21,5 para sistema de monitoramento CFTV", ["Monitor"]),
        ("Suporte articulado para monitor", ["Acessorios de informatica"]),
        ("Suporte para 2 monitores", ["Acessorios de informatica"]),
        ("Mesa para computador em MDF", []), ("Mesa de computador 1,20m", []), ("Estacao de trabalho em L 1,40m", []),
        ("Webcam Full HD 1080p", ["Perifericos"]), ("Monitor LED 19 HD", ["Monitor"]),
        ("HD externo 1TB USB 3.0", ["SSD/HD/Armazenamento"]), ("HD 1TB SATA 7200rpm", ["SSD/HD/Armazenamento"]),
        ("Cartao de memoria micro SD 64GB", ["SSD/HD/Armazenamento"]),
        ("Mouses opticos USB", ["Mouse"]), ("Mouse-pad personalizado com logo", ["Mousepad"]),
        ("Mouse pad com apoio em gel personalizado", ["Mousepad"]),
        ("Fonte de alimentacao 500W reais 80 Plus", ["Fonte/Gabinete"]),
        ("Carregador universal para notebook 90W", ["Fonte/Gabinete"]),
        ("Mochila para notebook 15,6", ["Acessorios de informatica"]),
        ("Base refrigerada para notebook", ["Acessorios de informatica"]),
        ("Pente de memoria 8GB DDR4", ["Memoria RAM"]), ("Camera web 1080p com microfone", ["Perifericos"]),
        ("Headphone com microfone", ["Perifericos"]), ("Microcomputador desktop i5", ["Computador/Desktop"]),
        ("Teclado sem fio USB", ["Teclado"]), ("Mouse sem fio 1600 dpi", ["Mouse"]),
        ("Kit teclado e mouse sem fio", ["Teclado", "Mouse", "Acessorios de informatica"]),
        ("Monitor LED 18,5 polegadas", ["Monitor"]), ("Monitor 50 polegadas", ["Monitor"]),
        ("Monitor multiparametrico de sinais vitais", []), ("Teclado musical arranjador", []),
        ("Processador de alimentos industrial", []), ("Processador Intel Core i5", ["Processador"]),
        ("Caixa de som para computador USB", ["Caixa de som"]), ("Servico de manutencao de computadores", []),
        ("Gabinete odontologico", []), ("Switch 24 portas gigabit", ["Rede (switch, roteador, cabo)"]),
        ("Kit 5 cabos de rede crimpados", ["Rede (switch, roteador, cabo)"]),
        ("Roteador wireless dual band", ["Rede (switch, roteador, cabo)"]),
        ("Cabo UTP cat6 caixa 305m", ["Rede (switch, roteador, cabo)"]),
        ("Patch cord cat6 1,5m", ["Rede (switch, roteador, cabo)"]),
        ("Access point Unifi", []), ("Patch panel 24 portas cat6", []), ("Conector RJ45 cat5e", []),
        ("Modem 4G", []), ("Rack de parede 12U", []), ("Switch HDMI 4 portas", ["Cabos e adaptadores"]), ("Lampada LED bulbo 9W", ["Lampada"]),
        ("Lampada automotiva H4 farol", []), ("Papel A4", []),
        ("Computador desktop i5 SSD 256GB 8GB DDR4", ["Computador/Desktop"]),
        ("Impressora multifuncional laser monocromatica", ["Impressora"]),
        ("Impressora jato de tinta colorida", ["Impressora"]), ("Impressora tanque de tinta", ["Impressora"]),
        ("Impressora termica para papel 80mm", ["Impressora"]), ("Multifuncional laser colorida", ["Impressora"]),
        ("Toner para impressora HP M404", []), ("Cartucho de tinta preto para impressora", []),
        ("Papel A4 para impressora", []), ("Servico de outsourcing de impressao", []), ("Locacao de impressoras", []),
        ("Cabo USB para impressora", ["Cabos e adaptadores"]),
        ("Tablet 10 polegadas 64GB", ["Tablet"]), ("Capa para tablet", []), ("Carrinho de recarga para tablets", []),
        ("Projetor multimidia 3500 lumens HDMI", ["Projetor"]), ("Datashow 3000 lumens", ["Projetor"]),
        ("Projetor de LED 100W para iluminacao externa", []), ("Lampada para projetor Epson", ["Lampada"]),
        ("Tela de projecao retratil", []), ("Suporte de teto para projetor", []),
    ]
    erros = 0
    for texto, esperado in CASOS:
        obtido = categorias_do_texto(texto)
        if sorted(obtido) != sorted(esperado):
            erros += 1
            print(f"ERRO  {texto} -> {obtido} (esperado {esperado})")
    print(f"{len(CASOS) - erros}/{len(CASOS)} casos OK" + ("" if erros else " - regras funcionando"))
