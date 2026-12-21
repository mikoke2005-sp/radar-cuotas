#!/usr/bin/env python3
"""Aplica los ajustes de búsqueda enviados desde la app (como issue de GitHub)."""
import json
import os
import re
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F_CONFIG = os.path.join(RAIZ, "docs", "config.json")


def main():
    cuerpo = os.environ.get("ISSUE_BODY", "")
    m = re.search(r"\{.*\}", cuerpo, re.S)
    if not m:
        sys.exit("No encuentro los ajustes en el mensaje.")
    d = json.loads(m.group(0))
    deportes = [x for x in d.get("deportes", []) if isinstance(x, str) and re.fullmatch(r"[a-z0-9_]{3,60}\*?", x)][:40]
    if not deportes:
        sys.exit("Hace falta al menos un deporte.")
    veces = int(d.get("veces_dia", 3))
    ini, fin = int(d.get("hora_inicio", 9)), int(d.get("hora_fin", 21))
    if not (0 <= veces <= 8 and 0 <= ini <= 23 and 0 <= fin <= 23 and ini <= fin):
        sys.exit("Frecuencia u horario no válidos.")
    mercados = [x for x in d.get("mercados", ["h2h"]) if x in ("h2h", "totals")] or ["h2h"]
    c = {"deportes": deportes, "veces_dia": veces, "hora_inicio": ini, "hora_fin": fin, "mercados": mercados}
    with open(F_CONFIG, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
    print(f"Ajustes guardados: {len(deportes)} deportes, " + ("búsqueda automática apagada" if veces == 0 else f"{veces} búsquedas al día entre las {ini}h y las {fin}h") + f", mercados {', '.join(mercados)}.")


if __name__ == "__main__":
    main()
