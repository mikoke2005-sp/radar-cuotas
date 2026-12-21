# Radar de cuotas

Detector personal de surebets. **Solo lectura**: busca cuotas en [The Odds API](https://the-odds-api.com), detecta surebets y guía paso a paso para apostar a mano en la web de cada casa. No apuesta, no se conecta a ninguna cuenta y no pide contraseñas.

- `scripts/buscar.py`: consulta la API (3 veces al día), escribe `docs/data.json` y avisa por [ntfy](https://ntfy.sh).
- `docs/`: la app web (se instala en el móvil desde el navegador).
- `.github/workflows/buscar.yml`: ejecuta la búsqueda y publica la web en GitHub Pages.

Secretos del repositorio: `ODDS_API_KEY` (obligatorio) y `NTFY_TOPIC` (avisos al móvil).

Solo mayores de 18. Juega con responsabilidad: https://www.jugarbien.es
