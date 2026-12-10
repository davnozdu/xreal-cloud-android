# XREAL Cloud Android

[![GitHub Sponsors](https://img.shields.io/badge/GitHub%20Sponsors-%D0%BE%D1%82%20%245-EA4AAA?labelColor=24292f&logo=githubsponsors&logoColor=white)](https://github.com/sponsors/davnozdu) [![PayPal](https://img.shields.io/badge/PayPal-%D0%BF%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-00457C?labelColor=0070ba&logo=paypal&logoColor=white)](https://paypal.me/davnozdu) [![ЮMoney](https://davnozdu.github.io/support/badges/yoomoney.svg)](https://yoomoney.ru/to/41001241988579)

Android 14 с Google Play в Docker-контейнере на NAS. Он стримит экран и звук прямо в очки XREAL One Pro.
Телефон нужен только как модем (раздаёт сеть очкам). Управление идёт через AirMouse очков, позже через пульт или геймпад на телефоне.

```
 Android-эмулятор (KVM, рисует на iGPU)
   -> окно в headless sway (wlroots, GPU)
   -> wf-recorder: захват dmabuf -> h264_vaapi (Quick Sync), 1080p60, CQP
   -> stream.py :27191  ── /<PASSWORD>/live ──> плеер очков (XREAL_LIVE=1), 60 fps
 Звук Android -> PulseAudio -> /<PASSWORD>/audio (PCM или AAC) -> xreal_audiod в очках
 AirMouse очков ── UDP :27191 "/<PASSWORD>/live tap/X/Y" ──> scrcpy-control -> Android
```

## Быстрый старт

1. **Установка.** В QNAP: Container Station → Applications → Create, вставьте [`docker-compose.yml`](docker-compose.yml).
   Поменяйте `PASSWORD` и при необходимости путь к `/data`.
2. **Первый запуск.** Контейнер скачивает Android SDK, эмулятор и образ Google Play (около 4 ГБ) и тем самым принимает лицензию Android SDK.
   В сам Docker-образ эти файлы не входят: их нельзя распространять. Первая загрузка Android занимает около 25–60 с.
3. **Браузер.** Откройте `http://NAS:27180/` и введите `PASSWORD`. Слева экран Android с мышью, колесом и клавиатурой.
   Войдите в Google и обновите YouTube и Play Store.
4. **Очки.** В файле `/usrdata/opt/var/portal/source.conf` на очках пропишите:
   ```
   CLOUD_SERVER=192.168.0.205      # адрес NAS
   CLOUD_PASSWORD=<PASSWORD>       # тот же, что в compose
   # CLOUD_AUDIO=aac               # только для медленной сети (VPN); дома не нужно
   ```
5. **Пользуйтесь.** В очках откройте **Portal**: там появятся карточки приложений с NAS.
   Клик по карточке запускает приложение в облачном Android, очки получают видео и звук.

## Панель администрирования

`http://NAS:27180/` → кнопка **«Панель администрирования»** вверху страницы.
- Список всех приложений Android с иконками.
- Отмеченные галочкой приложения появляются карточками в портале очков. Известные видеоприложения
  (YouTube, Plezy, Kodi и подобные) отмечаются сами.
- Новые приложения ставьте из Play Store на экране слева, они появятся в списке.
- Выбор хранится в `/data/portal/pinned.json`.

## Пароль

`PASSWORD` закрывает всё:
- браузер: форма входа, cookie на 30 дней; неверный пароль задерживает ответ на 1,5 с;
- видео и звук очков: путь `/<PASSWORD>/live` и `/<PASSWORD>/audio`; голое TCP-подключение без пути отклоняется;
- ввод по UDP: датаграмма начинается с `/<PASSWORD>/...` или `<PASSWORD> `;
- скрипты очков (карточки портала): `http://NAS:27180/p/<PASSWORD>/...`.

Без `PASSWORD` сервер открыт для всех в сети. adb на порту 27155 даёт полный доступ к Android без пароля,
поэтому выключен (включается `ADB_LAN=1`).

## Как очки находят сервер

Соединения всегда начинают очки: они ходят на `CLOUD_SERVER` из `source.conf`. Сервер ничего в очки не шлёт,
поэтому это работает и через NAT телефона. Открытие портала само будит Android: запрос карточек запускает его в фоне.
Сервер ещё объявляет себя в сети (mDNS `_xreal-cloud._tcp` и UDP-маяк на 27190), но до очков за телефоном
эти объявления обычно не доходят. Это для других клиентов.

## Хранение данных

Всё, что Android хранит, лежит в `/data` (папка NAS из `volumes`) и переживает обновление образа и пересоздание контейнера:
- `avd/cloud.avd/userdata-qemu.img.qcow2`: установленные приложения, аккаунт Google, настройки;
- `avd/cloud.avd/snapshots`: снимок для быстрой загрузки;
- `sdk`: эмулятор и образ Android (скачиваются один раз);
- `portal`: иконки и избранное для очков.

Если нужно начисто сбросить Android, запустите один раз с `EMU_EXTRA=-wipe-data`.

## Android по требованию

| Состояние | Когда | Что тратит |
|---|---|---|
| работает | есть зритель (очки или браузер) или ввод | CPU, GPU, ~6 ГБ RAM |
| пауза | `IDLE_PAUSE_MIN` (10) минут без зрителей | только RAM, просыпается мгновенно |
| выключен | `IDLE_STOP_MIN` (60) минут без зрителей | ничего; при выходе сохраняется снимок |

Из снимка Android поднимается за 5–7 с, с холодной загрузки около 25 с. С `BOOT_ON_START=1` он стартует вместе с контейнером.

## Звук

Звук Android идёт в очки отдельным потоком, мимо телефона:
- `/audio`: PCM s16le 48 кГц стерео, около 1,5 Мбит/с. Лучшее качество, для домашней сети.
- `/audio.aac`: AAC 160 кбит/с, для медленной сети. В очках включается строкой `CLOUD_AUDIO=aac`.

В очках звук играет `xreal_audiod` (лаунчер, ветка `feat/cloud-portal`). Особенность прошивки: пока играет наш поток,
звук с телефона по USB заглушен. Перед просмотром с телефона перезагрузите очки (6 нажатий кнопки X).

## Порты и API

| Порт | Что |
|---|---|
| 27191/tcp | `/<PASSWORD>/live`: поток H.264 Annex B, один зритель (новый вытесняет старого); `/<PASSWORD>/audio`, `/<PASSWORD>/audio.aac` |
| 27191/udp | ввод с минимальной задержкой: одна датаграмма = одна команда; `ping` → `pong`; `wake` будит Android |
| 27180/tcp | браузер `http://NAS:27180/`: экран Android и панель администрирования. API: `/status`, `/wake`, `/screenshot`, `/start?pkg=...`, `/input/<cmd>`, `/apps`, `/apps/pin?pkg=..&on=1`, `/portal/cards.tsv` |
| 27190/udp | маяк `XREAL-CLOUD 1 <name> <port>` |
| 27155/tcp | adb эмулятора, только при `ADB_LAN=1` |

Команды ввода (координаты 0..10000 по всей картинке):

```
tap/X/Y                 клик
scroll/X/Y/D            прокрутка, D = -4..4 (плюс = вверх)
touch/down|move|up/X/Y  перетаскивание
back | home | recents | power | menu | enter | up | down | left | right | center | play | volup | voldown
key/KEYCODE_BUTTON_A[/down|up]   любая Android-клавиша (имя или число), для пультов и геймпадов
text/<urlencoded>       ввод текста
```


## Переменные

| Переменная | По умолчанию | Что |
|---|---|---|
| `PASSWORD` | пусто | пароль для браузера, очков и ввода |
| `SERVER_NAME` | hostname | имя в объявлениях |
| `BOOT_ON_START` | 0 | 1 = Android стартует вместе с контейнером |
| `IDLE_PAUSE_MIN` / `IDLE_STOP_MIN` | 10 / 60 | пауза и выключение без зрителей |
| `WIDTH` `HEIGHT` `FPS` `DPI` | 1920 1080 60 240 | экран Android и поток |
| `QP` | 22 | качество (CQP): меньше = лучше, 18–26 |
| `WEB_HEIGHT` `WEB_QP` `WEB_FPS` | 720 | поток для браузера |
| `AUDIO_FORMAT` `AUDIO_KBPS` | pcm 160 | формат `/audio` по умолчанию |
| `RAM_MB` `CPUS` `API_LEVEL` `DATA_SIZE` | 6144 4 34 16G | виртуальная машина Android |
| `ADB_LAN` | 0 | 1 = adb на 27155 (без пароля!) |
| `ANNOUNCE` | 1 | mDNS и маяк |
| `EMU_GPU` `EMU_FEATURES` `EMU_EXTRA` | host, `-feature -Vulkan` | флаги эмулятора |
| `RC_MODE` `BITRATE_KBPS` `GOP` `VFR` `ENCODER_CMD` | | тонкая настройка кодировщика |

Подстройка кодировщика без перезапуска: файл `/data/encoder.args` с дополнительными аргументами wf-recorder, читается при каждом новом зрителе.

## Заметки (TS-464, N5095)

- В очках 60 fps: аппаратный декодер и вывод без копирования.
- Видео в Chrome и WebView (YouTube в браузере) рисуется только без гостевого Vulkan, поэтому по умолчанию стоит `-feature -Vulkan`.
  Аппаратные декодеры видео эмулятора включены.
- Качество: CQP `QP=22`. Режим VBR в low-power Quick Sync на Jasper Lake выдавал меньше 1 Мбит/с и размазывал движение.
- CAVLC очки декодируют быстрее, чем CABAC. Переменная частота кадров (только реальные кадры) включена по умолчанию.
- Если первый поток сломан, декодер очков может застрять в программном режиме (в логе `Software video decoder`, около 30 fps).
  Лечится переподключением или перезагрузкой очков.
- Через VPN несжатый звук вместе с видео 1080p даёт недоливы (хрип). Для такой сети используйте `CLOUD_AUDIO=aac`.

## Поддержать проект

Проект делается в свободное время и бесплатно. Если он сэкономил вам время — можно отблагодарить:

[![GitHub Sponsors](https://img.shields.io/badge/GitHub%20Sponsors-%D0%BE%D1%82%20%245-EA4AAA?labelColor=24292f&logo=githubsponsors&logoColor=white)](https://github.com/sponsors/davnozdu) [![PayPal](https://img.shields.io/badge/PayPal-%D0%BF%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-00457C?labelColor=0070ba&logo=paypal&logoColor=white)](https://paypal.me/davnozdu) [![ЮMoney](https://davnozdu.github.io/support/badges/yoomoney.svg)](https://yoomoney.ru/to/41001241988579)

Спонсорство по желанию: код и релизы остаются открытыми для всех.
