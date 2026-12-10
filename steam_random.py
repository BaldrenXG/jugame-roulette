"""Jugame Roulette: elige un juego al azar de tu biblioteca de Steam, Epic, GOG, Microsoft Store y PC Game Pass (instalados o no).

Python hace el trabajo (Steam local + Web API); la interfaz es web/index.html dentro de pywebview.
"""
import base64, binascii, concurrent.futures, datetime, itertools, json, os, re, sqlite3, sys, time, urllib.error, urllib.parse, urllib.request, winreg
from pathlib import Path

import webview

HERE = Path(__file__).parent  # en el .exe es la carpeta temporal donde PyInstaller descomprime web/
# en el .exe los datos van a %APPDATA%: la carpeta temporal se borra y la del .exe puede no tener permisos
DATA = Path(os.environ["APPDATA"]) / "Jugame Roulette" if getattr(sys, "frozen", False) else HERE
if getattr(sys, "frozen", False) and not DATA.exists() and (DATA.parent / "Steam Random").exists():
    (DATA.parent / "Steam Random").rename(DATA)  # mudanza desde el nombre anterior de la app
DATA.mkdir(exist_ok=True)
CONFIG = DATA / "config.json"
STORE_CACHE = DATA / "store_cache.json"
LIBRARY_CACHE = DATA / "library_cache.json"  # última biblioteca armada, para abrir al instante
EXTRA_CACHE = DATA / "extra_cache.json"  # portadas de GOG y catálogo de Game Pass
CACHE_VERSION = 2  # subirlo cuando cambia lo que se guarda por juego, así se vuelve a pedir
# Steam movió las imágenes de juegos nuevos a rutas con hash; la tienda nos da la ruta exacta
ASSETS_CDN = "https://shared.akamai.steamstatic.com/store_item_assets/"


def steam_path():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
        return Path(winreg.QueryValueEx(k, "SteamPath")[0])


def steam_id(steam):
    # shortcut: toma la primera cuenta de loginusers.vdf; si hay varias cuentas, elegir por "MostRecent"
    m = re.search(r'"(7656\d{13})"', (steam / "config/loginusers.vdf").read_text(encoding="utf-8"))
    return m and m.group(1)


def library_paths(vdf_text):
    return [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf_text)]


def installed_ids(steam):
    vdf = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8")
    ids = set()
    for lib in library_paths(vdf):
        ids |= {int(f.stem.split("_")[1]) for f in (lib / "steamapps").glob("appmanifest_*.acf")}
    return ids


def owned_games(key, sid):
    url = ("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
           f"?key={key}&steamid={sid}&include_appinfo=1&include_played_free_games=1")
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)["response"].get("games", [])


def steam_get(path, root="response", **params):
    with urllib.request.urlopen(f"https://api.steampowered.com/{path}?{urllib.parse.urlencode(params)}", timeout=30) as r:
        return json.load(r)[root]


def asset_urls(assets):
    url = lambda k: assets.get(k) and ASSETS_CDN + assets["asset_url_format"].replace("${FILENAME}", assets[k])
    return {"cover": url("library_capsule"), "header": url("header"), "hero": url("library_hero")} \
        if assets.get("asset_url_format") else {}


def store_entry(it):
    rev = (it.get("reviews") or {}).get("summary_filtered") or {}
    return {"tags": [t["tagid"] for t in sorted(it.get("tags", []), key=lambda t: -t["weight"])],  # más votado primero
            "reviews": rev.get("review_score_label"), "positive": rev.get("percent_positive"),
            "released": (it.get("release") or {}).get("steam_release_date"),
            **asset_urls(it.get("assets") or {})}


def store_info(appids):
    """Tags e imágenes de cada juego según la tienda. Solo pide a Steam los que no están en el cache.

    El cache no vence solo; el botón "Actualizar" de la interfaz lo regenera.
    """
    cache = json.loads(STORE_CACHE.read_text(encoding="utf-8")) if STORE_CACHE.exists() else {}
    if cache.get("v") != CACHE_VERSION:
        cache = {"v": CACHE_VERSION, "apps": {}, "tags": {}}
    missing = [a for a in appids if str(a) not in cache["apps"]]
    try:
        for i in range(0, len(missing), 100):  # con más de ~100 la URL queda larga y Steam responde 400
            batch = missing[i:i + 100]
            q = {"ids": [{"appid": a} for a in batch], "context": {"language": "spanish", "country_code": "AR"},
                 "data_request": {"include_assets": True, "include_tag_count": 20,
                                  "include_reviews": True, "include_release": True}}
            items = steam_get("IStoreBrowseService/GetItems/v1/", input_json=json.dumps(q)).get("store_items", [])
            for it in items:
                cache["apps"][str(it["appid"])] = store_entry(it)
            for a in batch:  # los que la tienda no conoce (retirados, etc.) no se vuelven a pedir
                cache["apps"].setdefault(str(a), {})
        if not cache["tags"]:
            cache["tags"] = {str(t["tagid"]): t["name"] for t in
                             steam_get("IStoreService/GetTagList/v1/", language="spanish")["tags"]}
    except (urllib.error.URLError, ValueError, KeyError):
        pass  # sin la tienda se puede girar igual, solo sin tags; se reintenta la próxima vez
    STORE_CACHE.write_text(json.dumps(cache), encoding="utf-8")
    return cache


def collections(steam, sid, app_tags):
    """Colecciones de la biblioteca de Steam: [{"name", "appids"}]."""
    f = steam / f"userdata/{int(sid) - 76561197960265728}/config/cloudstorage/cloud-storage-namespace-1.json"
    if not f.exists():
        return []
    out = []
    for key, v in json.loads(f.read_text(encoding="utf-8")):
        if not key.startswith("user-collections.") or v.get("is_deleted") or not v.get("value"):
            continue
        c = json.loads(v["value"])
        ids = set(c.get("added", []))
        # shortcut: de las colecciones dinámicas solo se evalúa el grupo de tags (índice 4);
        # los demás grupos (funciones, Remote Play, etc.) se ignoran. Agregarlos si alguien los usa.
        groups = (c.get("filterSpec") or {}).get("filterGroups", [])
        if len(groups) > 4 and groups[4]["rgOptions"]:
            need, union = set(groups[4]["rgOptions"]), groups[4].get("bAcceptUnion")
            ids |= {a for a, t in app_tags.items() if (need & t if union else need <= t)}
        ids -= set(c.get("removed", []))
        if ids:
            out.append({"name": c["name"], "appids": sorted(ids)})
    return sorted(out, key=lambda c: c["name"].lower())


def parse_playtime(vdf_text):
    """{appid: (minutos, última vez)} de los bloques con "Playtime" del localconfig.vdf."""
    out = {}
    for appid, body in re.findall(r'"(\d+)"\s*\{([^{}]*)', vdf_text):
        minutes = re.search(r'"Playtime"\s+"(\d+)"', body)
        if minutes:
            last = re.search(r'"LastPlayed"\s+"(\d+)"', body)
            out[int(appid)] = (int(minutes.group(1)), int(last.group(1)) if last else 0)
    return out


def local_playtime(steam, sid):
    """Horas según el Steam de esta PC; a diferencia de la API, incluye los juegos prestados.

    shortcut: localconfig.vdf es de cada PC; lo jugado en otra compu o en la Deck no aparece.
    """
    f = steam / f"userdata/{int(sid) - 76561197960265728}/config/localconfig.vdf"
    return parse_playtime(f.read_text(encoding="utf-8", errors="replace")) if f.exists() else {}


def family_games(key, family_ids, mine):
    """Juegos de los miembros de la familia que no tenés vos, marcados con de quién son.

    shortcut: usa la biblioteca pública de cada uno (GetOwnedGames); no sabe qué juegos excluye
    Steam del préstamo familiar. La lista exacta (IFamilyGroupsService) pide login, no API key.
    """
    family_ids = [f for f in family_ids if re.fullmatch(r"\d{17}", str(f))]
    if not family_ids:
        return []
    names = {p["steamid"]: p["personaname"] for p in
             steam_get("ISteamUser/GetPlayerSummaries/v2/", key=key, steamids=",".join(family_ids))["players"]}
    shared = {}
    for fid in family_ids:
        try:
            their = owned_games(key, fid)
        except urllib.error.URLError:
            continue  # si falla uno, se cargan los demás
        for g in their:
            if g["appid"] not in mine:
                entry = shared.setdefault(g["appid"], {"appid": g["appid"], "name": g["name"], "family": []})
                entry["family"].append(names.get(fid, "tu familia"))
    return list(shared.values())


EPIC_DATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Epic/EpicGamesLauncher/Data"
EPIC_V2 = Path(os.environ.get("LOCALAPPDATA", "")) / "com.epicgames.eglv2"  # launcher nuevo: todo en JSON, con horas
EPIC_ID = re.compile(r"[\w.-]+:[\w.-]+:[\w.-]+")  # namespace:catalogItemId:appName


def epic_from_catalog(items, installed, hours={}, last={}):
    """Juegos base (sin DLC) del catálogo del Epic Launcher, ya con la forma que usa la interfaz."""
    out = []
    for x in items:
        paths = {c.get("path") for c in x.get("categories", [])}
        app = next((r["appId"] for r in x.get("releaseInfo", []) if r.get("appId") and "Windows" in r.get("platform", [])), None)
        if not {"games", "applications"} <= paths or (x.get("mainGameItem") or {}).get("id") or not app:
            continue
        img = {k["type"]: k["url"] for k in x.get("keyImages", [])}
        small = lambda t, w, h: img.get(t) and f"{img[t]}?w={w}&h={h}&resize=1&quality=medium"  # las originales pesan ~1 MB
        epic_id = f'{x["namespace"]}:{x["id"]}:{app}'
        out.append({"appid": "epic:" + x["id"], "name": x["title"].strip(), "hours": hours.get(app, 0), "installed": app in installed,
                    "last_played": last.get(epic_id, 0), "family": [], "tags": [], "store": "epic", "epic": epic_id,
                    "cover": small("DieselGameBoxTall", 600, 800), "header": small("DieselGameBox", 460, 259),
                    "hero": small("DieselGameBox", 1280, 720), "reviews": None, "positive": None, "released": None})
    return out


def epic_v2():
    """Caché del launcher nuevo de Epic (v2, %LOCALAPPDATA%/com.epicgames.eglv2): (items, instalados, horas, último uso)."""
    libs = sorted((EPIC_V2 / "cache/prod/account").glob("*/library-cache.json"), key=lambda p: p.stat().st_mtime)
    if not libs:
        return None
    acc = libs[-1].parent  # si se usaron varias cuentas, la última que abrió el launcher
    read = lambda p: json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    owned = {i["appId"]["itemId"] for i in read(libs[-1]).get("items", []) if i.get("owned", True)}
    items = [v["item"] for k, v in read(EPIC_V2 / "cache/prod/catalog-cache.json").get("items", {}).items() if k in owned]
    inst = EPIC_V2 / "installations.jsonl"  # primera línea: encabezado; después, una instalación por línea
    installed = {json.loads(l).get("artifactId") for l in inst.read_text(encoding="utf-8").splitlines()[1:] if l.strip()} if inst.exists() else set()
    hours = {p["artifactId"]: round(p["totalTime"] / 3600, 1) for p in read(acc / "playtime-cache.json").get("items", [])}
    last = {k: int(datetime.datetime.fromisoformat(v[:19] + "+00:00").timestamp())  # trae nanosegundos: cortamos a segundos
            for k, v in read(EPIC_V2 / "last-played.json").get(acc.name, {}).items()}
    return items, installed, hours, last


def epic_v1():
    """Caché del launcher viejo de Epic (%PROGRAMDATA%): (items, instalados). Sin horas."""
    cat = EPIC_DATA / "Catalog/catcache.bin"
    if not cat.exists():
        return None
    items = json.loads(base64.b64decode(cat.read_bytes()))
    installed = set()
    for m in (EPIC_DATA / "Manifests").glob("*.item"):
        try:
            installed.add(json.loads(m.read_text(encoding="utf-8"))["AppName"])
        except (ValueError, KeyError):
            pass
    return items, installed


def epic_games(skip_names):
    """Biblioteca de Epic leída de la caché del launcher (no hace falta login ni API).

    Primero el launcher nuevo (v2); si no está o está vacío, el viejo.
    shortcut: no hay tags ni reseñas de Epic; para eso hay que loguearse en la API interna de Epic.
    Los juegos que también están en Steam (mismo nombre normalizado) se dejan afuera.
    """
    for source in (epic_v2, epic_v1):
        try:
            data = source()
        except (OSError, ValueError, KeyError, binascii.Error):
            continue  # caché en un formato que no conocemos: probamos la otra o seguimos solo con Steam
        if data and data[0]:
            return [g for g in epic_from_catalog(*data) if norm_name(g["name"]) not in skip_names]
    return []


GOG_DB = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "GOG.com/Galaxy/storage/galaxy-2.0.db"


def reg_subkeys(hive, path):
    """(nombre, clave abierta) de cada subclave; nada si la clave no existe."""
    try:
        root = winreg.OpenKey(hive, path)
    except OSError:
        return
    with root:
        for i in itertools.count():
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                return
            try:
                with winreg.OpenKey(root, name) as k:
                    yield name, k
            except OSError:
                continue


def gog_installed():
    """Juegos de GOG instalados (con o sin Galaxy), según el registro: {id: {name, exe, dir}}. Sin DLCs."""
    out = {}
    for _, k in reg_subkeys(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\GOG.com\Games"):
        v = lambda n: winreg.QueryValueEx(k, n)[0]
        try:
            try:
                if v("dependsOn"):
                    continue  # DLC de otro juego
            except OSError:
                pass
            out[str(v("gameID"))] = {"name": v("gameName"), "exe": v("exe"), "dir": v("workingDir")}
        except OSError:
            continue
    return out


def gog_galaxy():
    """Biblioteca de GOG Galaxy 2.0 (base local, sin login): {id: {name, hours, last}}. Vacío si no está Galaxy.

    shortcut: armado con el esquema conocido de galaxy-2.0.db sin poder probarlo acá; si cambia, quedan solo los instalados.
    """
    if not GOG_DB.exists():
        return {}
    con = sqlite3.connect(GOG_DB.as_uri() + "?mode=ro", uri=True)
    try:
        q = lambda sql: [r for r in con.execute(sql).fetchall() if str(r[0]).startswith("gog_")]
        games = {k[4:]: {"name": None, "hours": 0, "last": 0} for (k,) in q("SELECT releaseKey FROM LibraryReleases")}
        for k, typ, val in q("SELECT p.releaseKey, t.type, p.value FROM GamePieces p JOIN GamePieceTypes t"
                             " ON p.gamePieceTypeId = t.id WHERE t.type IN ('originalTitle', 'title')"):
            if k[4:] in games and (typ == "title" or not games[k[4:]]["name"]):
                games[k[4:]]["name"] = (json.loads(val) or {}).get("title")
        for k, mins in q("SELECT releaseKey, minutesInGame FROM GameTimes"):
            if k[4:] in games:
                games[k[4:]]["hours"] = round((mins or 0) / 60, 1)
        for k, date in q("SELECT gameReleaseKey, lastPlayedDate FROM LastPlayedDates"):
            if k[4:] in games and date:
                games[k[4:]]["last"] = int(datetime.datetime.fromisoformat(date[:19] + "+00:00").timestamp())
    finally:
        con.close()
    return games


def gog_product(gid):
    """Nombre y portadas de un juego de GOG (API pública, sin login)."""
    with urllib.request.urlopen(f"https://api.gog.com/v2/games/{gid}?locale=es-ES", timeout=15) as r:
        d = json.load(r)
    link = lambda k: (d.get("_links", {}).get(k) or {}).get("href")
    return {"name": d.get("_embedded", {}).get("product", {}).get("title"),
            "cover": link("boxArtImage"), "header": link("logo"), "hero": link("galaxyBackgroundImage") or link("backgroundImage")}


def gog_games(skip_names, cache):
    """Juegos de GOG: los de Galaxy (si está) más los instalados. Las portadas se piden una vez y quedan en el cache."""
    installed = gog_installed()
    try:
        galaxy = gog_galaxy()
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        galaxy = {}  # base de Galaxy en un formato que no conocemos: seguimos con los instalados
    ids = set(galaxy) | set(installed)
    info = cache.setdefault("gog", {})
    missing = [i for i in ids if i not in info]

    def fetch(gid):
        try:
            return gid, gog_product(gid)
        except (urllib.error.URLError, ValueError, OSError):
            return gid, None  # se reintenta la próxima vez
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for gid, data in ex.map(fetch, missing):
            if data:
                info[gid] = data
    out = []
    for gid in ids:
        gal, inst, prod = galaxy.get(gid, {}), installed.get(gid, {}), info.get(gid, {})
        name = (gal.get("name") or inst.get("name") or prod.get("name") or "").strip()
        if not name or norm_name(name) in skip_names:
            continue
        out.append({"appid": "gog:" + gid, "name": name, "hours": gal.get("hours", 0), "installed": gid in installed,
                    "last_played": gal.get("last", 0), "family": [], "tags": [], "store": "gog", "gog": gid,
                    "cover": prod.get("cover"), "header": prod.get("header"), "hero": prod.get("hero"),
                    "reviews": None, "positive": None, "released": None})
    return out


GAMEPASS_PC = "fdd9e2a7-0fee-49f6-ad69-4354098401ff"  # lista "Todos los juegos de PC" de PC Game Pass
XBOX_ID = re.compile(r"[A-Z0-9]{12}")


def xbox_product(p):
    """Producto del catálogo de Microsoft → datos que usa la interfaz."""
    loc = p["LocalizedProperties"][0]
    img = {}
    for i in loc.get("Images", []):
        img.setdefault(i["ImagePurpose"], "https:" + i["Uri"])
    size = lambda u, w: u and f"{u}?w={w}"  # las originales son enormes
    date = (p.get("MarketProperties") or [{}])[0].get("OriginalReleaseDate") or ""
    try:
        released = int(datetime.datetime.fromisoformat(date[:19] + "+00:00").timestamp())
    except ValueError:
        released = None
    return {"id": p["ProductId"], "name": loc["ProductTitle"].strip(), "pfn": p.get("Properties", {}).get("PackageFamilyName"),
            "cover": size(img.get("Poster") or img.get("BrandedKeyArt"), 600),
            "header": size(img.get("TitledHeroArt") or img.get("SuperHeroArt"), 460),
            "hero": size(img.get("SuperHeroArt") or img.get("TitledHeroArt"), 1280), "released": released}


def gamepass_catalog(cache, refresh):
    """Catálogo público de PC Game Pass (no dice si estás suscripto: eso lo marca el usuario). Se renueva cada 3 días.

    shortcut: mercado AR fijo, igual que la tienda de Steam; si hay amigos de otros países, leer la región de Windows.
    """
    gp = cache.get("gamepass")
    if gp and not refresh and time.time() - gp["at"] < 3 * 86400:
        return gp["games"]
    try:
        with urllib.request.urlopen(f"https://catalog.gamepass.com/sigls/v2?id={GAMEPASS_PC}&language=es-ar&market=AR", timeout=20) as r:
            ids = [x["id"] for x in json.load(r) if "id" in x]

        def batch(chunk):
            url = f"https://displaycatalog.mp.microsoft.com/v7.0/products?bigIds={','.join(chunk)}&market=AR&languages=es-ar"
            with urllib.request.urlopen(url, timeout=20) as r:
                return [xbox_product(p) for p in json.load(r).get("Products", []) if p.get("LocalizedProperties")]
        with concurrent.futures.ThreadPoolExecutor(8) as ex:
            games = [g for part in ex.map(batch, [ids[i:i + 20] for i in range(0, len(ids), 20)]) for g in part]
    except (urllib.error.URLError, ValueError, KeyError, OSError):
        return gp["games"] if gp else []  # sin conexión: el catálogo guardado, aunque sea viejo
    cache["gamepass"] = {"at": time.time(), "games": games}
    return games


def appx_families():
    """Package family names de las apps instaladas (los juegos de Game Pass para PC se instalan así)."""
    path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    fams = set()
    for full, _ in reg_subkeys(winreg.HKEY_CURRENT_USER, path):
        parts = full.split("_")  # Nombre_Versión_Arquitectura_Recurso_Publisher
        if len(parts) >= 5:
            fams.add(f"{parts[0]}_{parts[-1]}")
    return fams


def msstore_games(skip_names, cache):
    """Juegos instalados desde la Microsoft Store o la app de Xbox (comprados o de Game Pass).

    Sin login no se ven los comprados que no están instalados. Cada app instalada se busca una sola vez en el
    catálogo de Microsoft para saber si es un juego; la respuesta queda en el cache (None = no es un juego).
    """
    known = cache.setdefault("msstore", {})

    def fetch(pfn):
        url = (f"https://displaycatalog.mp.microsoft.com/v7.0/products/lookup?alternateId=PackageFamilyName"
               f"&value={urllib.parse.quote(pfn)}&market=AR&languages=es-ar")
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                found = [p for p in json.load(r).get("Products", []) if p.get("ProductKind") == "Game" and p.get("LocalizedProperties")]
            return pfn, xbox_product(found[0]) if found else None
        except (urllib.error.URLError, ValueError, KeyError, OSError):
            return pfn, False  # se reintenta la próxima vez
    families = appx_families()
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for pfn, prod in ex.map(fetch, [f for f in families if f not in known]):
            if prod is not False:
                known[pfn] = prod
    return [{"appid": "xbox:" + g["id"], "name": g["name"], "hours": 0, "installed": True, "last_played": 0, "family": [],
             "tags": [], "store": "msstore", "xbox": g["id"], **{k: g[k] for k in ("cover", "header", "hero", "released")},
             "reviews": None, "positive": None}
            for pfn, g in known.items() if g and pfn in families and norm_name(g["name"]) not in skip_names]


def gamepass_games(skip_names, cache, refresh):
    """Juegos de PC Game Pass, menos los que ya tenés en otra tienda."""
    installed = appx_families()
    return [{"appid": "xbox:" + g["id"], "name": g["name"], "hours": 0, "installed": g["pfn"] in installed,
             "last_played": 0, "family": [], "tags": [], "store": "gamepass", "xbox": g["id"],
             **{k: g[k] for k in ("cover", "header", "hero", "released")}, "reviews": None, "positive": None}
            for g in gamepass_catalog(cache, refresh) if norm_name(g["name"]) not in skip_names]


def norm_name(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def load_config():
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def to_view(games, installed, store):
    apps, tag_names = store["apps"], store["tags"]
    out = []
    for g in games:
        info = apps.get(str(g["appid"]), {})
        out.append({"appid": g["appid"], "name": g["name"],
                    "hours": round(g.get("playtime_forever", 0) / 60, 1),
                    "installed": g["appid"] in installed,
                    "last_played": g.get("rtime_last_played", 0),
                    "family": g.get("family", []),
                    "tags": [tag_names[str(t)] for t in info.get("tags", []) if str(t) in tag_names],
                    **{k: info.get(k) for k in ("cover", "header", "hero", "reviews", "positive", "released")}})
    return out


class Api:
    """Métodos que la interfaz llama con window.pywebview.api.<metodo>()."""

    def library(self, refresh=False, cached=False):
        """Biblioteca completa. Con cached=True devuelve al instante la última guardada (si hay);
        la interfaz la muestra y después pide la nueva a Steam."""
        cfg = load_config()
        if not cfg.get("api_key"):
            return {"needs_key": True}
        if cached and LIBRARY_CACHE.exists():
            try:  # las prefs siempre frescas: las guardadas en el cache pueden ser viejas
                return {**json.loads(LIBRARY_CACHE.read_text(encoding="utf-8")), "prefs": cfg.get("prefs", {}), "cached": True}
            except ValueError:
                pass  # cache roto: se arma de cero
        steam = steam_path()
        sid = cfg.get("steam_id") or steam_id(steam)
        try:
            games = owned_games(cfg["api_key"], sid)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {"needs_key": True, "error": "Steam rechazó la API key. Revisala."}
            raise
        if not games:
            return {"error": "Steam no devolvió juegos. ¿Los detalles de juego de tu perfil son privados?"}
        shared = family_games(cfg["api_key"], cfg.get("prefs", {}).get("family", []), {g["appid"] for g in games})
        if shared:
            played = local_playtime(steam, sid)
            for g in shared:
                g["playtime_forever"], g["rtime_last_played"] = played.get(g["appid"], (0, 0))
        games += shared
        if refresh is True:  # solo el botón "Actualizar": vuelve a pedir tags e imágenes de todos los juegos
            STORE_CACHE.unlink(missing_ok=True)
        store = store_info([g["appid"] for g in games])
        app_tags = {int(a): set(i.get("tags", [])) for a, i in store["apps"].items()}
        view = [{**g, "store": "steam"} for g in to_view(games, installed_ids(steam), store)]
        epic = epic_games({norm_name(g["name"]) for g in view})
        view += epic
        extra = json.loads(EXTRA_CACHE.read_text(encoding="utf-8")) if EXTRA_CACHE.exists() else {}
        if refresh is True:
            extra.pop("gog", None)  # "Actualizar" vuelve a pedir las portadas de GOG
        view += gog_games({norm_name(g["name"]) for g in view}, extra)
        view += msstore_games({norm_name(g["name"]) for g in view}, extra)  # antes que Game Pass: si lo instalaste, figura como tuyo
        if cfg.get("prefs", {}).get("gamepass"):  # solo si el usuario dijo que tiene Game Pass
            view += gamepass_games({norm_name(g["name"]) for g in view}, extra, refresh is True)
        EXTRA_CACHE.write_text(json.dumps(extra), encoding="utf-8")
        # launcher instalado pero sin juegos leídos: casi siempre falta abrir la Biblioteca una vez para que arme la caché
        epic_missing = not epic and any(p.exists() for p in (EPIC_DATA.parent, EPIC_V2, Path(os.environ.get("LOCALAPPDATA", "")) / "Epic Games/Launcher"))
        result = {"games": view, "collections": collections(steam, sid, app_tags), "epic_missing": epic_missing}
        LIBRARY_CACHE.write_text(json.dumps(result), encoding="utf-8")
        return {**result, "prefs": cfg.get("prefs", {})}

    def save_prefs(self, prefs):
        """Filtros, exclusiones y juegos ignorados; se guardan para la próxima vez."""
        if not isinstance(prefs, dict):
            return
        cfg = load_config()
        cfg["prefs"] = prefs
        CONFIG.write_text(json.dumps(cfg))

    def set_key(self, key):
        key = key.strip()
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", key):
            return {"needs_key": True, "error": "La key son 32 caracteres (letras A-F y números)."}
        cfg = load_config()
        cfg["api_key"] = key
        CONFIG.write_text(json.dumps(cfg))
        return self.library()

    def friends(self):
        """Amigos de Steam con nombre y avatar, para la ruleta compartida."""
        cfg = load_config()
        key, sid = cfg["api_key"], cfg.get("steam_id") or steam_id(steam_path())
        try:
            ids = [f["steamid"] for f in steam_get("ISteamUser/GetFriendList/v1/", root="friendslist",
                                                   key=key, steamid=sid, relationship="friend")["friends"]]
        except urllib.error.HTTPError as e:
            if e.code == 401:
                return {"error": "Steam no deja ver tu lista de amigos. Revisá la privacidad de tu perfil."}
            raise
        players = []
        for i in range(0, len(ids), 100):  # GetPlayerSummaries acepta hasta 100 por pedido
            players += steam_get("ISteamUser/GetPlayerSummaries/v2/", key=key, steamids=",".join(ids[i:i + 100]))["players"]
        return {"friends": sorted(({"steamid": p["steamid"], "name": p["personaname"], "avatar": p.get("avatarmedium")}
                                   for p in players), key=lambda f: f["name"].lower())}

    def friend_games(self, steamid):
        """Appids de la biblioteca de un amigo; lista vacía si la tiene privada."""
        if not re.fullmatch(r"\d{17}", str(steamid)):
            return {"appids": []}
        return {"appids": [g["appid"] for g in owned_games(load_config()["api_key"], steamid)]}

    def play(self, appid):
        # Steam se encarga de instalarlo si no está instalado
        os.startfile(f"steam://rungameid/{int(appid)}")

    def play_epic(self, epic_id):
        # el launcher de Epic ofrece instalarlo si no está instalado
        if EPIC_ID.fullmatch(str(epic_id)):
            os.startfile(f"com.epicgames.launcher://apps/{urllib.parse.quote(epic_id)}?action=launch&silent=true")

    def play_gog(self, gid):
        # instalado: se abre el .exe que registró GOG; si no, la ficha del juego en Galaxy (ofrece instalarlo)
        gid = str(gid)
        if not gid.isdigit():
            return
        inst = gog_installed().get(gid)
        try:
            if inst and Path(inst["exe"]).exists():
                os.startfile(inst["exe"], cwd=inst["dir"])
            else:
                os.startfile(f"goggalaxy://openGameView/{gid}")
        except OSError:
            os.startfile(f"https://www.gog.com/game/{gid}")  # sin Galaxy: al menos la tienda

    def play_xbox(self, pid):
        # la app de Xbox muestra el juego con Jugar o Instalar
        if XBOX_ID.fullmatch(str(pid)):
            try:
                os.startfile(f"msxbox://game/?productId={pid}")
            except OSError:
                os.startfile(f"ms-windows-store://pdp/?productid={pid}")  # sin la app de Xbox: Microsoft Store


_epic = epic_from_catalog([
    {"id": "c1", "namespace": "ns", "title": " Juego ", "categories": [{"path": "games"}, {"path": "applications"}],
     "mainGameItem": {"id": ""}, "releaseInfo": [{"appId": "App1", "platform": ["Windows"]}],
     "keyImages": [{"type": "DieselGameBoxTall", "url": "u"}]},
    {"id": "dlc", "namespace": "ns", "title": "DLC", "categories": [{"path": "games"}, {"path": "applications"}],
     "mainGameItem": {"id": "c1"}, "releaseInfo": [{"appId": "D", "platform": ["Windows"]}], "keyImages": []},
], {"App1"})
assert [(g["appid"], g["name"], g["installed"], g["epic"], g["header"]) for g in _epic] ==     [("epic:c1", "Juego", True, "ns:c1:App1", None)] and _epic[0]["cover"].startswith("u?w=600")
_epic = epic_from_catalog(_epic_items := [{"id": "c1", "namespace": "ns", "title": "J", "categories": [{"path": "games"}, {"path": "applications"}],
                           "releaseInfo": [{"appId": "App1", "platform": ["Windows"]}]}], set(), {"App1": 2.5}, {"ns:c1:App1": 99})
assert (_epic[0]["hours"], _epic[0]["last_played"], _epic[0]["installed"]) == (2.5, 99, False)
_xp = xbox_product({"ProductId": "9ABC", "Properties": {"PackageFamilyName": "Pub.Game_xyz"},
                    "MarketProperties": [{"OriginalReleaseDate": "2020-05-01T00:00:00.0000000Z"}],
                    "LocalizedProperties": [{"ProductTitle": " Juego ", "Images": [
                        {"ImagePurpose": "Poster", "Uri": "//img/p"}, {"ImagePurpose": "Poster", "Uri": "//img/otro"},
                        {"ImagePurpose": "SuperHeroArt", "Uri": "//img/h"}]}]})
assert (_xp["name"], _xp["pfn"], _xp["cover"], _xp["header"], _xp["hero"], _xp["released"]) == \
    ("Juego", "Pub.Game_xyz", "https://img/p?w=600", "https://img/h?w=460", "https://img/h?w=1280", 1588291200)
assert XBOX_ID.fullmatch("9P8LR42PTRGJ") and not XBOX_ID.fullmatch("9P8LR42PTRGJ&calc")
assert norm_name("Amnesia:  The Dark Descent™") == norm_name("amnesia the dark descent")
assert EPIC_ID.fullmatch("ns:c1:App1") and not EPIC_ID.fullmatch("x&calc.exe")
assert library_paths('"path"\t\t"D:\\\\SteamLibrary"') == [Path("D:\\SteamLibrary")]
assert to_view([{"appid": 1, "name": "X", "playtime_forever": 90}], {1},
               {"apps": {"1": {"tags": [7, 99], "cover": "c"}}, "tags": {"7": "Roguelike"}}) == \
    [{"appid": 1, "name": "X", "hours": 1.5, "installed": True, "last_played": 0, "family": [], "tags": ["Roguelike"],
      "cover": "c", "header": None, "hero": None, "reviews": None, "positive": None, "released": None}]
assert store_entry({"tags": [{"tagid": 1, "weight": 5}, {"tagid": 2, "weight": 9}],
                    "reviews": {"summary_filtered": {"review_score_label": "Positivas", "percent_positive": 80}}}) ==     {"tags": [2, 1], "reviews": "Positivas", "positive": 80, "released": None}
assert asset_urls({"asset_url_format": "steam/apps/5/${FILENAME}?t=1", "header": "ab/header.jpg"}) == \
    {"cover": None, "header": ASSETS_CDN + "steam/apps/5/ab/header.jpg?t=1", "hero": None}
assert asset_urls({}) == {}
assert parse_playtime('"apps" { "50" { "LastPlayed" "158" "Playtime" "263" } "70" { "Playtime" "9" } "80" { "x" "1" } "90" { "Playtime" "5" "cloud" { "q" "1" } } }') ==     {50: (263, 158), 70: (9, 0), 90: (5, 0)}

if __name__ == "__main__":
    webview.create_window("Jugame Roulette", str(HERE / "web" / "index.html"), js_api=Api(),
                          width=1180, height=760, min_size=(980, 620), background_color="#0a0d14")
    webview.start()
