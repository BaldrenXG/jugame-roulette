"""Steam Random: elige un juego al azar de tu biblioteca de Steam (instalados o no).

Python hace el trabajo (Steam local + Web API); la interfaz es web/index.html dentro de pywebview.
"""
import json, os, re, sys, urllib.error, urllib.parse, urllib.request, winreg
from pathlib import Path

import webview

HERE = Path(__file__).parent  # en el .exe es la carpeta temporal donde PyInstaller descomprime web/
# en el .exe los datos van a %APPDATA%: la carpeta temporal se borra y la del .exe puede no tener permisos
DATA = Path(os.environ["APPDATA"]) / "Steam Random" if getattr(sys, "frozen", False) else HERE
DATA.mkdir(exist_ok=True)
CONFIG = DATA / "config.json"
STORE_CACHE = DATA / "store_cache.json"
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

    def library(self, refresh=False):
        cfg = load_config()
        if not cfg.get("api_key"):
            return {"needs_key": True}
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
        if refresh:  # se vuelven a pedir tags e imágenes de todos los juegos
            STORE_CACHE.unlink(missing_ok=True)
        store = store_info([g["appid"] for g in games])
        app_tags = {int(a): set(i.get("tags", [])) for a, i in store["apps"].items()}
        return {"games": to_view(games, installed_ids(steam), store),
                "collections": collections(steam, sid, app_tags),
                "prefs": cfg.get("prefs", {})}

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
    webview.create_window("Steam Random", str(HERE / "web" / "index.html"), js_api=Api(),
                          width=1180, height=760, min_size=(980, 620), background_color="#0a0d14")
    webview.start()
