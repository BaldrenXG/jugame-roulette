# Jugame Roulette

¿No sabés a qué jugar? Jugame Roulette lee tu biblioteca de **Steam**, **Epic Games**, **GOG** y los instalados desde la **Microsoft Store**, y si querés el catálogo de **PC Game Pass** (instalados o no), y te elige un juego al azar. Es una app de escritorio para Windows.

Es parte de **Jugame**, una web para registrar y reseñar juegos que está en camino.

## Qué hace

- **Ruleta** sobre toda tu biblioteca, con portada, horas jugadas, reseñas y fecha de salida.
- **Filtros:** solo instalados, nunca jugados, ya jugados, tope de horas y tienda.
- **Tags y colecciones de Steam** para incluir o excluir (por ejemplo, "nada de roguelikes").
- **Juegos ignorados**, que nunca salen en la ruleta.
- **Perfiles** para guardar combinaciones de filtros.
- **Jugar con amigos:** elegí amigos de Steam y la ruleta te muestra solo juegos que tienen todos (o alguno).
- **Biblioteca familiar:** suma los juegos que te prestan por Steam Family.
- **Votación:** arma una lista de 3 a 7 juegos al azar para copiar a WhatsApp o Discord y que voten.
- Con **Jugar**, el juego abre en su launcher (Steam, Epic, GOG Galaxy o la app de Xbox); si no está instalado, te ofrece instalarlo.

## Descargar

Bajá `Jugame Roulette.exe` desde [Releases](https://github.com/BaldrenXG/jugame-roulette/releases) y abrilo; no hace falta instalar nada. Necesita el runtime WebView2, que ya viene con Windows 10 y 11 actualizados.

Windows puede mostrar el aviso de SmartScreen porque el .exe no está firmado: tocá "Más información" → "Ejecutar de todas formas". Si preferís no confiar en un .exe, corré la app desde el código (abajo).

## Tu API key de Steam

La app usa la API web de Steam para leer tu biblioteca, así que te pide una key la primera vez:

1. Entrá a <https://steamcommunity.com/dev/apikey> con tu cuenta de Steam.
2. En "Domain name" poné cualquier cosa (por ejemplo, `localhost`) y aceptá.
3. Copiá la key y pegala en la app.

Tu perfil de Steam tiene que tener los **detalles de juegos públicos** para que aparezca la biblioteca completa.

La key se guarda **solo en tu PC** (`%APPDATA%\Jugame Roulette\config.json`) y únicamente se usa para hablar con Steam. No la compartas: cada persona usa la suya.

Epic no necesita key: la app lee la caché del Epic Games Launcher, así que alcanza con haberlo abierto alguna vez con tu cuenta. Si no aparecen tus juegos de Epic, abrí el launcher, entrá a Biblioteca y tocá actualizar en la app.

GOG tampoco necesita key: con **GOG Galaxy** aparece toda tu biblioteca; sin Galaxy, solo los juegos instalados. **PC Game Pass** se suma prendiendo "Tengo PC Game Pass" en Biblioteca (la app no puede comprobar si tenés la suscripción).

## Correr desde el código

Necesitás Python 3.10 o más nuevo.

```
pip install -r requirements.txt
python steam_random.py
```

### Armar el .exe

```
pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name "Jugame Roulette" --icon icon.ico --add-data "web;web" steam_random.py
```

Sale en `dist/Jugame Roulette.exe`.

## Cómo está hecha

- `steam_random.py`: backend en Python. Lee Steam (registro, archivos locales y API web) y la caché del launcher de Epic, y se expone a la interfaz con [pywebview](https://pywebview.flowrl.com/).
- `web/index.html`: toda la interfaz, en HTML, CSS y JS sin frameworks.

## Licencia

[MIT](LICENSE). No está afiliada a Valve, Epic Games, GOG ni Microsoft.
