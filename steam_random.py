"""Steam Random: elige un juego al azar de tu biblioteca de Steam (instalados o no).

Python hace el trabajo (Steam local + Web API); la interfaz es web/index.html dentro de pywebview.
"""
import json, os, re, urllib.error, urllib.request, winreg
from pathlib import Path

import webview

HERE = Path(__file__).parent
CONFIG = HERE / "config.json"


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


def load_config():
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def to_view(games, installed):
    return [{"appid": g["appid"], "name": g["name"],
             "hours": round(g.get("playtime_forever", 0) / 60, 1),
             "installed": g["appid"] in installed} for g in games]


class Api:
    """Métodos que la interfaz llama con window.pywebview.api.<metodo>()."""

    def library(self):
        cfg = load_config()
        if not cfg.get("api_key"):
            return {"needs_key": True}
        steam = steam_path()
        try:
            games = owned_games(cfg["api_key"], cfg.get("steam_id") or steam_id(steam))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {"needs_key": True, "error": "Steam rechazó la API key. Revisala."}
            raise
        if not games:
            return {"error": "Steam no devolvió juegos. ¿Los detalles de juego de tu perfil son privados?"}
        return {"games": to_view(games, installed_ids(steam))}

    def set_key(self, key):
        key = key.strip()
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", key):
            return {"needs_key": True, "error": "La key son 32 caracteres (letras A-F y números)."}
        cfg = load_config()
        cfg["api_key"] = key
        CONFIG.write_text(json.dumps(cfg))
        return self.library()

    def play(self, appid):
        # Steam se encarga de instalarlo si no está instalado
        os.startfile(f"steam://rungameid/{int(appid)}")


assert library_paths('"path"\t\t"D:\\\\SteamLibrary"') == [Path("D:\\SteamLibrary")]
assert to_view([{"appid": 1, "name": "X", "playtime_forever": 90}], {1}) == \
    [{"appid": 1, "name": "X", "hours": 1.5, "installed": True}]

if __name__ == "__main__":
    webview.create_window("Steam Random", str(HERE / "web" / "index.html"), js_api=Api(),
                          width=1000, height=720, min_size=(760, 600), background_color="#0b0f17")
    webview.start()
