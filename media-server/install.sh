#!/usr/bin/env bash
# ============================================================================
#  Torlamp — guided installer (Linux / NAS / Raspberry Pi)
#
#  Fresh install: choose IP-hiding (WARP), generate .env, bring up the stack,
#  auto-read the Jackett API key, enable CORS + link FlareSolverr, tune
#  TorrServer, then open the Jackett web UI so you can add search indexers
#  there (public ones instantly; login/captcha trackers via their own form).
#
#  If a server is already installed here it offers REPAIR / DELETE / QUIT —
#  plus UPDATE when a newer GitHub release than the local VERSION exists
#  (downloads the release, replaces the stack files, keeps all data, then
#  re-runs itself as repair with a docker image pull).
#
#  Usage:  bash install.sh        (run from the media-server/ folder)
#  Safe to re-run — it's idempotent. UI language: English / Українська / Русский.
#
#  Non-interactive (CI / automation): NONINTERACTIVE=1, optionally ACTION=
#  install|repair|update|delete (delete needs FORCE=1) and WANT_WARP=0|1.
#  TORLAMP_SKIP_UPDATE_CHECK=1 disables the release check.
# ============================================================================
# The script needs bash 4.3+ (associative arrays, namerefs); macOS ships 3.2.
# Hand over to a Homebrew bash when there is one, otherwise explain.
# shellcheck disable=SC2016  # expanded by the bash being tested, not by us
_bash_ok='[ $(( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] )) -ge 403 ]'
if ! eval "$_bash_ok"; then
  for _b in /opt/homebrew/bin/bash /usr/local/bin/bash; do
    if [ -x "$_b" ] && "$_b" -c "$_bash_ok"; then exec "$_b" "$0" "$@"; fi
  done
  echo "Torlamp needs bash 4.3 or newer, this is $BASH_VERSION." >&2
  echo "On macOS: brew install bash   - then run the installer again." >&2
  exit 1
fi
set -Eeuo pipefail
trap 'printf "\e[31mInstaller aborted (line %s).\e[0m\n" "$LINENO" >&2' ERR
SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"
cd "$SCRIPT_DIR" || exit 1

HELPER=(python3 lib/setup_helpers.py)
COMPOSE_FILE="docker-compose.yml"

# --- Version / updates -------------------------------------------------------
TORLAMP_REPO="grosterr/torlamp"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
# VERSION ships at the bundle root; old (pre-1.1) installs have none -> "0",
# which makes any published release count as an update.
LOCAL_VERSION="0"
for _vf in "$ROOT_DIR/VERSION" "$SCRIPT_DIR/VERSION"; do
  if [ -f "$_vf" ]; then LOCAL_VERSION="$(tr -d ' \t\r\n' < "$_vf")"; break; fi
done

C_GREEN=$'\e[32m'; C_YEL=$'\e[33m'; C_RED=$'\e[31m'; C_CYAN=$'\e[36m'; C_DIM=$'\e[90m'; C_OFF=$'\e[0m'
say()  { printf '%s%s%s\n' "$C_CYAN" "$*" "$C_OFF"; }
ok()   { printf '  %s+ %s%s\n' "$C_GREEN" "$*" "$C_OFF"; }
warn() { printf '  %s! %s%s\n' "$C_YEL" "$*" "$C_OFF"; }
die()  { printf '%s%s%s\n' "$C_RED" "$*" "$C_OFF" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# --- Localization -----------------------------------------------------------
# shellcheck disable=SC2034  # T_* tables are read via the `t()` nameref (T_$L)
declare -A T_en=(
  [installed_title]="A media server is already installed here" [d_repair]="Re-apply config and restart the stack"
  [d_delete]="Stop and remove containers + data" [d_quit]="Exit without changes"
  [ask_action]="[R]epair, [D]elete, or [Q]uit? " [repairing]="Repairing existing installation..."
  [d_update]="Download the new version and update"
  [ask_action_upd]="[U]pdate, [R]epair, [D]elete, or [Q]uit? "
  [upd_check]="Checking for updates..." [upd_avail]="Update available: %s (installed: %s)"
  [upd_git]="This folder is a git checkout - update with 'git pull' instead. Refreshing Docker images only."
  [upd_fail]="Could not download the update - check your internet connection and try again later."
  [upd_downloading]="Downloading Torlamp %s..." [upd_done]="Files updated to %s - restarting the installer..."
  [pulling]="Pulling fresh Docker images..."
  [del_confirm]="This removes containers, volumes AND data (jackett_config, torrserver_data, warp, .env). Type 'delete' to confirm: "
  [del_cancel]="Cancelled - nothing removed." [removing]="Removing the media server..."
  [removed]="Removed containers, volumes and data. Re-run install.sh to set up again."
  [cl_title]="Space = toggle, Enter = confirm.\nCore (TorrServer + Jackett) is always installed."
  [warp_item]="Hide IP for P2P (Cloudflare WARP)" [ask_warp]="Hide your IP for P2P via Cloudflare WARP? [y/N] "
  [solverr_item]="FlareSolverr (Cloudflare bypass; ~0.5 GB RAM)"
  [ask_solverr]="Enable FlareSolverr (Cloudflare bypass for protected trackers; ~0.5 GB RAM)? [Y/n] "
  [warp_gen]="Generating a free Cloudflare WARP profile..." [warp_ok]="WARP profile generated."
  [warp_parsefail]="Could not parse WARP profile - set WARP_PRIVATE_KEY in .env manually."
  [warp_genfail]="WARP profile generation failed - you can set WARP keys in .env later."
  [writing]="Writing .env..." [env_ready]=".env ready" [starting]="Starting containers (%s)..."
  [waiting]="Waiting for Jackett..." [conf_jackett]="Configuring Jackett..."
  [api_ok]="API key read automatically; CORS + FlareSolverr linked."
  [api_fail]="Could not read Jackett API key yet - open http://localhost:9117 and re-run."
  [tuning]="Tuning TorrServer..." [torr_unreach]="TorrServer not reachable yet - re-run later to tune."
  [opening_jackett]="Opening Jackett in browser to add indexers..."
  [finished]="Done." [repaired]="Repaired." [point]="Point Lampa at your server:"
  [apilabel]="API key" [paste]="(paste it into Lampa -> Parser/Jackett)"
  [ipon]="IP hiding : ON - verify with: docker exec warp wget -qO- https://api.ipify.org"
  [reminder]="Reminder: for WAN access, forward TCP+UDP port %s on your router."
  [bad_port]="TORRSERVER_PEER_PORT=%s in .env is not a valid port - using 42116."
  [jk_nopass]="The Jackett panel has no password: anyone on your network can open it. Set one at the bottom of its page (Admin password)."
  [lang_prompt]="Language: [1] English  [2] Українська  [3] Русский"
  [tagline]="Fuel for your Lampa — a light local media server" [ip_select]="Select IP address for Lampa:"
  [saved_info]="Access details saved to: lampa_settings.txt"
  [tc_item]="Transcoder: 4K/HDR -> 1080p for weak TVs (GPU/CPU)"
  [ask_tc]="Enable the transcoder (4K/HDR -> 1080p on the fly for weak TVs / Android sticks)? [y/N] "
  [tc_build]="Building the transcoder image (first time: a few minutes)..."
  [tc_gpu]="Transcoder: NVIDIA GPU found - encoding on NVENC."
  [tc_nogpu]="Transcoder: no NVIDIA GPU in Docker - encoding on the CPU (fine for 1080p, slow for 4K)."
  [tc_port]="Port %s is busy - the transcoder uses %s." [tc_label]="Transcoder"
  [tc_hint]="(only on the weak TV: Lampa -> TorrServer -> extra link = this address, 'Use link' = 'Additional', then switch on 'Transcoding')"
)
# shellcheck disable=SC2034
declare -A T_uk=(
  [installed_title]="Медіасервер уже встановлено в цій папці" [d_repair]="Перевстановити конфіг і перезапустити стек"
  [d_delete]="Зупинити й видалити контейнери + дані" [d_quit]="Вийти без змін"
  [ask_action]="[R] Ремонт, [D] Видалити, [Q] Вихід? " [repairing]="Ремонт наявної інсталяції..."
  [d_update]="Завантажити нову версію та оновити"
  [ask_action_upd]="[U] Оновити, [R] Ремонт, [D] Видалити, [Q] Вихід? "
  [upd_check]="Перевірка оновлень..." [upd_avail]="Доступне оновлення: %s (встановлено: %s)"
  [upd_git]="Ця тека - git-репозиторій: оновлюйтеся через 'git pull'. Наразі лише оновлю Docker-образи."
  [upd_fail]="Не вдалося завантажити оновлення - перевірте інтернет і спробуйте пізніше."
  [upd_downloading]="Завантаження Torlamp %s..." [upd_done]="Файли оновлено до %s - перезапуск інсталятора..."
  [pulling]="Завантаження свіжих Docker-образів..."
  [del_confirm]="Це видалить контейнери, томи ТА дані (jackett_config, torrserver_data, warp, .env). Введіть 'delete' для підтвердження: "
  [del_cancel]="Скасовано - нічого не видалено." [removing]="Видалення медіасервера..."
  [removed]="Видалено контейнери, томи й дані. Запустіть install.sh знову, щоб налаштувати."
  [cl_title]="Пробіл = перемкнути, Enter = підтвердити.\nЯдро (TorrServer + Jackett) ставиться завжди."
  [warp_item]="Приховати IP для P2P (Cloudflare WARP)" [ask_warp]="Приховати вашу IP для P2P через Cloudflare WARP? [y/N] "
  [solverr_item]="FlareSolverr (обхід Cloudflare; ~0.5 ГБ RAM)"
  [ask_solverr]="Увімкнути FlareSolverr (обхід Cloudflare для захищених трекерів; ~0.5 ГБ RAM)? [Y/n] "
  [warp_gen]="Генерація безкоштовного профілю Cloudflare WARP..." [warp_ok]="Профіль WARP згенеровано."
  [warp_parsefail]="Не вдалося розібрати профіль WARP - впишіть WARP_PRIVATE_KEY у .env вручну."
  [warp_genfail]="Не вдалося згенерувати профіль WARP - ключі WARP можна вписати в .env пізніше."
  [writing]="Запис .env..." [env_ready]=".env готовий" [starting]="Запуск контейнерів (%s)..."
  [waiting]="Очікування Jackett..." [conf_jackett]="Налаштування Jackett..."
  [api_ok]="API-ключ зчитано автоматично; CORS + FlareSolverr під'єднано."
  [api_fail]="Поки не вдалося зчитати API-ключ Jackett - відкрийте http://localhost:9117 і запустіть знову."
  [tuning]="Оптимізація TorrServer..." [torr_unreach]="TorrServer поки недоступний - запустіть пізніше для налаштування."
  [opening_jackett]="Відкриваємо Jackett у браузері для додавання індексаторів..."
  [finished]="Готово." [repaired]="Відремонтовано." [point]="Вкажіть у Lampa адресу сервера:"
  [apilabel]="API-ключ" [paste]="(вставте в Lampa -> Парсер/Jackett)"
  [ipon]="Приховування IP: УВІМК - перевірка: docker exec warp wget -qO- https://api.ipify.org"
  [reminder]="Нагадування: для доступу з інтернету пробросьте TCP+UDP порт %s на роутері."
  [bad_port]="TORRSERVER_PEER_PORT=%s у .env - не порт, використовую 42116."
  [jk_nopass]="Панель Jackett без пароля: її може відкрити будь-хто у вашій мережі. Задайте його внизу сторінки Jackett (Admin password)."
  [lang_prompt]="Мова: [1] English  [2] Українська  [3] Русский"
  [tagline]="Живлення для вашої Lampa — легкий локальний медіасервер" [ip_select]="Виберіть IP-адресу для Lampa:"
  [saved_info]="Адреси, ключі та інструкцію збережено у файл: lampa_settings.txt"
  [tc_item]="Транскодер: 4K/HDR -> 1080p для слабких ТВ (GPU/CPU)"
  [ask_tc]="Увімкнути транскодер (4K/HDR -> 1080p на льоту для слабких ТВ / Android-приставок)? [y/N] "
  [tc_build]="Збірка образу транскодера (уперше - кілька хвилин)..."
  [tc_gpu]="Транскодер: знайдено NVIDIA GPU - кодування на NVENC."
  [tc_nogpu]="Транскодер: NVIDIA GPU у Docker немає - кодування на CPU (для 1080p ок, для 4K повільно)."
  [tc_port]="Порт %s зайнятий - транскодер працюватиме на %s." [tc_label]="Транскодер"
  [tc_hint]="(лише на слабкому ТВ: Lampa -> TorrServer -> додаткове посилання = ця адреса, 'Використовувати посилання' = 'Додаткове', далі увімкніть 'Перекодування')"
)
# shellcheck disable=SC2034
declare -A T_ru=(
  [installed_title]="Медиасервер уже установлен в этой папке" [d_repair]="Переустановить конфиг и перезапустить стек"
  [d_delete]="Остановить и удалить контейнеры + данные" [d_quit]="Выйти без изменений"
  [ask_action]="[R] Ремонт, [D] Удалить, [Q] Выход? " [repairing]="Ремонт существующей установки..."
  [d_update]="Скачать новую версию и обновить"
  [ask_action_upd]="[U] Обновить, [R] Ремонт, [D] Удалить, [Q] Выход? "
  [upd_check]="Проверка обновлений..." [upd_avail]="Доступно обновление: %s (установлено: %s)"
  [upd_git]="Эта папка - git-репозиторий: обновляйтесь через 'git pull'. Пока лишь обновлю Docker-образы."
  [upd_fail]="Не удалось скачать обновление - проверьте интернет и попробуйте позже."
  [upd_downloading]="Скачивание Torlamp %s..." [upd_done]="Файлы обновлены до %s - перезапуск инсталлятора..."
  [pulling]="Загрузка свежих Docker-образов..."
  [del_confirm]="Это удалит контейнеры, тома И данные (jackett_config, torrserver_data, warp, .env). Введите 'delete' для подтверждения: "
  [del_cancel]="Отменено - ничего не удалено." [removing]="Удаление медиасервера..."
  [removed]="Удалены контейнеры, тома и данные. Запустите install.sh снова для установки."
  [cl_title]="Пробел = переключить, Enter = подтвердить.\nЯдро (TorrServer + Jackett) ставится всегда."
  [warp_item]="Скрыть IP для P2P (Cloudflare WARP)" [ask_warp]="Скрыть ваш IP для P2P через Cloudflare WARP? [y/N] "
  [solverr_item]="FlareSolverr (обход Cloudflare; ~0.5 ГБ RAM)"
  [ask_solverr]="Включить FlareSolverr (обход Cloudflare для защищённых трекеров; ~0.5 ГБ RAM)? [Y/n] "
  [warp_gen]="Генерация бесплатного профиля Cloudflare WARP..." [warp_ok]="Профиль WARP сгенерирован."
  [warp_parsefail]="Не удалось разобрать профиль WARP - впишите WARP_PRIVATE_KEY в .env вручную."
  [warp_genfail]="Не удалось сгенерировать профиль WARP - ключи WARP можно вписать в .env позже."
  [writing]="Запись .env..." [env_ready]=".env готов" [starting]="Запуск контейнеров (%s)..."
  [waiting]="Ожидание Jackett..." [conf_jackett]="Настройка Jackett..."
  [api_ok]="API-ключ считан автоматически; CORS + FlareSolverr подключены."
  [api_fail]="Пока не удалось считать API-ключ Jackett - откройте http://localhost:9117 и запустите снова."
  [tuning]="Оптимизация TorrServer..." [torr_unreach]="TorrServer пока недоступен - запустите позже для настройки."
  [opening_jackett]="Открываем Jackett в браузере для добавления индексаторов..."
  [finished]="Готово." [repaired]="Отремонтировано." [point]="Укажите в Lampa адрес сервера:"
  [apilabel]="API-ключ" [paste]="(вставьте в Lampa -> Парсер/Jackett)"
  [ipon]="Скрытие IP: ВКЛ - проверка: docker exec warp wget -qO- https://api.ipify.org"
  [reminder]="Напоминание: для доступа из интернета пробросьте TCP+UDP порт %s на роутере."
  [bad_port]="TORRSERVER_PEER_PORT=%s в .env - не порт, использую 42116."
  [jk_nopass]="Панель Jackett без пароля: её может открыть любой в вашей сети. Задайте его внизу страницы Jackett (Admin password)."
  [lang_prompt]="Язык: [1] English  [2] Українська  [3] Русский"
  [tagline]="Топливо для вашей Lampa — лёгкий локальный медиасервер" [ip_select]="Выберите IP-адрес для Lampa:"
  [saved_info]="Адреса, ключи и инструкция сохранены в файл: lampa_settings.txt"
  [tc_item]="Транскодер: 4K/HDR -> 1080p для слабых ТВ (GPU/CPU)"
  [ask_tc]="Включить транскодер (4K/HDR -> 1080p на лету для слабых ТВ / Android-приставок)? [y/N] "
  [tc_build]="Сборка образа транскодера (впервые - несколько минут)..."
  [tc_gpu]="Транскодер: найден NVIDIA GPU - кодирование на NVENC."
  [tc_nogpu]="Транскодер: NVIDIA GPU в Docker нет - кодирование на CPU (для 1080p ок, для 4K медленно)."
  [tc_port]="Порт %s занят - транскодер будет на %s." [tc_label]="Транскодер"
  [tc_hint]="(только на слабом ТВ: Lampa -> TorrServer -> дополнительная ссылка = этот адрес, 'Использовать ссылку' = 'Дополнительная', затем включите 'Транскодирование')"
)
t() { local k="$1"; local -n tbl="T_$L"; printf '%s' "${tbl[$k]:-${T_en[$k]}}"; }

# --- Preflight --------------------------------------------------------------
have docker  || die "Docker not found. Install Docker first: https://docs.docker.com/engine/install/"
have curl    || die "curl not found - install it (e.g. apt install curl)."
have python3 || die "python3 not found - install it (e.g. apt install python3)."
if docker compose version >/dev/null 2>&1; then DC=(docker compose)
elif have docker-compose; then DC=(docker-compose)
else die "Docker Compose not found: https://docs.docker.com/compose/install/"; fi
docker info >/dev/null 2>&1 || die "Docker is installed but the daemon isn't running. Start Docker and retry."

NONINTERACTIVE="${NONINTERACTIVE:-0}"
USE_WHIPTAIL=0
if [ "$NONINTERACTIVE" != "1" ] && have whiptail; then USE_WHIPTAIL=1; fi

# --- Language ---------------------------------------------------------------
case "${LANG_CHOICE:-${LANG:-}}" in uk*|*UA*) L=uk;; ru*|*RU*) L=ru;; *) L=en;; esac
# Explicit LANG_CHOICE (e.g. the post-update restart) skips the prompt.
if [ "$NONINTERACTIVE" != "1" ] && [ -z "${LANG_CHOICE:-}" ]; then
  if [ "$USE_WHIPTAIL" = 1 ]; then
    L=$(whiptail --title "Torlamp" --menu "Language / Мова / Язык" 12 50 3 \
      en "English" uk "Українська" ru "Русский" 3>&1 1>&2 2>&3) || L=en
  else
    printf '%s (default %s): ' "$(t lang_prompt)" "$L"; read -r a
    case "$a" in 1) L=en;; 2) L=uk;; 3) L=ru;; esac
  fi
fi

# --- Banner -----------------------------------------------------------------
if [ "$NONINTERACTIVE" != "1" ]; then
  printf '\n%s  ┌─┐ T O R L A M P%s\n' "$C_CYAN" "$C_OFF"
  printf '%s  │▓│%s %s%s%s\n\n' "$C_CYAN" "$C_OFF" "$C_DIM" "$(t tagline)" "$C_OFF"
fi

WANT_WARP="${WANT_WARP:-0}"
# FlareSolverr choice: empty = not decided yet (prompt / .env / default 1).
WANT_SOLVERR="${WANT_SOLVERR:-}"
# Transcoder choice: empty = not decided yet (prompt / .env / default 0).
WANT_TRANSCODER="${WANT_TRANSCODER:-}"

get_env() { [ -f .env ] && grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true; }
# Same, but only a whole number (quotes / CR stripped); empty otherwise.
get_env_num() {
  local v; v=$(get_env "$1" | tr -d "\"' \r")
  if [[ "$v" =~ ^[0-9]+$ ]]; then printf '%s' "$v"; fi
}

# Generate a free Cloudflare WARP profile with wgcf (pinned version, per-arch
# SHA256-verified download). Sets WARP_KEY / WARP_ADDR.
# Returns: 0 = ok, 1 = download/registration failed, 2 = could not parse.
gen_warp_profile() {
  local script profile parsed
  # Runs inside an alpine container native to the host arch, so `uname -m`
  # picks the right wgcf binary (amd64 PC, arm64/armv7 Raspberry Pi & NAS).
  script='set -e
apk add --no-cache curl >/dev/null 2>&1
case "$(uname -m)" in
  x86_64)        a=amd64; h=69147e1a517c66129edd8ac8cb60484d6c9515178d7b4a2f95e3c925f225572a;;
  aarch64|arm64) a=arm64; h=b9bdbdeaa3f9f4ba741ba55b8bd94c24f7166c27668eb7e8192ccf9746961182;;
  armv7l|armhf)  a=armv7; h=207a932daba270dce9a604cda69554e08a25626a1f0b2ab4c00fc841a70b5667;;
  *) echo "unsupported arch: $(uname -m)" >&2; exit 1;;
esac
curl -fsSL -o /wgcf "https://github.com/ViRb3/wgcf/releases/download/v2.2.31/wgcf_2.2.31_linux_${a}"
echo "$h  /wgcf" | sha256sum -c - >/dev/null
chmod +x /wgcf
cd /tmp
/wgcf register --accept-tos >/dev/null 2>&1
/wgcf generate >/dev/null 2>&1
cat wgcf-profile.conf'
  profile=$(docker run --rm alpine sh -c "$script" 2>/dev/null) || return 1
  parsed=$(printf '%s\n' "$profile" | "${HELPER[@]}" parse-wgcf) || return 2
  { read -r WARP_KEY; read -r WARP_ADDR; } <<< "$parsed" || true
}

# Best-effort release check; sets LATEST_TAG ("" = up-to-date or unreachable).
check_update() {
  LATEST_TAG=""
  [ "${TORLAMP_SKIP_UPDATE_CHECK:-0}" = "1" ] && return 0
  LATEST_TAG=$("${HELPER[@]}" check-update --repo "$TORLAMP_REPO" \
    --current "$LOCAL_VERSION" 2>/dev/null) || LATEST_TAG=""
  return 0
}

# Download the latest release and replace the stack files with it.
# Data (.env, jackett_config/, torrserver_data/, warp/) is NOT in the release
# archive, so copying over never touches it. On success this function execs
# the freshly downloaded installer (repair + image pull) and never returns;
# every failure path returns 0 so the caller can fall back to plain repair.
do_update() {
  local m tmp src dest newpin
  if [ -d "$ROOT_DIR/.git" ] || [ -d "$SCRIPT_DIR/.git" ]; then
    warn "$(t upd_git)"; return 0
  fi
  if [ -z "$LATEST_TAG" ]; then warn "$(t upd_fail)"; return 0; fi
  m="$(t upd_downloading)"; say "${m/\%s/$LATEST_TAG}"
  tmp=$(mktemp -d)
  if ! curl -fsSL "https://github.com/${TORLAMP_REPO}/archive/refs/tags/${LATEST_TAG}.tar.gz" \
      | tar -xz -C "$tmp"; then
    rm -rf "$tmp"; warn "$(t upd_fail)"; return 0
  fi
  src=$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -n1)
  if [ -z "$src" ] || [ ! -d "$src/media-server" ]; then
    rm -rf "$tmp"; warn "$(t upd_fail)"; return 0
  fi
  if [ -f "$ROOT_DIR/install.sh" ] || [ -f "$ROOT_DIR/install.bat" ] || [ -f "$ROOT_DIR/VERSION" ]; then
    cp -a "$src/." "$ROOT_DIR/"          # normal bundle layout
    dest="$ROOT_DIR"
  else
    cp -a "$src/media-server/." "$SCRIPT_DIR/"   # media-server/ copied standalone
    if [ -f "$src/VERSION" ]; then cp -a "$src/VERSION" "$SCRIPT_DIR/VERSION"; fi
    dest="$SCRIPT_DIR"
  fi
  rm -rf "$tmp"
  # Releases older than the update system ship no VERSION file — stamp the tag
  # we just installed so the check doesn't re-offer the same release forever.
  if [ ! -f "$dest/VERSION" ]; then printf '%s\n' "${LATEST_TAG#v}" > "$dest/VERSION"; fi
  # Keep the TorrServer image pin in .env in sync with the shipped default —
  # it's our crash-bug pin, not a user preference.
  newpin=$(grep -E '^TORRSERVER_VERSION=' "$SCRIPT_DIR/.env.example" 2>/dev/null | cut -d= -f2-) || newpin=""
  if [ -n "$newpin" ] && [ -f .env ]; then
    "${HELPER[@]}" render-env .env .env --set "TORRSERVER_VERSION=${newpin}"
  fi
  m="$(t upd_done)"; ok "${m/\%s/$LATEST_TAG}"
  # install.sh on disk was just replaced; exec starts a NEW bash that parses
  # the new file from scratch, so the old process never reads the stale file.
  exec env ACTION=repair PULL_IMAGES=1 NONINTERACTIVE="$NONINTERACTIVE" \
    LANG_CHOICE="$L" bash "$SCRIPT_DIR/install.sh"
}

is_installed() {
  [ -f .env ] && return 0
  docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qE '^(torrserver|jackett|flaresolverr|warp|autoheal|transcoder)$' && return 0
  return 1
}

do_delete() {
  if [ "$NONINTERACTIVE" = "1" ]; then
    [ "${FORCE:-0}" = "1" ] || die "Refusing to DELETE without FORCE=1 in non-interactive mode."
  else
    read -r -p "$(t del_confirm)" ans
    [ "$ans" = "delete" ] || { say "$(t del_cancel)"; exit 0; }
  fi
  say "$(t removing)"
  for f in docker-compose.warp.yml docker-compose.yml; do
    "${DC[@]}" --profile flaresolverr --profile transcoder -f "$f" down -v --remove-orphans >/dev/null 2>&1 || true
  done
  rm -rf jackett_config torrserver_data warp .env lampa_settings.txt ../lampa_settings.txt
  ok "$(t removed)"
}

# --- Existing installation? offer UPDATE / REPAIR / DELETE / QUIT -----------
MODE=install
LATEST_TAG=""
if is_installed; then
  act="${ACTION:-}"
  # Best-effort version check: before the interactive menu, or when the user
  # explicitly asked for ACTION=update. NONINTERACTIVE repair (CI) skips it.
  if { [ -z "$act" ] && [ "$NONINTERACTIVE" != "1" ]; } || [ "${act,,}" = "update" ]; then
    say "$(t upd_check)"; check_update
  fi
  if [ -z "$act" ]; then
    if [ "$NONINTERACTIVE" = "1" ]; then act=repair
    elif [ "$USE_WHIPTAIL" = "1" ]; then
      if [ -n "$LATEST_TAG" ]; then
        m="$(t upd_avail)"; m="${m/\%s/$LATEST_TAG}"; m="${m/\%s/$LOCAL_VERSION}"
        act=$(whiptail --title "Torlamp" --menu "$(t installed_title)"$'\n'"$m" 16 68 4 \
          UPDATE "$(t d_update)" REPAIR "$(t d_repair)" \
          DELETE "$(t d_delete)" QUIT "$(t d_quit)" 3>&1 1>&2 2>&3) || act=QUIT
      else
        act=$(whiptail --title "Torlamp" --menu "$(t installed_title)" 14 64 3 \
          REPAIR "$(t d_repair)" DELETE "$(t d_delete)" QUIT "$(t d_quit)" 3>&1 1>&2 2>&3) || act=QUIT
      fi
    else
      say "$(t installed_title)"
      if [ -n "$LATEST_TAG" ]; then
        m="$(t upd_avail)"; m="${m/\%s/$LATEST_TAG}"; m="${m/\%s/$LOCAL_VERSION}"
        say "$m"; read -r -p "$(t ask_action_upd)" a
        case "${a,,}" in u*|о*) act=UPDATE;; r*) act=REPAIR;; d*) act=DELETE;; *) act=QUIT;; esac
      else
        read -r -p "$(t ask_action)" a
        case "${a,,}" in r*) act=REPAIR;; d*) act=DELETE;; *) act=QUIT;; esac
      fi
    fi
  fi
  if [ "${act,,}" = "update" ]; then
    do_update        # execs the new installer on success and never returns
    PULL_IMAGES=1    # fell back (git checkout / download failed): refresh images
    act=repair
  fi
  case "${act,,}" in
    quit)   exit 0 ;;
    delete) do_delete; exit 0 ;;
    repair) MODE=repair; say "$(t repairing)"
            WARP_KEY_SET=0
            warp_key=$(get_env WARP_PRIVATE_KEY)
            if [ -n "$warp_key" ]; then
              WANT_WARP=1; WARP_KEY_SET=1
              # Installers before v1.2 cut the key's final "=" off; put it back.
              if [ "${#warp_key}" -eq 43 ]; then
                "${HELPER[@]}" render-env .env .env --set "WARP_PRIVATE_KEY=${warp_key}="
              fi
            elif docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx warp; then WANT_WARP=1; fi
            # Keep the recorded FlareSolverr choice; old installs (no key
            # in .env) always had it, so default to on.
            if [ -z "$WANT_SOLVERR" ]; then
              WANT_SOLVERR=$(get_env ENABLE_FLARESOLVERR)
            fi
            if [ -z "$WANT_TRANSCODER" ]; then
              WANT_TRANSCODER=$(get_env ENABLE_TRANSCODER)
              docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx transcoder && WANT_TRANSCODER=1
            fi
            [ -f .env ] || cp .env.example .env ;;
    *)      MODE=repair ;;
  esac
  # If we want WARP but the key is missing — generate it now (same as fresh install)
  if [ "$WANT_WARP" -eq 1 ] && [ "${WARP_KEY_SET:-0}" -eq 0 ]; then
    say "$(t warp_gen)"
    if gen_warp_profile; then
      "${HELPER[@]}" render-env .env .env \
        --set "WARP_PRIVATE_KEY=${WARP_KEY}" --set "WARP_ADDRESS_V4=${WARP_ADDR:-172.16.0.2/32}"
      ok "$(t warp_ok)"
    else
      case $? in
        2) warn "$(t warp_parsefail)" ;;
        *) warn "$(t warp_genfail)" ;;
      esac
    fi
  fi
fi

# --- Fresh install: choose IP hiding ----------------------------------------
if [ "$MODE" = install ]; then
  if [ "$NONINTERACTIVE" = "1" ]; then
    :
  elif [ "$USE_WHIPTAIL" -eq 1 ]; then
    chosen=$(whiptail --title "Torlamp" --checklist "$(t cl_title)" 15 70 3 \
      solverr "$(t solverr_item)" ON \
      warp "$(t warp_item)" OFF \
      transcoder "$(t tc_item)" OFF 3>&1 1>&2 2>&3) || die "Cancelled."
    WANT_SOLVERR=0; WANT_TRANSCODER=0
    [[ "$chosen" == *solverr* ]] && WANT_SOLVERR=1
    [[ "$chosen" == *warp* ]] && WANT_WARP=1
    [[ "$chosen" == *transcoder* ]] && WANT_TRANSCODER=1
  else
    read -r -p "$(t ask_solverr)" a
    case "${a,,}" in n*|н*) WANT_SOLVERR=0;; *) WANT_SOLVERR=1;; esac
    read -r -p "$(t ask_warp)" a; [[ "${a,,}" == y* ]] && WANT_WARP=1
    read -r -p "$(t ask_tc)" a
    case "${a,,}" in y*|т*|д*) WANT_TRANSCODER=1;; *) WANT_TRANSCODER=0;; esac
  fi

  # WARP profile
  WARP_KEY="${WARP_PRIVATE_KEY:-}"; WARP_ADDR="${WARP_ADDRESS_V4:-172.16.0.2/32}"
  if [ "$WANT_WARP" -eq 1 ] && [ -z "$WARP_KEY" ]; then
    say "$(t warp_gen)"
    if gen_warp_profile; then
      ok "$(t warp_ok)"
    else
      case $? in
        2) warn "$(t warp_parsefail)" ;;
        *) warn "$(t warp_genfail)" ;;
      esac
    fi
  fi

  say "$(t writing)"
  env_src=".env"; [ -f .env ] || env_src=".env.example"
  "${HELPER[@]}" render-env "$env_src" .env \
    --set "WARP_PRIVATE_KEY=${WARP_KEY}" --set "WARP_ADDRESS_V4=${WARP_ADDR:-172.16.0.2/32}"
  ok "$(t env_ready)"
fi

# Persist the FlareSolverr choice (default: on) so repair re-runs keep it,
# and keep secrets in .env readable by the owner only.
[ -n "$WANT_SOLVERR" ] || WANT_SOLVERR=1
[ -n "$WANT_TRANSCODER" ] || WANT_TRANSCODER=0
[ -f .env ] || cp .env.example .env
"${HELPER[@]}" render-env .env .env --set "ENABLE_FLARESOLVERR=${WANT_SOLVERR}" \
  --set "ENABLE_TRANSCODER=${WANT_TRANSCODER}"
chmod 600 .env 2>/dev/null || true

# docker-compose publishes this port and TorrServer listens on it, so an
# unusable value (0 used to mean "random") has to be replaced first.
PEER_PORT=$(get_env_num TORRSERVER_PEER_PORT)
if [ -z "$PEER_PORT" ] || [ "$PEER_PORT" -lt 1 ] || [ "$PEER_PORT" -gt 65535 ]; then
  peer_raw=$(get_env TORRSERVER_PEER_PORT)
  if [ -n "$peer_raw" ]; then m="$(t bad_port)"; warn "${m/\%s/$peer_raw}"; fi
  PEER_PORT=42116
  "${HELPER[@]}" render-env .env .env --set "TORRSERVER_PEER_PORT=${PEER_PORT}"
fi

# --- Bring up the stack -----------------------------------------------------
[ "$WANT_WARP" -eq 1 ] && COMPOSE_FILE="docker-compose.warp.yml"
FILE_ARGS=(-f "$COMPOSE_FILE")
PROFILE_ARGS=()
if [ "$WANT_SOLVERR" = "1" ]; then
  PROFILE_ARGS=(--profile flaresolverr)
else
  # Choice switched to off — drop a container left from an earlier install.
  docker rm -f flaresolverr >/dev/null 2>&1 || true
fi
# First free TCP port from $1 (a port our own transcoder holds counts as free).
free_port() {
  local p own
  own=$(docker port transcoder 2>/dev/null | awk -F: '{print $NF}' | sort -u)
  for p in $(seq "$1" $(( $1 + 19 ))); do
    if printf '%s\n' "$own" | grep -qx "$p"; then echo "$p"; return; fi
    if python3 -c "import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', int(sys.argv[1])))" "$p" 2>/dev/null; then
      echo "$p"; return
    fi
  done
  echo "$1"
}
TC_PORT=""
if [ "$WANT_TRANSCODER" = "1" ]; then
  PROFILE_ARGS+=(--profile transcoder)
  want_port=$(get_env TRANSCODER_PORT); [[ "$want_port" =~ ^[0-9]+$ ]] || want_port=8091
  TC_PORT=$(free_port "$want_port")
  if [ "$TC_PORT" != "$want_port" ]; then
    m="$(t tc_port)"; m="${m/\%s/$want_port}"; warn "${m/\%s/$TC_PORT}"
  fi
  "${HELPER[@]}" render-env .env .env --set "TRANSCODER_PORT=${TC_PORT}"
  # Build first so the GPU check can run inside the real image.
  say "$(t tc_build)"
  "${DC[@]}" "${PROFILE_ARGS[@]}" "${FILE_ARGS[@]}" build transcoder
  if docker run --rm --gpus 'all,"capabilities=compute,video,utility"' \
      --entrypoint nvidia-smi torlamp-transcoder:local -L >/dev/null 2>&1; then
    FILE_ARGS+=(-f docker-compose.gpu.yml)
    "${HELPER[@]}" render-env .env .env --set "TRANSCODER_GPU=1"
    ok "$(t tc_gpu)"
  else
    "${HELPER[@]}" render-env .env .env --set "TRANSCODER_GPU=0"
    warn "$(t tc_nogpu)"
  fi
else
  # Choice switched to off — drop a container left from an earlier install.
  docker rm -f transcoder >/dev/null 2>&1 || true
fi
# linuxserver/jackett writes its config as PUID:PGID. Match the current user so
# this script can rewrite ServerConfig.json afterward (enable CORS, read key).
export PUID="${PUID:-$(id -u)}" PGID="${PGID:-$(id -g)}"
# After an update: refresh images (new pinned tags + :latest ones). Soft —
# offline pull just keeps the current images.
if [ "${PULL_IMAGES:-0}" = "1" ]; then
  say "$(t pulling)"
  "${DC[@]}" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} "${FILE_ARGS[@]}" pull --ignore-buildable || true
fi
start_msg="$(t starting)"; say "${start_msg/\%s/$COMPOSE_FILE}"
"${DC[@]}" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} "${FILE_ARGS[@]}" up -d

# --- Wait for Jackett, read API key, enable CORS, link FlareSolverr ---------
say "$(t waiting)"
for _ in $(seq 1 30); do curl -fsS -o /dev/null "http://127.0.0.1:9117" && break; sleep 2; done
CFG="jackett_config/Jackett/ServerConfig.json"
for _ in $(seq 1 15); do [ -f "$CFG" ] && break; sleep 2; done

say "$(t conf_jackett)"
FS_URL=$(get_env JACKETT_FLARESOLVERR_URL)
FS_URL="${FS_URL:-http://flaresolverr:8191}"
# FlareSolverr disabled -> clear the link so Jackett doesn't wait on it.
[ "$WANT_SOLVERR" = "1" ] || FS_URL=""
PATCH_ARGS=()
if [ "$(get_env JACKETT_DOCKER_LINKS)" = "0" ]; then PATCH_ARGS=(--no-docker-links); fi
APIKEY=$("${HELPER[@]}" patch-jackett "$CFG" "$FS_URL" \
  ${PATCH_ARGS[@]+"${PATCH_ARGS[@]}"}) || APIKEY=""
if [ -n "$APIKEY" ]; then
  ok "$(t api_ok)"
  "${HELPER[@]}" render-env .env .env --set "JACKETT_APIKEY=$APIKEY"
  "${DC[@]}" -f "$COMPOSE_FILE" restart jackett >/dev/null 2>&1 || true
  # Jackett needs a few seconds to serve again after a restart — wait so we
  # don't hand back control (or add indexers) while it's still coming up.
  for _ in $(seq 1 30); do curl -fsS -o /dev/null "http://127.0.0.1:9117" && break; sleep 2; done
else
  warn "$(t api_fail)"
fi

# --- Tune TorrServer --------------------------------------------------------
say "$(t tuning)"
TUNE_ARGS=(--peer-port "$PEER_PORT")
for pair in conn-limit:TORRSERVER_CONN_LIMIT preload:TORRSERVER_PRELOAD \
    disconnect-timeout:TORRSERVER_DISCONNECT_TIMEOUT; do
  v=$(get_env_num "${pair#*:}")
  if [ -n "$v" ]; then TUNE_ARGS+=("--${pair%%:*}" "$v"); fi
done
CACHE_ENV=$(get_env_num TORRSERVER_CACHE_SIZE)
if [ -n "$CACHE_ENV" ]; then
  TUNE_ARGS+=(--cache-size "$CACHE_ENV")           # explicit .env value wins
else
  # Auto cache: helper picks RAM/4 clamped to 256 MiB..2 GiB (RPi-safe).
  TOTAL_RAM=$(awk '/MemTotal/{print $2*1024; exit}' /proc/meminfo 2>/dev/null || true)
  [ -n "${TOTAL_RAM:-}" ] || TOTAL_RAM=$(sysctl -n hw.memsize 2>/dev/null || true)
  [ -n "${TOTAL_RAM:-}" ] && TUNE_ARGS+=(--total-ram "$TOTAL_RAM")
fi
"${HELPER[@]}" tune-torrserver "http://127.0.0.1:8090" \
  "${TUNE_ARGS[@]}" || warn "$(t torr_unreach)"

# --- Open Jackett to add search indexers ------------------------------------
if [ "$NONINTERACTIVE" != "1" ] && [ -n "$APIKEY" ]; then
  say "$(t opening_jackett)"
  if have xdg-open; then xdg-open "http://localhost:9117" >/dev/null 2>&1 || true
  elif have open; then open "http://localhost:9117" >/dev/null 2>&1 || true
  fi
fi

# --- Summary ----------------------------------------------------------------
LAN_IPS=()
if have ip; then
  while read -r line; do
    ip_addr=$(echo "$line" | awk '{print $4}' | cut -d/ -f1)
    if [ -n "$ip_addr" ] && [ "$ip_addr" != "127.0.0.1" ]; then
      LAN_IPS+=("$ip_addr")
    fi
  done < <(ip -4 -o addr show scope global 2>/dev/null)
fi
if [ "${#LAN_IPS[@]}" -eq 0 ] && have hostname; then
  for ip_addr in $(hostname -I 2>/dev/null); do
    [ "$ip_addr" != "127.0.0.1" ] && LAN_IPS+=("$ip_addr")
  done
fi

if [ "${#LAN_IPS[@]}" -gt 1 ] && [ "$NONINTERACTIVE" != "1" ]; then
  echo
  say "$(t ip_select)"
  select picked_ip in "${LAN_IPS[@]}"; do
    if [ -n "$picked_ip" ]; then
      LAN_IP="$picked_ip"
      break
    fi
  done
elif [ "${#LAN_IPS[@]}" -ge 1 ]; then
  LAN_IP="${LAN_IPS[0]}"
else
  LAN_IP="<PC-IP>"
fi

echo
say "$([ "$MODE" = repair ] && t repaired || t finished) $(t point)"
printf '  %sTorrServer:%s http://%s:8090\n' "$C_GREEN" "$C_OFF" "$LAN_IP"
printf '  %sJackett   :%s http://%s:9117\n' "$C_GREEN" "$C_OFF" "$LAN_IP"
[ -n "${APIKEY:-}" ] && printf '  %s%s   :%s %s\n%s  %s%s\n' \
  "$C_GREEN" "$(t apilabel)" "$C_OFF" "$APIKEY" "$C_DIM" "$(t paste)" "$C_OFF"
if [ -n "$TC_PORT" ]; then
  printf '  %s%-10s:%s http://%s:%s\n' "$C_GREEN" "$(t tc_label)" "$C_OFF" "$LAN_IP" "$TC_PORT"
  printf '%s  %s%s\n' "$C_DIM" "$(t tc_hint)" "$C_OFF"
fi
if [ "$WANT_WARP" -eq 1 ]; then
  printf '  %s%s%s\n' "$C_GREEN" "$(t ipon)" "$C_OFF"
else   # a port forward is useless behind the WARP tunnel
  m="$(t reminder)"; printf '%s  %s%s\n' "$C_DIM" "${m/\%s/$PEER_PORT}" "$C_OFF"
fi
if [ -n "${APIKEY:-}" ] && ! grep -qE '"AdminPassword": *"[^"]' "$CFG" 2>/dev/null; then
  warn "$(t jk_nopass)"
fi

cat <<EOF > "$SCRIPT_DIR/lampa_settings.txt"
==================================================
  TORLAMP — MEDIA SERVER ACCESS INFO
==================================================
Date / Дата : $(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date)

TorrServer URL : http://${LAN_IP}:8090
Jackett URL    : http://${LAN_IP}:9117
Jackett API Key: ${APIKEY:-}

Lampa Setup / Налаштування в Lampa:
1. Lampa -> Настройки -> Парсер (або Jackett) -> Увімкнути
2. Адрес парсера / Jackett : http://${LAN_IP}:9117
3. API ключ                : ${APIKEY:-}
4. Lampa -> Настройки -> Торренты -> TorrServer
5. Адрес TorrServer        : http://${LAN_IP}:8090
==================================================
EOF
if [ -n "$TC_PORT" ]; then
  cat <<EOF >> "$SCRIPT_DIR/lampa_settings.txt"

Transcoder (4K/HDR -> 1080p) : http://${LAN_IP}:${TC_PORT}
Only on the weak TV / stick — Тільки на слабкому ТВ / приставці:
1. Lampa -> Настройки -> TorrServer -> Додаткове посилання : http://${LAN_IP}:${TC_PORT}
2. "Використовувати посилання" = "Додаткове посилання" / "Use link" = "Additional link"
3. Увімкнути "Перекодування" / "Transcoding"
Phones / PC keep http://${LAN_IP}:8090 — Телефони / ПК лишаються на :8090
==================================================
EOF
fi
cp "$SCRIPT_DIR/lampa_settings.txt" "$SCRIPT_DIR/../lampa_settings.txt" 2>/dev/null || true
# The file holds the API key — owner-only, like .env.
chmod 600 "$SCRIPT_DIR/lampa_settings.txt" "$SCRIPT_DIR/../lampa_settings.txt" 2>/dev/null || true
printf '%s  %s%s\n' "$C_DIM" "$(t saved_info)" "$C_OFF"
