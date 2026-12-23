"""Clima Vivo Perú — procesa los archivos CSV exportados del mapa de estaciones del SENAMHI.

Cómo se usa:
  1. En el mapa de estaciones del SENAMHI (www.senamhi.gob.pe) se abre la estación → «Tabla» → mes →
     «Exportar a CSV». El archivo descargado se llama, por ejemplo, datos-112181-202612.csv.
  2. Ese archivo se sube, sin cambiarle el nombre, a la carpeta data/senamhi_csv/ del repositorio.
  3. GitHub Actions ejecuta este programa, que lee todos los CSV de esa carpeta, resume los datos
     horarios a valores diarios y genera data/senamhi.json para la app.

Los datos del SENAMHI se descargan a mano, como cualquier usuario; este programa no consulta su web.
Solo usa la biblioteca estándar de Python.
"""
import csv, glob, io, json, os, re, unicodedata
from datetime import date, datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
CSV_DIR = os.path.join(ROOT, "data", "senamhi_csv")
CONF = os.path.join(HERE, "senamhi_estaciones.json")
OUT = os.path.join(ROOT, "data", "senamhi.json")


def norm(t):
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def num(s):
    s = (s or "").strip().replace(",", ".")
    if s.upper() in ("T", "TRAZA"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None                                    # «S/D» y vacíos


def parse_date(s):
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})", s or "") or re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})", s or "")
    if not m:
        return None
    a, b, c = m.groups()
    y, mo, d = (c, b, a) if len(c) == 4 else (a, b, c)
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return None


def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass


def column_map(header):
    cols = {}
    for j, h in enumerate(norm(x) for x in header):
        if j == 0:
            continue
        if "precip" in h:
            cols.setdefault("pp", []).append(j)
        elif h.startswith("hora"):
            cols["hora"] = j
        elif "humedad" in h:
            cols["hr"] = j
        elif "viento" in h or "uv" in h:
            continue
        elif "temp" in h and "max" in h:
            cols["tmax"] = j
        elif "temp" in h and "min" in h:
            cols["tmin"] = j
        elif re.search(r"\bmax", h):
            cols.setdefault("tmax", j)
        elif re.search(r"\bmin", h):
            cols.setdefault("tmin", j)
        elif "temp" in h:
            cols["temp"] = j
    return cols


def read_csv(path):
    """Devuelve (info, registros). info = {codigo, nombre, periodo}."""
    text = read_text(path)
    lines = text.splitlines()
    info = {"codigo": None, "nombre": None}
    m = re.search(r"Estaci[oó]n:\s*(.+?)\s*-\s*C[oó]digo:\s*(\w+)", lines[0] if lines else "", re.I)
    if m:
        info["nombre"], info["codigo"] = nice_name(m.group(1)), m.group(2)
    if not info["codigo"]:                              # respaldo: el código está en el nombre del archivo
        # nombres: 112181_202611.csv (nov. 2026) o datos-112181-202612.csv (desde dic. 2026)
        mf = re.match(r"(?:datos-)?(\w+?)[_-](\d{6})", os.path.basename(path))
        if mf:
            info["codigo"] = mf.group(1)
    rows = list(csv.reader(io.StringIO(text)))
    hdr_i = next((i for i, r in enumerate(rows) if r and ("dia" in norm(r[0]) or "fecha" in norm(r[0]))), None)
    if hdr_i is None:
        return info, []
    cols = column_map(rows[hdr_i])
    recs = []
    for r in rows[hdr_i + 1:]:
        if not r or not parse_date(r[0]):
            continue                                   # salta pie de página («Fuente: …», «Leyenda: …»)
        r = r + [""] * 12
        rec = {"fecha": parse_date(r[0])}
        if "hora" in cols: rec["hora"] = r[cols["hora"]].strip()
        for k in ("temp", "tmax", "tmin", "hr"):
            if k in cols: rec[k] = num(r[cols[k]])
        if "pp" in cols:
            v = [num(r[j]) for j in cols["pp"]]
            v = [x for x in v if x is not None]
            rec["pp"] = round(sum(v), 1) if v else None
        recs.append(rec)
    return info, recs


MINUSC = {"de", "del", "la", "las", "los", "el", "y", "en"}


def nice_name(t):
    """«SAN MARTIN DE PORRES» → «San Martin de Porres»."""
    w = t.strip().split()
    return " ".join(x.lower() if i and x.lower() in MINUSC else x.capitalize() for i, x in enumerate(w))


def qc(diario, umbral=8.0):
    """Control de calidad simple: anula Tmáx/Tmín que se apartan más de `umbral` °C de la
    mediana del mes en esa estación, o días con Tmín > Tmáx. Devuelve la lista de días sospechosos."""
    sosp = []
    for k in ("tmax", "tmin"):
        vals = sorted(v[k] for v in diario.values() if v.get(k) is not None)
        if len(vals) < 7:
            continue
        med = vals[len(vals) // 2]
        for d, v in diario.items():
            if v.get(k) is not None and abs(v[k] - med) > umbral:
                sosp.append({"fecha": d, "var": k, "valor": v[k], "mediana": med})
                v[k] = None
    for d, v in diario.items():
        if v.get("tmax") is not None and v.get("tmin") is not None and v["tmin"] > v["tmax"]:
            sosp.append({"fecha": d, "var": "tmin>tmax", "valor": v["tmin"], "mediana": v["tmax"]})
            v["tmax"] = v["tmin"] = None
    return sorted(sosp, key=lambda x: x["fecha"])


def to_daily(recs):
    if not recs:
        return {}
    if "hora" not in recs[0]:                          # estación convencional: ya es diario
        return {r["fecha"]: {k: r.get(k) for k in ("tmax", "tmin", "pp", "hr")} for r in recs}
    days = {}
    for r in recs:
        days.setdefault(r["fecha"], []).append(r)
    out = {}
    for d, rs in sorted(days.items()):
        t = [r["temp"] for r in rs if r.get("temp") is not None]
        p = [r["pp"] for r in rs if r.get("pp") is not None]
        h = [r["hr"] for r in rs if r.get("hr") is not None]
        if len(t) < 18 and len(p) < 18:
            continue                                   # día incompleto (p. ej., el día de la descarga)
        # horas sin temperatura: si faltan 2+ horas en la tarde (10–16 h) la máxima no es confiable;
        # si faltan 2+ horas en la madrugada (0–8 h), la mínima tampoco.
        hrs_ok = {int(r["hora"][:2]) for r in rs if r.get("temp") is not None and r.get("hora", "")[:2].isdigit()}
        miss_tarde = sum(1 for h_ in range(10, 17) if h_ not in hrs_ok)
        miss_madrug = sum(1 for h_ in range(0, 9) if h_ not in hrs_ok)
        out[d] = {"tmax": max(t) if len(t) >= 18 and miss_tarde < 2 else None,
                  "tmin": min(t) if len(t) >= 18 and miss_madrug < 2 else None,
                  "pp": round(sum(p), 1) if len(p) >= 18 else None,
                  "hr": round(sum(h) / len(h)) if h else None,
                  "horas": len(t)}
    return out


def main():
    conf = json.load(open(CONF, encoding="utf-8")).get("estaciones", {})
    # también se aceptan los CSV subidos a la página principal del repositorio
    files = sorted(glob.glob(os.path.join(CSV_DIR, "*.csv")) + glob.glob(os.path.join(ROOT, "datos-*.csv")),
                   key=lambda f: ((re.findall(r"\d{6}(?=\D*$)", os.path.basename(f)) or [""])[-1], f))
    if not files:
        print("No hay archivos en data/senamhi_csv/; nada que procesar.")
        return
    stations = {}
    for f in files:                                    # orden cronológico
        info, recs = read_csv(f)
        daily = to_daily(recs)
        print(f"{os.path.basename(f)}: {info['nombre'] or '?'} ({info['codigo'] or '?'}) → {len(daily)} días completos")
        if not info["codigo"] or not daily:
            continue
        st = stations.setdefault(info["codigo"], {"codigo": info["codigo"], "nombre": info["nombre"], "diario": {}, "archivos": []})
        st["nombre"] = st["nombre"] or info["nombre"]
        st["diario"].update(daily)                     # un archivo más reciente del mismo mes reemplaza al anterior
        st["archivos"].append(os.path.basename(f))
    result = []
    for code, st in stations.items():
        sosp = []
        for mes in sorted({d[:7] for d in st["diario"]}):      # la mediana se calcula mes a mes
            sosp += qc({d: v for d, v in st["diario"].items() if d[:7] == mes})
        if sosp:
            print(f"  QC {st['nombre']}: anulados " + ", ".join(f"{x['fecha']} {x['var']}={x['valor']}" for x in sosp))
        c = conf.get(code) or next((v for v in conf.values() if norm(v.get("nombre")) == norm(st["nombre"])), {})
        result.append({"id": code, "codigo": code, "nombre": c.get("nombre") or st["nombre"],
                       "localidad": c.get("localidad") or st["nombre"],
                       "lat": c.get("lat"), "lon": c.get("lon"), "alt": c.get("alt"),
                       "coord_aprox": c.get("coord_aprox", c == {}),
                       "archivos": st["archivos"], "qc_sospechosos": sosp,
                       "diario": dict(sorted(st["diario"].items()))})
    result.sort(key=lambda s: (s["lat"] is None, -(s["lat"] or 0)))   # de norte a sur
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"generado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "fuente": "SENAMHI / DRD — datos sin control de calidad; su uso es responsabilidad del usuario. "
                         "Exportados manualmente del mapa de estaciones (www.senamhi.gob.pe).",
               "estaciones": result}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Listo: {len(result)} estación(es) en data/senamhi.json")


if __name__ == "__main__":
    main()
