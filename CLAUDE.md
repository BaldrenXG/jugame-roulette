# Steam Random

App de escritorio (Windows) que lee la biblioteca de Steam del usuario —instalados o no— y elige un juego al azar. La idea es ir sumando funciones y, más adelante, compartirla con amigos para que la usen con su propia cuenta.

## Cómo está armada
- `steam_random.py`: backend en Python. Detecta Steam por el registro, la cuenta por `config/loginusers.vdf`, los instalados por los `appmanifest_*.acf` de cada carpeta de `libraryfolders.vdf`, y la biblioteca completa con la Steam Web API (`IPlayerService/GetOwnedGames`). La clase `Api` se expone a JS con pywebview.
- `web/index.html`: toda la interfaz (HTML + CSS + JS en un archivo). Llama al backend con `await pywebview.api.<metodo>()`. Portadas desde el CDN de Steam por appid (`library_600x900.jpg`, fallback `header.jpg`).
- `config.json`: guarda la API key. Está en `.gitignore`; nunca commitearlo ni embeber la key en el código.
- Juegos se lanzan con `steam://rungameid/<appid>` (Steam ofrece instalar si falta).

## Correr
```
pip install -r requirements.txt
python steam_random.py
```
Las aserciones al final de `steam_random.py` son el self-check de la lógica; corren al importar.

## Armar el .exe
```
pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name "Steam Random" --icon icon.ico --add-data "web;web" steam_random.py
```
Sale en `dist/Steam Random.exe`. En el .exe, `config.json` y `store_cache.json` van a `%APPDATA%\Steam Random` (ver `DATA` en `steam_random.py`); corriendo con Python siguen al lado del script. Necesita el runtime WebView2 (viene con Windows 10/11 actualizados).

## Decisiones
- Interfaz en HTML/CSS (pywebview) para que se pueda hacer linda; nada de frameworks JS por ahora.
- Textos de la app en español rioplatense.
- Compartir con amigos: empaquetar con PyInstaller (cuidar rutas: `__file__` cambia en modo frozen). Cada amigo usa su propia API key; más adelante, quizá un backend propio que guarde la key. Nunca distribuir la key del dueño.
