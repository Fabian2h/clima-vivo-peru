"""Clima Vivo Perú — lectura diaria de estaciones del SENAMHI (datos preliminares publicados en su web).

Lo ejecuta GitHub Actions cada día. Para cada estación de scripts/senamhi_estaciones.json con 'url':
  - descarga la tabla del mes actual y del anterior (parámetro CBOFiltro=AAAAMM);
  - reconoce las columnas por su encabezado (fecha, hora, temperatura, máx., mín., precipitación, humedad);
  - si la estación es automática (datos horarios), resume a valores diarios;
  - combina con lo ya guardado y conserva los últimos 120 días en data/senamhi.json.
Solo usa la biblioteca estándar de Python.
"""
import json, os, re, sys, time, unicodedata, urllib.request, urllib.parse
from datetime import date, datetime, timezone
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "senamhi_estaciones.json")
OUT = os.path.join(HERE, "..", "data", "senamhi.json")
UA = {"User-Agent": "ClimaVivoPeru/1.0 (aplicativo academico UNALM; github.com/Fabian2h/clima-vivo-peru)"}
KEEP_DAYS = 120


# ---------- lectura de tablas HTML ----------
class Tables(HTMLParser):
    """Lee todas las tablas; cada celda guarda (texto, colspan, rowspan)."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack = [], []
    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif self._stack and tag == "tr":
            self._stack[-1].append([])
        elif self._stack and tag in ("td", "th"):
            if not self._stack[-1]:
                self._stack[-1].append([])
            a = dict(attrs)
            cs = a.get("colspan") or "1"; rs = a.get("rowspan") or "1"
            self._stack[-1][-1].append(["", int(cs) if cs.isdigit() else 1, int(rs) if rs.isdigit() else 1])
    def handle_endtag(self, tag):
        if tag == "table" and self._stack:
            self.tables.append(self._stack.pop())
    def handle_data(self, data):
        if self._stack and self._stack[-1] and self._stack[-1][-1]:
            self._stack[-1][-1][-1][0] += data


def grid(table):
    """Convierte filas con colspan/rowspan en una cuadrícula rectangular de textos."""
    out, pending = [], {}            # pending[col] = [texto, filas restantes]
    for row in table:
        if not row:
            continue
        line, col, cells = [], 0, list(row)
        while cells or any(c >= col for c in pending):
            if col in pending:
                txt, left = pending[col]
                line.append(txt)
                pending[col][1] -= 1
                if pending[col][1] <= 0:
                    del pending[col]
                col += 1
                continue
            if not cells:
                break
            txt, cs, rs = cells.pop(0)
            txt = txt.strip()
            for k in range(cs):
                line.append(txt)
                if rs > 1:
                    pending[col] = [txt, rs - 1]
                col += 1
        out.append(line)
    return out


def norm(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


DATE_RE = re.compile(r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})|^\s*(\d{1,2})[-/](\d{1,2})[-/](\d{4})")


def parse_date(s):
    m = DATE_RE.match(s or "")
    if not m:
        return None
    y, mo, d = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(6), m.group(5), m.group(4))
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return None


def num(s):
    s = (s or "").strip().replace(",", ".")
    if s.upper() in ("T", "TRAZA"):
        return 0.0                       # traza de lluvia
    try:
        return float(re.findall(r"-?\d+(?:\.\d+)?", s)[0])
    except (IndexError, ValueError):
        return None                      # S/D, vacío, etc.


def read_station_table(html):
    """Devuelve lista de dicts {fecha, hora?, temp?, tmax?, tmin?, pp?, hr?}."""
    p = Tables(); p.feed(html)
    best = None
    for t in p.tables:
        rows = grid(t)
        idx = [i for i, r in enumerate(rows) if r and parse_date(r[0])]
        if len(idx) >= 1 and (best is None or len(idx) > best[2]):
            best = (rows, idx, len(idx))
    if not best:
        return []
    rows, idx, _ = best
    first = idx[0]
    ncol = max(len(r) for r in rows)
    heads = [""] * ncol
    for r in rows[:first]:                                # puede haber 1 o 2 filas de encabezado
        for j, txt in enumerate(r):
            heads[j] = (heads[j] + " " + norm(txt)).strip()
    cols = {}
    for j, h in enumerate(heads):
        if j == 0:
            continue
        if "precip" in h or "lluvia" in h or re.search(r"\bpp\b", h):
            cols.setdefault("pp", []).append(j)          # puede haber 7 h y 19 h
        elif h.startswith("hora") or h == "hh:mm":
            cols.setdefault("hora", j)
        elif "humedad" in h or re.search(r"\bhr\b", h):
            cols.setdefault("hr", j)
        elif "viento" in h:
            continue
        elif "temp" in h and "max" in h:
            cols.setdefault("tmax", j)
        elif "temp" in h and "min" in h:
            cols.setdefault("tmin", j)
        elif re.search(r"\bmax", h):
            cols.setdefault("tmax", j)                    # encabezado partido: «Temperatura» / «Máx»
        elif re.search(r"\bmin", h):
            cols.setdefault("tmin", j)
        elif "temp" in h:
            cols.setdefault("temp", j)
    out = []
    for i in idx:
        r = rows[i] + [""] * (ncol - len(rows[i]))
        rec = {"fecha": parse_date(r[0])}
        if "hora" in cols: rec["hora"] = r[cols["hora"]]
        for k in ("temp", "tmax", "tmin", "hr"):
            if k in cols: rec[k] = num(r[cols[k]])
        if "pp" in cols:
            vals = [num(r[j]) for j in cols["pp"]]
            vals = [v for v in vals if v is not None]
            rec["pp"] = round(sum(vals), 1) if vals else None
        out.append(rec)
    return out


def to_daily(recs):
    """Si hay hora → agrega a diario (máx./mín. de la temperatura horaria, suma de la lluvia)."""
    if not recs or "hora" not in recs[0]:
        return {r["fecha"]: {k: r.get(k) for k in ("tmax", "tmin", "pp", "hr")} for r in recs}
    days = {}
    for r in recs:
        days.setdefault(r["fecha"], []).append(r)
    out = {}
    for d, rs in days.items():
        t = [r["temp"] for r in rs if r.get("temp") is not None]
        p = [r["pp"] for r in rs if r.get("pp") is not None]
        h = [r["hr"] for r in rs if r.get("hr") is not None]
        ok = len(t) >= 18                                 # día casi completo
        out[d] = {"tmax": max(t) if ok else None, "tmin": min(t) if ok else None,
                  "pp": round(sum(p), 1) if len(p) >= 18 else None,
                  "hr": round(sum(h) / len(h)) if h else None, "horas": len(t)}
    return out


def month_url(url, yyyymm):
    u = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
    q["CBOFiltro"] = [yyyymm]
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode({k: v[0] for k, v in q.items()})))


def fetch(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                raw = r.read()
            for enc in ("utf-8", "latin-1"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    pass
        except Exception as e:
            print(f"    intento {attempt+1}: {e}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    return None


def main():
    conf = json.load(open(CONF, encoding="utf-8"))["estaciones"]
    old = {}
    if os.path.exists(OUT):
        try:
            old = {s["id"]: s for s in json.load(open(OUT, encoding="utf-8"))["estaciones"]}
        except Exception:
            old = {}
    today = date.today()
    prev = date(today.year - (today.month == 1), 12 if today.month == 1 else today.month - 1, 1)
    months = [prev.strftime("%Y%m"), today.strftime("%Y%m")]
    result, n_ok = [], 0
    for st in conf:
        if not st.get("url"):
            continue
        print(f"{st['localidad']} — {st['nombre']}")
        data = dict(old.get(st["id"], {}).get("diario", {}))
        got = 0
        for m in months:
            html = fetch(month_url(st["url"], m))
            if not html:
                continue
            daily = to_daily(read_station_table(html))
            print(f"    {m}: {len(daily)} días leídos")
            for d, v in daily.items():
                if any(v.get(k) is not None for k in ("tmax", "tmin", "pp")):
                    data[d] = v; got += 1
            time.sleep(2)                                 # cortesía con el servidor
        cutoff = sorted(data)[-KEEP_DAYS:] if data else []
        data = {d: data[d] for d in cutoff}
        if got: n_ok += 1
        result.append({k: st[k] for k in ("id", "localidad", "nombre", "lat", "lon")} |
                      {"actualizado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if got else old.get(st["id"], {}).get("actualizado"),
                       "diario": data})
    if not result:
        print("No hay estaciones con 'url' en senamhi_estaciones.json; nada que hacer.")
        return
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"generado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "fuente": "SENAMHI — datos preliminares sin validar publicados en www.senamhi.gob.pe",
               "estaciones": result}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Listo: {n_ok} de {len(result)} estaciones con datos nuevos.")
    if n_ok == 0:
        raise SystemExit("Ninguna estación devolvió datos: revisar enlaces o formato de la página del SENAMHI.")


if __name__ == "__main__":
    main()
