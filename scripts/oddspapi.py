"""
Segunda fuente de cuotas: OddsPapi (https://oddspapi.io), plan gratuito.

- Solo lectura. Usa la clave del secreto ODDSPAPI_KEY.
- El plan gratuito da 250 consultas al mes y cada consulta trae UNA casa
  para hasta 5 competiciones. Este módulo reparte esas consultas por sí solo
  para no pasarse: calcula cuántas búsquedas caben al día con lo que queda.
- Guarda en cache/oddspapi.json lo que casi no cambia (competiciones,
  equipos, mercados) para no gastar consultas en eso.
"""

import calendar
import json
import math
import os
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

API = "https://api.oddspapi.io/v4"
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F_CACHE = os.path.join(RAIZ, "cache", "oddspapi.json")

# Casas españolas preferidas (en este orden). Se usan solo las que permita el plan.
CASAS_PREFERIDAS = ["bet365.es", "bwin.es", "codere.es", "sportium.es", "pokerstars.es",
                    "betway.es", "paf.es", "winamax.es", "888sport.es", "leovegas.es"]
MAX_CASAS = 3              # casas de OddsPapi por búsqueda (cada una es una consulta por grupo de 5 ligas)
RESERVA = 10               # consultas que nunca se gastan

# Clave de The Odds API -> (sportId de OddsPapi, palabras del nombre, país/categoría)
MAPA = {
    "soccer_spain_la_liga": (10, "laliga", "spain"),
    "soccer_spain_segunda_division": (10, "laliga 2|segunda|hypermotion", "spain"),
    "soccer_epl": (10, "premier league", "england"),
    "soccer_efl_champ": (10, "championship", "england"),
    "soccer_italy_serie_a": (10, "serie a", "italy"),
    "soccer_germany_bundesliga": (10, "bundesliga", "germany"),
    "soccer_france_ligue_one": (10, "ligue 1", "france"),
    "soccer_netherlands_eredivisie": (10, "eredivisie", "netherlands"),
    "soccer_portugal_primeira_liga": (10, "liga portugal|primeira", "portugal"),
    "soccer_uefa_champs_league": (10, "uefa champions league", "international clubs"),
    "soccer_uefa_europa_league": (10, "uefa europa league", "international clubs"),
    "soccer_uefa_europa_conference_league": (10, "conference league", "international clubs"),
    "basketball_nba": (11, "nba", "usa"),
    "basketball_euroleague": (11, "euroleague", "international"),
    "icehockey_nhl": (15, "nhl", "usa"),
    "americanfootball_nfl": (14, "nfl", "usa"),
}


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    for w in (" fc", "fc ", " cf", "cf ", " sc", "ac ", " ud", "ud ", "rcd ", "ca ", "real ", "club ", "sporting "):
        s = s.replace(w, " ")
    return " ".join("".join(ch if ch.isalnum() else " " for ch in s).split())


def parecido(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b or a in b or b in a:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


class Cliente:
    def __init__(self, clave):
        self.clave = clave
        self.usadas = 0
        self._ultima = 0.0

    def get(self, ruta, **params):
        params["apiKey"] = self.clave
        url = f"{API}{ruta}?{urllib.parse.urlencode(params)}"
        for intento in range(3):
            espera = 0.6 - (time.time() - self._ultima)
            if espera > 0:
                time.sleep(espera)
            self._ultima = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": "radar-cuotas/1.0", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    if ruta != "/account":
                        self.usadas += 1
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                cuerpo = e.read().decode("utf-8", "replace")
                if e.code == 429 and "RATE_LIMITED" in cuerpo and intento < 2:
                    try:
                        time.sleep(min(10, json.loads(cuerpo).get("retryMs", 1000) / 1000 + 0.2))
                    except ValueError:
                        time.sleep(1.5)
                    continue
                raise RuntimeError(f"OddsPapi {ruta}: error {e.code} {cuerpo[:160]}") from None
        raise RuntimeError(f"OddsPapi {ruta}: demasiados reintentos")


def _cargar_cache():
    try:
        with open(F_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _guardar_cache(c):
    os.makedirs(os.path.dirname(F_CACHE), exist_ok=True)
    with open(F_CACHE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, separators=(",", ":"))


def _viejo(iso, dias):
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(iso) > timedelta(days=dias)
    except (TypeError, ValueError):
        return True


def _lista(x):
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in ("data", "items", "results", "tournaments", "markets"):
            if isinstance(x.get(k), list):
                return x[k]
        return list(x.values()) if all(isinstance(v, dict) for v in x.values()) else []
    return []


def _torneos(cli, cache, sport_id):
    """Competiciones de un deporte (se refresca cada 20 días)."""
    k = f"torneos_{sport_id}"
    if k not in cache or _viejo(cache.get(k + "_fecha"), 20):
        cache[k] = [{"id": t.get("tournamentId"), "n": t.get("tournamentName"), "c": t.get("categoryName"),
                     "f": (t.get("upcomingFixtures") or 0) + (t.get("futureFixtures") or 0)}
                    for t in _lista(cli.get("/tournaments", sportId=sport_id))]
        cache[k + "_fecha"] = datetime.now(timezone.utc).isoformat()
    return cache[k]


def _resolver_torneo(cli, cache, clave_odds):
    sport_id, nombres, pais = MAPA[clave_odds]
    mejor = None
    for t in _torneos(cli, cache, sport_id):
        n, c = _norm(t["n"]), _norm(t["c"])
        if any(_norm(x) == n for x in nombres.split("|")) and (not pais or _norm(pais) in c or c in _norm(pais)):
            if not mejor or (t["f"] or 0) > (mejor["f"] or 0):
                mejor = t
    if not mejor:  # segundo intento: el nombre contiene la palabra
        for t in _torneos(cli, cache, sport_id):
            n, c = _norm(t["n"]), _norm(t["c"])
            if any(_norm(x) in n for x in nombres.split("|")) and _norm(pais) in c:
                if not mejor or (t["f"] or 0) > (mejor["f"] or 0):
                    mejor = t
    return mejor


def _mercado_ganador(cli, cache, sport_id):
    """(marketId, [outcomeId local, (empate), visitante]) del mercado ganador de cada deporte."""
    if sport_id == 10:
        return "101", ["101", "102", "103"]
    if "mercados" not in cache or _viejo(cache.get("mercados_fecha"), 30):
        cache["mercados"] = {}
        for m in _lista(cli.get("/markets")):
            if str(m.get("marketType", "")).lower() == "moneyline" and str(m.get("period", "")).lower() in ("result", "fulltime", "ot", "fulltime_ot"):
                sid = str(m.get("sportId"))
                outs = [str(o.get("outcomeId")) for o in m.get("outcomes", []) if o.get("outcomeId") is not None]
                if sid not in cache["mercados"] and len(outs) == 2:
                    cache["mercados"][sid] = [str(m.get("marketId")), outs]
        cache["mercados_fecha"] = datetime.now(timezone.utc).isoformat()
    r = cache["mercados"].get(str(sport_id))
    return (r[0], r[1]) if r else (None, None)


def _equipos(cli, cache, sport_id):
    k = f"equipos_{sport_id}"
    if k not in cache or _viejo(cache.get(k + "_fecha"), 7):
        d = cli.get("/participants", sportId=sport_id)
        cache[k] = {str(a): b for a, b in (d.items() if isinstance(d, dict) else [])}
        cache[k + "_fecha"] = datetime.now(timezone.utc).isoformat()
    return cache[k]


def _numeros(o, ruta=""):
    """Todos los números de la respuesta, con su ruta de claves en minúsculas."""
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _numeros(v, f"{ruta}.{k}".lower())
    elif isinstance(o, list):
        for v in o:
            yield from _numeros(v, ruta)
    elif isinstance(o, (int, float)) and not isinstance(o, bool):
        yield ruta, o


def _restantes(cuenta):
    nums = [(r, v) for r, v in _numeros(cuenta) if "bookmakers" not in r]
    for r, v in nums:
        if "remaining" in r or "left" in r:
            return int(v)
    limite = next((v for r, v in nums if "limit" in r or "quota" in r), None)
    usadas = next((v for r, v in nums if any(x in r for x in ("count", "used", "usage"))), None)
    if limite is not None and usadas is not None:
        return int(limite - usadas)
    return None


def _forma(o, prof=0):
    """Estructura sin valores de texto (para el registro, sin datos sensibles)."""
    if prof > 3:
        return "…"
    if isinstance(o, dict):
        return {k: _forma(v, prof + 1) for k, v in list(o.items())[:15] if k != "bookmakers"}
    if isinstance(o, list):
        return [_forma(o[0], prof + 1)] if o else []
    return o if isinstance(o, (int, float)) else type(o).__name__


def buscar(clave, deportes, forzar=False):
    """Devuelve (eventos, info). Los eventos tienen el mismo formato que los de The Odds API."""
    cli = Cliente(clave)
    cache = _cargar_cache()
    info = {"usadas": 0, "restantes": None, "casas": [], "motivo": ""}
    try:
        cuenta = cli.get("/account")
    except RuntimeError as e:
        info["motivo"] = str(e)
        return [], info
    subs = cuenta.get("subscriptions") or []
    permitidas = set()
    for s in subs if isinstance(subs, list) else [subs]:
        bk = s.get("bookmakers") if isinstance(s, dict) else None
        if isinstance(bk, dict):
            permitidas |= set(bk)
        elif isinstance(bk, list):
            permitidas |= {b if isinstance(b, str) else b.get("slug") for b in bk}
    restantes = _restantes(cuenta)
    if restantes is None:
        print("OddsPapi /account sin contador reconocible:", _forma(cuenta))
    info["restantes"] = restantes
    casas = [c for c in CASAS_PREFERIDAS if not permitidas or c in permitidas][:MAX_CASAS]
    info["casas"] = casas
    if not casas:
        info["motivo"] = "El plan no incluye casas españolas"
        return [], info

    validas = [d for d in deportes if d in MAPA]
    torneos = {}
    try:
        for d in validas:
            t = _resolver_torneo(cli, cache, d)
            if t and t["id"]:
                torneos[str(t["id"])] = (d, MAPA[d][0], t["n"])
    except RuntimeError as e:
        info["motivo"] = str(e)
        _guardar_cache(cache)
        return [], info
    if not torneos:
        info["motivo"] = "Ninguna de tus competiciones está en OddsPapi"
        _guardar_cache(cache)
        return [], info

    ids = list(torneos)
    grupos = [ids[i:i + 5] for i in range(0, len(ids), 5)]
    coste = len(casas) * len(grupos)
    # Reparto del presupuesto: cuántas búsquedas caben al día hasta fin de mes
    hoy = datetime.now(timezone.utc)
    dias = calendar.monthrange(hoy.year, hoy.month)[1] - hoy.day + 1
    disponible = (restantes if restantes is not None else 250) - RESERVA - 5  # 5 para cachés
    por_dia = max(0, disponible // (coste * dias)) if coste else 0
    reg = cache.setdefault("registro", {})
    hechas_hoy = reg.get(hoy.date().isoformat(), 0)
    info["coste"], info["por_dia"] = coste, por_dia
    ultima = reg.get("ultima")
    if ultima and (hoy - datetime.fromisoformat(ultima)).total_seconds() < 15 * 60:
        info["motivo"] = "Ya se consultó hace menos de 15 minutos"
        return [], info
    if disponible < coste or hechas_hoy >= max(1, por_dia) + (2 if forzar else 0):
        info["motivo"] = f"Ahorro de consultas: hoy ya se hicieron {hechas_hoy} (caben {por_dia} al día)"
        _guardar_cache(cache)
        return [], info

    eventos = {}
    try:
        for casa in casas:
            for g in grupos:
                for fx in _lista(cli.get("/odds-by-tournaments", tournamentIds=",".join(g), bookmaker=casa)):
                    _anadir(cli, cache, eventos, fx, casa, torneos)
    except RuntimeError as e:
        info["motivo"] = str(e)
    reg[hoy.date().isoformat()] = hechas_hoy + 1
    reg["ultima"] = hoy.isoformat()
    for k in list(reg):
        if k < (hoy - timedelta(days=40)).date().isoformat():
            del reg[k]
    info["usadas"] = cli.usadas
    if restantes is not None:
        info["restantes"] = restantes - cli.usadas
    _guardar_cache(cache)
    return list(eventos.values()), info


def _anadir(cli, cache, eventos, fx, casa, torneos):
    if fx.get("statusId") not in (0, None):
        return
    t = torneos.get(str(fx.get("tournamentId")))
    if not t:
        return
    clave_odds, sport_id, nombre_torneo = t
    bo = (fx.get("bookmakerOdds") or {}).get(casa)
    if not bo or not bo.get("bookmakerIsActive", True) or bo.get("suspended"):
        return
    mid, outs = _mercado_ganador(cli, cache, sport_id)
    m = (bo.get("markets") or {}).get(mid) if mid else None
    if not m or m.get("marketActive") is False:
        return
    precios, enlaces_o = [], []
    for oid in outs:
        o = (m.get("outcomes") or {}).get(oid) or {}
        p = ((o.get("players") or {}).get("0") or {})
        if not p.get("active", True) or not p.get("price"):
            return
        precios.append(float(p["price"]))
        bs = p.get("betslip") or o.get("betslip")
        enlaces_o.append(bs if isinstance(bs, str) and bs.startswith("https://") else None)
    eq = _equipos(cli, cache, sport_id)
    local = fx.get("participant1Name") or eq.get(str(fx.get("participant1Id")))
    visit = fx.get("participant2Name") or eq.get(str(fx.get("participant2Id")))
    if not local or not visit:
        return
    fid = str(fx.get("fixtureId"))
    ev = eventos.setdefault(fid, {
        "id": "op_" + fid, "sk": clave_odds, "deporte": nombre_torneo, "local": local, "visitante": visit,
        "inicio": fx.get("startTime"), "fuente": "oddspapi",
        "mercados": [{"tipo": "h2h", "linea": None, "cuotas": {}, "act": {}}],
    })
    nombres = [local, "Draw", visit] if len(precios) == 3 else [local, visit]
    ev["mercados"][0]["cuotas"][casa] = dict(zip(nombres, precios))
    ev["mercados"][0]["act"][casa] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    fp = bo.get("fixturePath")
    if isinstance(fp, str) and fp.startswith("https://"):
        lk = {"_": fp}
        lk.update({n: e for n, e in zip(nombres, enlaces_o) if e})
        ev["mercados"][0].setdefault("lnk", {})[casa] = lk


def fusionar(eventos_odds, eventos_op):
    """Mete las cuotas de OddsPapi en el mismo partido de The Odds API (por hora y nombres)."""
    unidos, nuevos = 0, []
    for op in eventos_op:
        t_op = datetime.fromisoformat(str(op["inicio"]).replace("Z", "+00:00"))
        mejor, punt, girado = None, 0.0, False
        for ev in eventos_odds:
            if ev.get("sk") != op["sk"]:
                continue
            try:
                t = datetime.fromisoformat(str(ev["inicio"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            if abs((t - t_op).total_seconds()) > 30 * 60:
                continue
            directo = parecido(ev["local"], op["local"]) + parecido(ev["visitante"], op["visitante"])
            cruzado = parecido(ev["local"], op["visitante"]) + parecido(ev["visitante"], op["local"])
            p, g = (directo, False) if directo >= cruzado else (cruzado, True)
            if p > punt:
                mejor, punt, girado = ev, p, g
        if mejor and punt >= 1.1:
            h2h = next((m for m in mejor["mercados"] if m["tipo"] == "h2h"), None)
            if h2h is None:
                h2h = {"tipo": "h2h", "linea": None, "cuotas": {}, "act": {}}
                mejor["mercados"].append(h2h)
            m_op = op["mercados"][0]
            for casa, cs in m_op["cuotas"].items():
                trad = {op["local"]: mejor["visitante"] if girado else mejor["local"],
                        op["visitante"]: mejor["local"] if girado else mejor["visitante"], "Draw": "Draw"}
                h2h["cuotas"][casa] = {trad[k]: v for k, v in cs.items()}
                h2h["act"][casa] = m_op["act"][casa]
                if casa in m_op.get("lnk", {}):
                    h2h.setdefault("lnk", {})[casa] = {trad.get(k, k): v for k, v in m_op["lnk"][casa].items()}
            unidos += 1
        else:
            nuevos.append(op)
    return unidos, nuevos
