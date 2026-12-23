#!/usr/bin/env python3
"""Invia su Telegram i nuovi atti pubblicati sull'albo pretorio dell'ADSU L'Aquila.

Uso:
  python3 bot.py          un solo controllo (per GitHub Actions o cron)
  python3 bot.py --loop   resta acceso e controlla ogni INTERVALLO secondi

Variabili d'ambiente: TELEGRAM_TOKEN e TELEGRAM_CHAT_ID (obbligatorie),
INTERVALLO (facoltativa, predefinita 120). Non servono librerie esterne.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENTE = "80004530665"
ALBO = os.environ.get("ALBO_URL", "https://albo.tinnvision.cloud")
TELEGRAM = os.environ.get("TELEGRAM_URL", "https://api.telegram.org")
STATO = Path(__file__).with_name("visti.json")
CAMPI = ("progressivo", "tipologia", "provenienza", "periodo-pubblicazione",
         "num-reg-gen", "data-reg-gen", "oggetto")


def scarica(url, tentativi=3):
    # Senza "Accept: application/json" l'API di dettaglio risponde 404.
    req = urllib.request.Request(url, headers={
        "Accept": "application/json, text/xml, */*;q=0.1",
        "User-Agent": "Mozilla/5.0 (compatible; albo-adsu-bot)",
    })
    for n in range(tentativi):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except OSError:
            if n == tentativi - 1:
                raise
            time.sleep(3 * (n + 1))


def leggi_albo():
    """Atti attualmente in pubblicazione, dal più vecchio al più recente.

    L'albo non codifica caratteri come "&" negli oggetti, quindi l'XML può non
    essere valido: i campi si estraggono uno a uno invece di usare un parser.
    """
    testo = scarica(f"{ALBO}/export/xml?wich=&ente={ENTE}").decode("utf-8", "replace")
    if "<albo" not in testo or "</albo>" not in testo:
        raise ValueError("risposta inattesa dall'albo")
    atti = []
    for blocco in re.findall(r"<pubblicazione>(.*?)</pubblicazione>", testo, re.S):
        atto = dict.fromkeys(CAMPI, "")
        for campo in CAMPI:
            trovato = re.search(rf"<{campo}>(.*?)</{campo}>", blocco, re.S)
            if trovato:
                atto[campo] = " ".join(html.unescape(trovato[1]).split())
        if re.fullmatch(r"\d+/\d+", atto["progressivo"]):
            atti.append(atto)
        else:
            print(f"Atto senza numero ignorato: {atto}", file=sys.stderr)
    return sorted(atti, key=lambda a: [int(x) for x in a["progressivo"].split("/")])


def leggi_allegati(progressivo):
    """Coppie (nome, link) degli allegati di un atto."""
    dati = json.loads(scarica(
        f"{ALBO}/api/pubblicazioni/{progressivo.replace('/', '-')}?ente={ENTE}"))
    if dati["pubblicazioneAlbo"].get("ANNULLATA") == "S":
        return []
    file = [
        (a["NOMEALLEGATO"],
         f"{ALBO}/allegati/{progressivo.replace('/', '_')}"
         f"_{a['PROGRESSIVO']}_{a['tipoAllegato']}?ente={ENTE}")
        for a in dati["allegati"]["items"]
    ]
    # Tralascia copie firmate .p7m e note di pubblicazione, se c'è altro.
    utili = [f for f in file if not f[0].lower().endswith(".p7m")
             and not f[0].startswith("NotaPubblicazione")]
    return utili or file


def componi(atto):
    e = html.escape
    tipo = atto["tipologia"]
    if atto.get("num-reg-gen"):
        tipo += f" n. {atto['num-reg-gen']}"
        if atto.get("data-reg-gen"):
            tipo += f" del {atto['data-reg-gen']}"
    oggetto = atto["oggetto"]
    if len(oggetto) > 1500:
        oggetto = oggetto[:1500] + "…"
    righe = [
        f"📌 <b>{e(tipo)}</b>", "", e(oggetto), "",
        f"🏛 {e(atto['provenienza'])}",
        f"🗓 In pubblicazione: {e(atto['periodo-pubblicazione'])}", "",
    ]
    try:
        allegati = leggi_allegati(atto["progressivo"])
    except (OSError, ValueError, KeyError) as err:
        print(f"Allegati di {atto['progressivo']} non letti: {err}", file=sys.stderr)
        allegati = []
    for nome, link in allegati[:10]:
        righe.append(f'📎 <a href="{e(link)}">{e(nome[:120])}</a>')
    if len(allegati) > 10:
        righe.append(f"… e altri {len(allegati) - 10} allegati sull'albo")
    righe.append(f'🔗 <a href="{ALBO}/?ente={ENTE}">Albo pretorio</a>, '
                 f"pubblicazione {e(atto['progressivo'])}")
    return "\n".join(righe)


def invia(testo):
    url = f"{TELEGRAM}/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage"
    corpo = urllib.parse.urlencode({
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": testo,
        "parse_mode": "HTML",
        "link_preview_options": '{"is_disabled": true}',
    }).encode()
    for _ in range(5):
        try:
            with urllib.request.urlopen(url, corpo, timeout=30):
                time.sleep(3.1)  # nei gruppi Telegram accetta circa 20 messaggi al minuto
                return
        except urllib.error.HTTPError as err:
            risposta = json.loads(err.read() or b"{}")
            if err.code != 429:
                raise RuntimeError(f"Telegram: {risposta.get('description', err)}") from None
            time.sleep(risposta.get("parameters", {}).get("retry_after", 5) + 1)
    raise RuntimeError("Telegram: troppi messaggi, riprovo al prossimo giro")


def salva(visti):
    temporaneo = STATO.with_suffix(".tmp")
    temporaneo.write_text(json.dumps(visti[-3000:], indent=0))
    temporaneo.replace(STATO)


def controlla():
    atti = leggi_albo()
    if not STATO.exists():
        # Primo avvio: manda solo l'atto più recente, come prova.
        invia(f"✅ Bot attivo. Atti già sull'albo: {len(atti)}. "
              "Da ora ricevi solo quelli nuovi. Ecco l'ultimo pubblicato:")
        if atti:
            invia(componi(atti[-1]))
        salva([a["progressivo"] for a in atti])
        return
    visti = json.loads(STATO.read_text())
    nuovi = [a for a in atti if a["progressivo"] not in set(visti)]
    for atto in nuovi:
        invia(componi(atto))
        visti.append(atto["progressivo"])
        salva(visti)  # dopo ogni invio, così un errore non crea doppioni
    print(f"{len(atti)} atti sull'albo, {len(nuovi)} nuovi")


def main():
    for nome in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"):
        if not os.environ.get(nome):
            sys.exit(f"Manca la variabile {nome}")
    if "--loop" not in sys.argv:
        controlla()
        return
    while True:
        try:
            controlla()
        except Exception as err:
            print(f"Errore, riprovo al prossimo giro: {err}", file=sys.stderr)
        time.sleep(int(os.environ.get("INTERVALLO", "120")))


if __name__ == "__main__":
    main()
