#!/usr/bin/env python3
"""
Assistente para ligar o Radar ao seu Telegram.

Com tela: abre janelinhas e abre sozinho as conversas certas no Telegram do computador.
Sem tela (terminal/SSH): faz as mesmas perguntas no terminal.

Uso:  python3 configurar_telegram.py

O codigo (token) do bot nunca aparece na tela e fica salvo so neste computador,
no arquivo telegram.json (que so o seu usuario consegue ler).
"""
import getpass
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from html import escape
from pathlib import Path

ARQ = Path(__file__).resolve().parent / "telegram.json"
TELEGRAM_APP = Path.home() / "Telegram" / "Telegram"
TITULO = "Radar de Licitações - Telegram"
MSG_TESTE = "✅ Radar de Licitações conectado! Os avisos de licitações de informática vão chegar aqui."


# ------------------------------------------------------------------ Telegram
def chamar(token, metodo, **params):
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    dados = urllib.parse.urlencode(params).encode() if params else None
    try:
        with urllib.request.urlopen(url, dados, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except json.JSONDecodeError:
            return {"ok": False, "error_code": e.code}
    except urllib.error.URLError:
        return {"ok": False, "description": "sem internet"}


def chats_privados(token):
    r = chamar(token, "getUpdates")
    chats = {}
    for m in r.get("result", []):
        chat = (m.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            nome = " ".join(x for x in [chat.get("first_name"), chat.get("last_name")] if x)
            chats[chat["id"]] = f"{nome} (@{chat['username']})" if chat.get("username") else nome
    return r, chats


def salvar_e_testar(token, chat_id):
    r = chamar(token, "sendMessage", chat_id=chat_id, text=MSG_TESTE)
    if not r.get("ok"):
        return False, r.get("description", "erro desconhecido")
    ARQ.write_text(json.dumps({"token": token, "chat_id": chat_id}), encoding="utf-8")
    os.chmod(ARQ, 0o600)
    return True, ""


# ------------------------------------------------------------------ modo janela
def janela(tipo, texto, *extra):
    r = subprocess.run(["zenity", f"--{tipo}", f"--title={TITULO}", "--width=480", f"--text={texto}", *extra],
                       capture_output=True, text=True)
    return r.returncode == 0, r.stdout.strip()


def abrir_no_telegram(link):
    cmd = [str(TELEGRAM_APP), "--", link] if TELEGRAM_APP.exists() else ["xdg-open", link]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def modo_janela():
    abrir_no_telegram("tg://resolve?domain=BotFather")
    while True:
        ok, token = janela(
            "entry",
            "<b>Passo 1 de 2: código do bot</b>\n\n"
            "Abri a conversa com o <b>BotFather</b> no Telegram. Lá:\n"
            "   1. Escreva <b>/mybots</b> e envie\n"
            "   2. Clique no seu bot (@RadarLicitacoesBrasilBot)\n"
            "   3. Clique em <b>API Token</b>\n"
            "   4. Clique em cima do código que aparecer (ele é copiado sozinho)\n\n"
            "Depois cole aqui com <b>Ctrl+V</b> e clique em OK.\n"
            "(O código fica escondido com bolinhas, é normal.)",
            "--hide-text")
        if not ok:
            print("Cancelado pelo usuario (passo 1).")
            return
        token = token.strip()
        r = chamar(token, "getMe")
        if r.get("ok"):
            break
        janela("error", "Esse código não funcionou.\n\nConfira se copiou o código inteiro "
                        "(ele é parecido com 123456789:ABCdef...) e tente de novo.")
    bot = r["result"]["username"]

    gancho = chamar(token, "getWebhookInfo").get("result", {}).get("url")
    if gancho:
        ok, _ = janela("question",
                       f"O bot @{escape(bot)} está ligado a outro sistema (provavelmente o Activepieces).\n\n"
                       "Para o Radar funcionar, preciso desligar essa ligação antiga.\n"
                       "O Activepieces deixa de receber mensagens deste bot.\n\nPosso desligar?")
        if not ok:
            janela("info", "Nada foi alterado. O Radar não foi conectado.")
            print("Usuario nao autorizou desligar o webhook antigo. Nada alterado.")
            return
        chamar(token, "deleteWebhook")
        print("Webhook antigo desligado com autorizacao do usuario.")

    abrir_no_telegram(f"tg://resolve?domain={bot}&start=radar")
    while True:
        ok, _ = janela("info",
                       f"<b>Passo 2 de 2: ativar o bot</b>\n\n"
                       f"Abri a conversa com o <b>@{escape(bot)}</b> no Telegram.\n"
                       "Clique no botão <b>INICIAR</b> lá embaixo\n"
                       "(se não aparecer, escreva /start e envie).\n\n"
                       "Depois clique em OK aqui.")
        if not ok:
            print("Cancelado pelo usuario (passo 2).")
            return
        time.sleep(1)
        _, chats = chats_privados(token)
        if chats:
            chat_id, nome = list(chats.items())[-1]
            ok, _ = janela("question", f"Encontrei a conversa de: <b>{escape(nome)}</b>\n\nÉ você?")
            if ok:
                break
        janela("warning", "Ainda não recebi a sua mensagem no bot.\n\n"
                          "Clique em INICIAR (ou mande /start) na conversa com o bot e tente de novo.")

    ok, erro = salvar_e_testar(token, chat_id)
    if ok:
        janela("info", "<b>Pronto!</b>\n\nO Radar está conectado ao seu Telegram.\n"
                       "Veja se chegou a mensagem de teste no celular.")
        print("CONECTADO: telegram.json salvo e mensagem de teste enviada.")
    else:
        janela("error", f"Não consegui mandar a mensagem de teste:\n{escape(erro)}")
        print(f"FALHOU ao enviar mensagem de teste: {erro}")


# ------------------------------------------------------------------ modo terminal
def perguntar(texto):
    return input(texto + " (s/n): ").strip().lower().startswith("s")


def modo_terminal():
    print("=== Configurar Telegram do Radar de Licitações ===\n")
    token = getpass.getpass("Cole o token do bot (ele NÃO aparece na tela, é normal) e aperte Enter: ").strip()
    r = chamar(token, "getMe")
    if not r.get("ok"):
        print("\n❌ Token inválido (ou sem internet). Confira no @BotFather e rode de novo.")
        return
    bot = r["result"]["username"]
    print(f"✅ Bot encontrado: @{bot}")
    if chamar(token, "getWebhookInfo").get("result", {}).get("url"):
        print("\n⚠️  Este bot está ligado a outro sistema (provavelmente o Activepieces).")
        if not perguntar("   Desligar essa ligação antiga? O Activepieces deixa de receber mensagens deste bot"):
            print("\nNada foi alterado. Saindo.")
            return
        chamar(token, "deleteWebhook")
    while True:
        input(f"\nAbra o @{bot} no Telegram, mande /start e depois aperte Enter aqui...")
        _, chats = chats_privados(token)
        if chats:
            chat_id, nome = list(chats.items())[-1]
            if perguntar(f"\nEncontrei a conversa de: {nome}. É você?"):
                break
            print("Ok. Mande /start de novo a partir da SUA conta e tente outra vez.")
        else:
            print("Ainda não chegou nenhuma mensagem. Mande /start para o bot e tente de novo.")
    ok, erro = salvar_e_testar(token, chat_id)
    print("\n🎉 Pronto! Confira no celular." if ok else f"❌ Não consegui enviar a mensagem de teste: {erro}")


if __name__ == "__main__":
    if os.environ.get("DISPLAY") and shutil.which("zenity"):
        modo_janela()
    else:
        modo_terminal()
