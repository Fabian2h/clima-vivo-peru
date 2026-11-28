"""Clima Vivo Perú — descarga diaria de NOAA OISST v2.1 desde el archivo oficial de NOAA NCEI.

Lo ejecuta GitHub Actions cada mañana. Descarga los archivos diarios (NetCDF, ~1,6 MB c/u)
de https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr/
y genera data/oisst.json con:
  - el mapa de anomalía del Pacífico tropical (25°N–25°S, 150°E–75°W) del último día disponible;
  - la serie diaria (hasta 90 días) de anomalía promedio en Niño 1+2 y Niño 3.4.
Requiere: numpy, netCDF4 (los instala el flujo de GitHub Actions).
"""
import json, os, sys, tempfile, time, urllib.request, urllib.error
from datetime import date, datetime, timedelta, timezone

import numpy as np
from netCDF4 import Dataset

BASE = os.environ.get("NCEI_BASE", "https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "oisst.json")
UA = {"User-Agent": "ClimaVivoPeru/1.0 (aplicativo academico UNALM; github.com/Fabian2h/clima-vivo-peru)"}
NDAYS, LOOKBACK = 90, 125
REGIONS = {"n12": ("Niño 1+2", (-10, 0), (270, 280)),   # longitudes 0–360
           "n34": ("Niño 3.4", (-5, 5), (190, 240))}
MAP = dict(lat=(-25, 25), lon=(150, 285), step=2)        # cada 2 puntos = 0,5°


def download(day, tmpdir):
    """Devuelve la ruta del archivo del día (preliminar o final) o None si aún no existe."""
    ym, ymd = day.strftime("%Y%m"), day.strftime("%Y%m%d")
    recent = (date.today() - day).days <= 16
    names = [f"oisst-avhrr-v02r01.{ymd}_preliminary.nc", f"oisst-avhrr-v02r01.{ymd}.nc"]
    if not recent:
        names.reverse()
    for name in names:
        url = f"{BASE}/{ym}/{name}"
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=120) as r:
                    path = os.path.join(tmpdir, name)
                    with open(path, "wb") as f:
                        f.write(r.read())
                return path
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break                      # ese nombre no existe; prueba el otro
                print(f"  {name}: HTTP {e.code} (intento {attempt+1})", file=sys.stderr)
            except Exception as e:
                print(f"  {name}: {e} (intento {attempt+1})", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    return None


def box_mean(anom, lat, lon, la, lo):
    i = (lat >= la[0]) & (lat <= la[1]); j = (lon >= lo[0]) & (lon <= lo[1])
    sub = anom[np.ix_(i, j)]
    w = np.cos(np.radians(lat[i]))[:, None] * np.ones((1, j.sum()))
    m = ~np.ma.getmaskarray(sub)
    return float((np.ma.filled(sub, 0) * w * m).sum() / (w * m).sum()) if m.any() else None


def main():
    series = {k: [] for k in REGIONS}
    out_map = None
    got = 0
    with tempfile.TemporaryDirectory() as tmp:
        day = date.today()
        for _ in range(LOOKBACK):
            if got >= NDAYS:
                break
            path = download(day, tmp)
            if path:
                with Dataset(path) as ds:
                    lat = ds["lat"][:].astype(float); lon = ds["lon"][:].astype(float)
                    anom = ds["anom"][0, 0, :, :]           # °C, enmascarado en tierra/hielo
                    for k, (_, la, lo) in REGIONS.items():
                        v = box_mean(anom, lat, lon, la, lo)
                        if v is not None:
                            series[k].append([day.isoformat(), round(v, 3)])
                    if out_map is None:                     # el día más reciente → mapa
                        s = MAP["step"]
                        i = np.where((lat >= MAP["lat"][0]) & (lat <= MAP["lat"][1]))[0][::s]
                        j = np.where((lon >= MAP["lon"][0]) & (lon <= MAP["lon"][1]))[0][::s]
                        sub = anom[np.ix_(i, j)]
                        out_map = {"date": day.isoformat(),
                                   "lats": [round(float(x), 3) for x in lat[i]],
                                   "lons": [round(float(x), 3) for x in lon[j]],
                                   "v": [[None if np.ma.is_masked(x) else round(float(x), 2) for x in row] for row in sub]}
                os.remove(path)
                got += 1
                print(f"{day}: OK ({got}/{NDAYS})")
            day -= timedelta(days=1)

    if out_map is None or got < 10:
        raise SystemExit(f"Solo se obtuvieron {got} días desde NCEI; no se actualiza el archivo.")
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "source": "NOAA NCEI OISST v2.1 (archivos diarios preliminares/finales)",
           "baseline": "1971-2000", "map": out_map}
    for k, (name, la, lo) in REGIONS.items():
        out[k] = {"name": name, "lat": list(la), "lon": list(lo), "series": sorted(series[k])}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Listo: mapa del {out_map['date']}; Niño 1+2 = {out['n12']['series'][-1]}; Niño 3.4 = {out['n34']['series'][-1]}")


if __name__ == "__main__":
    main()
