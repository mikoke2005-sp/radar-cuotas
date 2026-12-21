#!/usr/bin/env python3
"""
Busca cuotas en The Odds API y escribe docs/data.json para la app.
Si encuentra surebets nuevas, envía un aviso al móvil con ntfy.

Solo lectura: no apuesta ni se conecta a ninguna casa de apuestas.
Variables de entorno:
  ODDS_API_KEY  (obligatoria) clave de The Odds API
  NTFY_TOPIC    (opcional)    tema de ntfy para los avisos
  APP_URL       (opcional)    dirección de la app, para abrirla desde el aviso
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

DEPORTES = [
    "soccer_spain_la_liga",
    "soccer_epl",
    "soccer_uefa_champs_league",
    "basketball_euroleague",
]
# Casas con web española (máximo 10 para que cuente como una sola región)
CASAS = ["williamhill", "betfair_ex_eu", "sport888", "marathonbet", "betsson",
         "leovegas_se", "winamax_fr", "codere_it"]
COMISIONES = {"betfair_ex_eu": 0.05}
BENEFICIO_MIN_AVISO = 0.5     # % mínimo para enviar aviso al móvil
ANTIGUEDAD_MAX_MIN = 30

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SALIDA = os.path.join(RAIZ, "docs", "data.json")
F_CONFIG = os.path.join(RAIZ, "docs", "config.json")
F_DEPORTES = os.path.join(RAIZ, "docs", "deportes.json")
CONFIG_DEF = {"deportes": DEPORTES, "veces_dia": 3, "hora_inicio": 9, "hora_fin": 21, "mercados": ["h2h"]}


def cargar_config():
    c = dict(CONFIG_DEF)
    try:
        with open(F_CONFIG, encoding="utf-8") as f:
            c.update(json.load(f))
    except (OSError, ValueError):
        pass
    return c


def horas_busqueda(c):
    """Horas (hora de España) en que toca buscar, repartidas entre inicio y fin."""
    v, a, b = int(c["veces_dia"]), int(c["hora_inicio"]), int(c["hora_fin"])
    if v <= 0:
        return []
    if v <= 1 or b <= a:
        return [a]
    return sorted({a + round(i * (b - a) / (v - 1)) for i in range(v)})


def pedir(url):
    req = urllib.request.Request(url, headers={"User-Agent": "surebets-personal/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8")), {k.lower(): v for k, v in r.headers.items()}


def fecha(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def compactar(ev):
    """Deja solo lo que la app necesita."""
    mercados = {}
    for bk in ev.get("bookmakers", []):
        for m in bk.get("markets", []):
            if m.get("key") not in ("h2h", "totals"):
                continue
            for o in m.get("outcomes", []):
                linea = o.get("point") if m["key"] == "totals" else None
                mk = mercados.setdefault((m["key"], linea), {"tipo": m["key"], "linea": linea, "cuotas": {}, "act": {}})
                mk["cuotas"].setdefault(bk["key"], {})[str(o.get("name"))] = o.get("price")
                mk["act"][bk["key"]] = m.get("last_update") or bk.get("last_update")
                enl = o.get("link") or m.get("link") or bk.get("link") or ev.get("link")
                if enl and str(enl).startswith("https://"):
                    lk = mk.setdefault("lnk", {}).setdefault(bk["key"], {})
                    lk["_"] = m.get("link") or bk.get("link") or ev.get("link") or enl
                    if o.get("link"):
                        lk[str(o.get("name"))] = o["link"]
    return {
        "id": ev.get("id"), "sk": ev.get("sport_key"), "deporte": ev.get("sport_title"), "local": ev.get("home_team"),
        "visitante": ev.get("away_team"), "inicio": ev.get("commence_time"),
        "mercados": list(mercados.values()),
    }


def detectar(eventos, ahora):
    res = []
    for ev in eventos:
        ini = fecha(ev["inicio"])
        if ini and ini <= ahora:
            continue
        for m in ev["mercados"]:
            mejores = {}
            for casa, cs in m["cuotas"].items():
                lu = fecha(m["act"].get(casa))
                if lu and (ahora - lu).total_seconds() > ANTIGUEDAD_MAX_MIN * 60:
                    continue
                for nombre, p in cs.items():
                    try:
                        p = float(p)
                    except (TypeError, ValueError):
                        continue
                    efe = 1 + (p - 1) * (1 - COMISIONES.get(casa, 0))
                    if p > 1 and (nombre not in mejores or efe > mejores[nombre][0]):
                        mejores[nombre] = (efe, casa)
            n = len(mejores)
            if (m["tipo"] == "h2h" and n not in (2, 3)) or (m["tipo"] == "totals" and n != 2):
                continue
            if len({c for _, c in mejores.values()}) < 2:
                continue
            suma = sum(1 / e for e, _ in mejores.values())
            if suma < 1:
                res.append({"clave": f"{ev['id']}|{m['tipo']}|{m['linea']}|" + ",".join(sorted(f"{c}{round(e, 3)}" for e, c in mejores.values())),
                            "partido": f"{ev['local']} vs {ev['visitante']}", "beneficio": (1 / suma - 1) * 100})
    return sorted(res, key=lambda r: -r["beneficio"])


def avisar(nuevas, generado=""):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic or not nuevas:
        return
    mejor = nuevas[0]
    cuerpo = "\n".join(f"+{s['beneficio']:.2f}%  {s['partido']}" for s in nuevas[:5])
    req = urllib.request.Request(
        f"https://ntfy.sh/{urllib.parse.quote(topic)}", data=cuerpo.encode("utf-8"), method="POST",
        headers={"Title": f"{len(nuevas)} surebet(s) nueva(s): +{mejor['beneficio']:.1f}%".encode("ascii", "ignore").decode() or "Surebets",
                 "Tags": "moneybag", "Priority": "high",
                 **({"Click": os.environ["APP_URL"] + "?g=" + urllib.parse.quote(generado)} if os.environ.get("APP_URL") else {})})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except urllib.error.URLError as e:
        print("No se pudo enviar el aviso:", e)


def deportes_activos(clave):
    """Lista gratuita de deportes con partidos ahora (no gasta créditos). Se guarda para la app."""
    datos, _ = pedir(f"https://api.the-odds-api.com/v4/sports?{urllib.parse.urlencode({'apiKey': clave})}")
    lista = [{"key": d["key"], "title": d["title"], "group": d.get("group", "")}
             for d in datos if d.get("active") and not d.get("has_outrights")]
    with open(F_DEPORTES, "w", encoding="utf-8") as f:
        json.dump(lista, f, ensure_ascii=False, separators=(",", ":"))
    return [d["key"] for d in lista]


def expandir(pedidos, activos):
    """Convierte 'tennis_*' en todas las competiciones activas de tenis y quita las inactivas."""
    out = []
    for k in pedidos:
        if k.endswith("*"):
            out += [a for a in activos if a.startswith(k[:-1])]
        elif k in activos:
            out.append(k)
    return list(dict.fromkeys(out))


def main():
    clave = os.environ.get("ODDS_API_KEY", "").strip()
    if not clave:
        print("Falta el secreto ODDS_API_KEY: no se busca nada todavía.")
        return
    if "--solo-deportes" in sys.argv:
        print(f"{len(deportes_activos(clave))} competiciones activas guardadas en docs/deportes.json")
        return
    ahora = datetime.now(timezone.utc)
    c = cargar_config()
    forzar = "--forzar" in sys.argv
    hora_es = ahora.astimezone(ZoneInfo("Europe/Madrid")).hour
    if not forzar and hora_es not in horas_busqueda(c):
        print(f"No toca buscar a las {hora_es}h (horas: {horas_busqueda(c)})")
        return
    previo = {}
    try:
        with open(SALIDA, encoding="utf-8") as f:
            previo = json.load(f)
    except (OSError, ValueError):
        pass

    eventos, creditos, errores = [], None, []
    gen_prev = fecha(previo.get("generado"))
    if not forzar and gen_prev and (ahora - gen_prev).total_seconds() < 50 * 60:
        print("Ya se buscó hace menos de una hora")
        return
    try:
        activos = deportes_activos(clave)
    except (urllib.error.URLError, ValueError) as e:
        print("No se pudo leer la lista de deportes:", e)
        activos = [k for k in c["deportes"] if not k.endswith("*")]
    lista = expandir(c["deportes"], activos)
    print(f"Deportes a consultar ({len(lista)}): {lista}")
    params = urllib.parse.urlencode({"apiKey": clave, "markets": ",".join(c["mercados"]), "oddsFormat": "decimal", "includeLinks": "true",
                                     "dateFormat": "iso", "bookmakers": ",".join(CASAS)})
    for dep in lista:
        try:
            datos, cab = pedir(f"https://api.the-odds-api.com/v4/sports/{dep}/odds?{params}")
            eventos += [compactar(e) for e in datos]
            creditos = cab.get("x-requests-remaining", creditos)
        except urllib.error.HTTPError as e:
            errores.append(f"{dep}: error {e.code}")
        except urllib.error.URLError as e:
            errores.append(f"{dep}: {e.reason}")

    info_op = None
    clave_op = os.environ.get("ODDSPAPI_KEY", "").strip()
    if clave_op:
        try:
            import oddspapi
            ev_op, info_op = oddspapi.buscar(clave_op, lista, forzar)
            unidos, nuevos = oddspapi.fusionar(eventos, ev_op)
            eventos += nuevos
            info_op.update(partidos=len(ev_op), unidos=unidos)
            print(f"OddsPapi: {info_op}")
        except Exception as e:  # una caída de OddsPapi no debe parar la búsqueda principal
            errores.append(f"OddsPapi: {e}")
            print("OddsPapi falló:", e)

    sbs = detectar(eventos, ahora)
    avisadas_antes = set(previo.get("avisadas", []))
    nuevas = [s for s in sbs if s["clave"] not in avisadas_antes and s["beneficio"] >= BENEFICIO_MIN_AVISO]
    if not forzar:  # «Buscar ahora»: ya estás mirando la app, no hace falta aviso
        avisar(nuevas, ahora.isoformat().replace("+00:00", "Z"))

    salida = {
        "generado": ahora.isoformat().replace("+00:00", "Z"),
        "creditos": creditos, "errores": errores, "casas": CASAS, "consultados": lista, "oddspapi": info_op,
        "avisadas": [s["clave"] for s in sbs], "eventos": eventos,
    }
    os.makedirs(os.path.dirname(SALIDA), exist_ok=True)
    with open(SALIDA, "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(eventos)} eventos, {len(sbs)} surebets, {len(nuevas)} avisadas, créditos: {creditos}, errores: {errores}")


if __name__ == "__main__":
    main()
