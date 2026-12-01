# XREAL Cloud Android

Android 14 с Google Play в Docker-контейнере, который стримит экран прямо в очки XREAL One Pro.
Телефон нужен только как модем, а управление идёт через AirMouse очков и пульт или джойстик, подключённый к телефону.

```
 Android-эмулятор (KVM, рисует на iGPU)
   -> окно в headless sway (wlroots, GPU)
   -> wf-recorder: захват dmabuf -> h264_vaapi (Quick Sync), 1080p60, без B-кадров
   -> stream.py :27191  ── HTTP /live (или голый TCP) ──> плеер очков (XREAL_LIVE=1)
 AirMouse очков ── HTTP /live/input/tap/X/Y  или  UDP :27191 "tap/X/Y" ──> scrcpy-control -> Android
 Пульт/джойстик на телефоне ── UDP :27191 "key/KEYCODE_BUTTON_A/down" ──┘
```

## Требования

- x86_64 Linux-хост с `/dev/kvm` (VT-x включён) и Intel iGPU (`/dev/dri`). Проверено на QNAP TS-464 (Celeron N5095, QTS 6.1).
- binder в ядре хоста **не нужен**: Android работает в своей KVM-виртуалке.
- Около 6 ГБ RAM для Android и около 10 ГБ на диске (SDK, образ, данные).

## Запуск

`docker-compose.yml` лежит в корне репозитория. В QNAP: Container Station → Applications → Create, вставьте файл и поправьте путь к `/data`.

При первом запуске контейнер скачивает Android SDK, эмулятор и образ Google Play (около 4 ГБ) и тем самым
принимает лицензию Android SDK. В сам Docker-образ эти файлы не входят, их нельзя распространять.
Дальше Android загружается примерно за 50 секунд. Готовность видно в логе: `[cloud] android booted`.

### Вход в Google (один раз)

```sh
adb connect NAS_IP:27155
scrcpy -s NAS_IP:27155        # откроется экран Android, войдите в Play Store
```

## Порты и API

| Порт | Что |
|---|---|
| 27191/tcp | `GET /live`: поток H.264 Annex B. Голое TCP-подключение без запроса тоже получает поток (`tcp://NAS:27191`). Одновременно один зритель, новый вытесняет старого. |
| 27191/tcp | `GET /live/input/<cmd>` → 204: тот же протокол, что у XREAL Stream (AirMouse плеера) |
| 27191/udp | ввод с минимальной задержкой: одна датаграмма = одна команда (можно несколько через `\n`) |
| 27190/udp | маяк `XREAL-CLOUD 1 <name> <port>` (broadcast каждые 2 с) |
| mDNS | `_xreal-cloud._tcp`, TXT: `path=/live input=udp token=0/1` |
| 27180/tcp | **веб-просмотр** `http://NAS:27180/`: экран Android в браузере, мышь, колесо и клавиатура (свой поток, по умолчанию 720p); `/status`, `/screenshot`, `/start?pkg=...`, `/input/<cmd>` |
| 27155/tcp | adb эмулятора (scrcpy, установка APK) |

Команды ввода (координаты 0..10000 по всей картинке):

```
tap/X/Y                 клик
scroll/X/Y/D            прокрутка, D = -4..4 (плюс = вверх)
touch/down|move|up/X/Y  перетаскивание
back | home | recents | power | menu | enter | up | down | left | right | center | play | volup | voldown
key/KEYCODE_BUTTON_A[/down|up]   любая Android-клавиша (имя или число), для пультов и геймпадов
text/<urlencoded>       ввод текста
```

Если задан `TOKEN`: HTTP-пути начинаются с `/<TOKEN>/live`, UDP-датаграмма начинается с `<TOKEN> `,
а голый TCP отключён. Задавайте токен, если порты открыты в интернет.

## Android по требованию

Android работает только когда им пользуются:

| Состояние | Когда | Что тратит |
|---|---|---|
| работает | есть зритель (очки или браузер) или ввод | CPU, GPU, ~6 ГБ RAM |
| пауза | `IDLE_PAUSE_MIN` (10) минут без зрителей | только RAM, просыпается мгновенно |
| выключен | `IDLE_STOP_MIN` (60) минут без зрителей | ничего; при выходе сохраняется снимок |

Очки, браузер или ввод будят Android. Из снимка он поднимается примерно за 10–20 с, с холодной загрузки около 60 с.
UDP-датаграмма `wake` на порт 27191 поднимает Android заранее, например когда очки появились в сети.
С `BOOT_ON_START=1` Android стартует вместе с контейнером.

## Переменные

`IDLE_PAUSE_MIN IDLE_STOP_MIN BOOT_ON_START WEB_HEIGHT WEB_QP QP RC_MODE WIDTH HEIGHT FPS DPI BITRATE_KBPS GOP RAM_MB CPUS API_LEVEL DATA_SIZE TOKEN SERVER_NAME ANNOUNCE EMU_GPU EMU_EXTRA ENCODER_CMD`.
Если нужно начисто сбросить Android, запустите один раз с `EMU_EXTRA=-wipe-data`.

## Измерено (TS-464, N5095)

- Отрисовка на GPU: `Mesa Intel UHD Graphics (JSL)`, GLES и Vulkan через хост.
- Кодирование: VAAPI `EncSliceLP` (Quick Sync low-power), H.264 High 1920×1080, CFR 60.
- Захват на самом NAS: около 60 уникальных кадров/с при прокрутке (Android рисует 55–59, джанк 0,4%).
- До очков через VPN (RTT 30–110 мс, Mac как ретранслятор): 32–40 fps. Кадры теряются из-за неровной сети
  и последовательной обработки в плеере (~26 мс на кадр, если кадры приходят пачками). В домашней сети запас больше.
- Качество: по умолчанию CQP `QP=22`. Режим VBR в low-power Quick Sync на Jasper Lake выдавал меньше 1 Мбит/с
  вместо 12 и размазывал движение. CQP 20 на прокрутке интерфейса даёт около 1,5 Мбит/с и чистую картинку.
- Важно: если первый поток сломан, декодер очков может застрять, и плеер уйдёт в программное декодирование
  (в логе `Software video decoder`, около 30 fps). Освобождается переподключением очков.
- CAVLC (`coder=cavlc`) очки декодируют чуть быстрее, чем CABAC (38–40 против 35–36 fps), он включён по умолчанию.
- Переменная частота (только реальные кадры) включена по умолчанию (`VFR=1`). Режим CFR (`-r 60`) после пауз шлёт пачки дубликатов.
- Ввод по HTTP: 80–130 мс на запрос через VPN. По UDP одна датаграмма, без рукопожатия.
- Подстройка кодировщика без перезапуска: файл `/data/encoder.args` с дополнительными аргументами wf-recorder, читается при каждом новом зрителе.
