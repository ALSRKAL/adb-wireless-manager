#!/usr/bin/env bash
# ==============================================================================
#  ADB Wireless Manager - POSIX CLI
#  Commands: connect / reconnect / pair / watch / list / disconnect / doctor /
#            screen-off / screen-on / input / desktop / links
#  Prefers Android 11+ wireless debugging over mDNS and falls back to classic
#  tcpip only when that is unavailable, because tcpip restarts adbd and
#  switches the phone's Wireless-debugging toggle off.
#  Requires: bash 4+, adb.  Optional: scrcpy, ss|netstat, ping
#  Repo    : https://github.com/ALSRKAL/adb-wireless-manager
# ==============================================================================
set -uo pipefail
IFS=$'\n\t'

readonly VERSION="15.3.2"
readonly SCRIPT_NAME="${0##*/}"
# absolute path, so a detached failover supervisor can re-run this script
_SP_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)
readonly SCRIPT_PATH="${_SP_DIR:-.}/${BASH_SOURCE[0]##*/}"
unset _SP_DIR

# ------------------------------------------------------------------------------
# 1) CENTRAL CONFIG  (single source of truth - override via config file or env)
#    Config file: ~/.config/adbconnect/config   (plain KEY=VALUE bash)
# ------------------------------------------------------------------------------
readonly XDG_CONF="${XDG_CONFIG_HOME:-$HOME/.config}/adbconnect"
readonly XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}/adbconnect"
_AWM_PT="$HOME/.local/share/awm/platform-tools"
[[ -d "$_AWM_PT" ]] && export PATH="$_AWM_PT:$PATH"
unset _AWM_PT
readonly CONFIG_FILE="$XDG_CONF/config"
readonly SETTINGS_FILE="$XDG_CONF/settings.json"
readonly CACHE_FILE="$XDG_DATA/devices.tsv"
readonly SUSPENDED_FILE="$XDG_DATA/suspended.tsv"
_LOCK_FILE="/tmp/adbconnect.$(id -u).lock"
readonly LOCK_FILE="$_LOCK_FILE"
readonly LOCK_WAIT=45        # seconds a manual command waits for a watch pass

START_PORT="${ADBC_START_PORT:-5555}"          # first port to try
MAX_RETRIES="${ADBC_MAX_RETRIES:-3}"           # connect attempts per IP
CONNECT_TIMEOUT="${ADBC_CONNECT_TIMEOUT:-6}"   # seconds per adb connect
SHELL_TIMEOUT="${ADBC_SHELL_TIMEOUT:-4}"       # seconds per adb shell probe
TCPIP_SETTLE="${ADBC_TCPIP_SETTLE:-3}"         # sleep after `adb tcpip`
MDNS_WAIT="${ADBC_MDNS_WAIT:-20}"              # seconds to await an mDNS advert
WIRELESS_SDK=30                                # Android 11: adb_wifi_enabled
AUTO_SCRCPY="${ADBC_AUTO_SCRCPY:-true}"        # launch scrcpy on success
LOW_LATENCY="${ADBC_LOW_LATENCY:-true}"        # smallest practical mirror delay
HID_MODE="${ADBC_HID_MODE:-false}"             # keyboard as a real HID device (UHID)
SCRCPY_ARGS="${ADBC_SCRCPY_ARGS:-}"            # extra scrcpy flags
TRANSPORT="${ADBC_TRANSPORT:-auto}"            # video link: auto | usb | wifi
FAILOVER="${ADBC_FAILOVER:-true}"              # USB video moves to Wi-Fi on unplug
DESKTOP_SIZE="${ADBC_DESKTOP_SIZE:-1920x1080}" # virtual display WxH
DESKTOP_DPI="${ADBC_DESKTOP_DPI:-160}"         # virtual display density
DEX_PROFILE="${ADBC_DEX_PROFILE:-true}"        # DeX-style mouse/IME/app handling
CAPTURE_DEVICE="${ADBC_CAPTURE_DEVICE:-auto}"  # HDMI capture card (/dev/videoN)
CAPTURE_SIZE="${ADBC_CAPTURE_SIZE:-1920x1080}" # capture resolution
CAPTURE_FPS="${ADBC_CAPTURE_FPS:-60}"          # capture frame rate
readonly HDMI_TITLE="AWM DeX HDMI"
WATCH_INTERVAL="${ADBC_WATCH_INTERVAL:-20}"    # --watch poll seconds
PREFER_IFACES="${ADBC_PREFER_IFACES:-wlan,wifi,eth,ap}"
LOG_FILE="${ADBC_LOG_FILE:-/tmp/adbconnect.log}"
LOG_MAX_KB="${ADBC_LOG_MAX_KB:-512}"
LANG_CODE="${ADBC_LANG:-auto}"                 # ar | en | auto
VERBOSE=false
QUIET=false
NOTIFY=false                                # --notify: desktop notifications
LINK_USB=""; LINK_WIFI=""; LINK_PICK=""     # filled by resolve_links
SCRCPY_ARGV=()                              # filled by build_scrcpy_argv
HDMI_ARGV=()                                # filled by hdmi_viewer_argv

# shellcheck source=/dev/null
[[ -r "$CONFIG_FILE" ]] && source "$CONFIG_FILE"

# overlay: unified GUI settings (settings.json) win over KEY=VALUE config
load_json_settings() {
    command -v python3 >/dev/null 2>&1 || return 0
    [[ -r "$SETTINGS_FILE" ]] || return 0
    local out
    out=$(python3 - "$SETTINGS_FILE" <<'PY' 2>/dev/null
import json, shlex, sys
mapping = {"watch_interval_sec": "WATCH_INTERVAL",
           "start_port": "START_PORT",
           "max_retries": "MAX_RETRIES",
           "connect_timeout_sec": "CONNECT_TIMEOUT",
           "auto_scrcpy": "AUTO_SCRCPY",
           "low_latency": "LOW_LATENCY",
           "hid_mode": "HID_MODE",
           "scrcpy_args": "SCRCPY_ARGS",
           "transport": "TRANSPORT",
           "failover": "FAILOVER",
           "desktop_size": "DESKTOP_SIZE",
           "desktop_dpi": "DESKTOP_DPI",
           "dex_profile": "DEX_PROFILE",
           "capture_device": "CAPTURE_DEVICE",
           "capture_size": "CAPTURE_SIZE",
           "capture_fps": "CAPTURE_FPS"}
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    raise SystemExit
for k, var in mapping.items():
    if k in d:
        v = d[k]
        if isinstance(v, bool):
            v = "true" if v else "false"
        # shell-quoted: a value from the file can never run as code
        print(f"{var}={shlex.quote(str(v))}")
PY
)
    [[ -n "$out" ]] && eval "$out"
}
load_json_settings

# ------------------------------------------------------------------------------
# 2) UI: colors + i18n (translation-first: no raw strings in logic)
# ------------------------------------------------------------------------------
if [[ -t 1 && "${NO_COLOR:-}" == "" ]]; then
    BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[0;31m'; GREEN=$'\033[0;32m'
    YELLOW=$'\033[1;33m'; BLUE=$'\033[0;36m'; NC=$'\033[0m'
else
    BOLD=''; DIM=''; RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
fi

if [[ "$LANG_CODE" == "auto" ]]; then
    if [[ "${LANG:-}${LC_ALL:-}" == *ar* ]]; then
        LANG_CODE="ar"
    else
        LANG_CODE="en"
    fi
fi

declare -A T_AR=(
  [banner]="مدير ADB اللاسلكي"
  [need]="أداة مطلوبة غير مثبتة: %s"
  [locked]="عملية أخرى ما زالت تعمل بعد انتظار %s ثانية. أوقف خدمة المراقبة ثم أعد المحاولة: systemctl --user stop adbwatch.service"
  [no_usb]="لا توجد أجهزة USB متصلة (أو أن التخويل مرفوض)."
  [dev]="الجهاز: %s %s"
  [unauth]="غير مصرَّح (unauthorized) - اقبل نافذة التخويل على شاشة الهاتف."
  [offline_usb]="حالة الجهاز غير جاهزة: %s"
  [port]="المنفذ المخصص: %s"
  [tcpip]="تفعيل وضع TCP/IP..."
  [tcpip_fail]="فشل أمر tcpip: %s"
  [no_ip]="لا يوجد عنوان IP على شبكة WiFi. تحقق من اتصال الهاتف."
  [try]="محاولة %s/%s > %s"
  [unreachable]="العنوان %s لا يستجيب للشبكة (ping) - تأكد أن الجهازين على نفس الشبكة."
  [ok]="تم الاتصال والتحقق: %s"
  [zombie]="الاتصال قائم لكن الجهاز لا يستجيب للأوامر - إصلاح..."
  [dev_offline]="الاتصال معلّق في حالة offline - إصلاح..."
  [reset]="تنظيف الاتصال من جهة الحاسب..."
  [wrong_dev]="العنوان %s يخص جهازًا آخر (%s) - تم إلغاء الاتصال."
  [no_serial]="تعذّر التحقق من هوية %s (قراءة السيريال فشلت) - تم إلغاء الاتصال."
  [refused]="لا شيء يستمع على %s - التصحيح اللاسلكي مغلق أو المنفذ تغيّر."
  [no_answer]="لا استجابة من %s خلال المهلة - العنوان غير قابل للوصول."
  [wireless_on]="تفعيل التصحيح اللاسلكي على الجهاز..."
  [await_mdns]="بانتظار إعلان التصحيح اللاسلكي عبر mDNS..."
  [via_mdns]="اتصال عبر التصحيح اللاسلكي: %s"
  [legacy]="لا يوجد تصحيح لاسلكي متاح - استخدام tcpip (سيُعاد تشغيل adbd على الهاتف)."
  [wifi_restored]="تم إرجاع مفتاح التصحيح اللاسلكي إلى وضع التشغيل."
  [wifi_not_restored]="النظام أبقى التصحيح اللاسلكي مغلقًا - فعّله يدويًا من خيارات المطوّر."
  [wireless_denied]="النظام لم يسمح بتفعيل التصحيح اللاسلكي تلقائيًا - فعّله يدويًا من خيارات المطوّر."
  [failed_dev]="فشلت كل المحاولات لهذا الجهاز. راجع السجل: %s"
  [unplug]="يمكنك سحب كابل USB الآن - الاتصال اللاسلكي شغّال."
  [scrcpy_run]="Scrcpy يعمل بالفعل لهذا الجهاز."
  [scrcpy_go]="تشغيل Scrcpy..."
  [screen_off]="إطفاء شاشة %s (تحكم لابتوب فقط)..."
  [screen_already]="الشاشة طافية بالفعل: %s"
  [screen_on_ok]="تم تشغيل شاشة %s"
  [screen_fail]="تعذر تشغيل شاشة %s - تحقق من الاتصال"
  [input_on]="وضع الإدخال فقط: ماوس وكيبورد للجهاز بلا شاشة (%s)"
  [input_on_hint]="Alt أو Super يحرر الماوس، والنقر على نافذة AWM input الصغيرة يعيد التقاطه، وCtrl+Alt+K يوقف وضع الإدخال. داخل الهاتف: Alt الأيسر وزر ويندوز وأزرار الوسائط محجوزة — استخدم Alt الأيمن."
  [input_off]="رجع التحكم للكمبيوتر - أُغلق وضع الإدخال."
  [input_pick]="حدد الجهاز أو أبقِ جهازًا واحدًا متصلًا أو استخدم ADBC_INPUT_TARGET."
  [input_old]="وضع الإدخال فقط يحتاج scrcpy 2.4 أو أحدث."
  [input_otg]="وضع OTG عبر USB: الكيبورد والماوس كجهاز حقيقي (%s)"
  [input_otg_off]="تم إغلاق وضع OTG."
  [via_usb_dual]="الفيديو عبر USB (%s) - الاتصال اللاسلكي %s يبقى قائمًا احتياطًا عند فصل الكابل."
  [via_usb]="الفيديو عبر USB (%s)."
  [via_wifi]="الفيديو عبر الاتصال اللاسلكي (%s)."
  [transport_missing]="النقل المفروض '%s' غير متاح للجهاز %s - تحقق من الكابل أو الاتصال اللاسلكي أو غيّر ADBC_TRANSPORT / --transport."
  [transport_bad]="قيمة نقل غير معروفة '%s' - استخدم auto أو usb أو wifi."
  [failover]="فُصل كابل %s - نقل العرض إلى الاتصال اللاسلكي %s..."
  [failover_none]="فُصل الكابل ولا يوجد اتصال لاسلكي حي (%s) - توقف العرض."
  [links_row]="%s  |  USB: %s  |  لاسلكي: %s  ->  الفيديو: %s (%s)"
  [desktop_on]="شاشة افتراضية %s على %s (شاشة مستقلة، وشاشة الهاتف تبقى كما هي)."
  [desktop_old]="الشاشة الافتراضية تحتاج scrcpy 3.0 أو أحدث."
  [desktop_bad]="مقاس شاشة غير صالح '%s' - استخدم WxH بين 320 و7680 وكثافة DPI بين 72 و640، مثال: 1920x1080/160"
  [desktop_conflict]="الخيار %s في ADBC_SCRCPY_ARGS لا يتوافق مع الشاشة الافتراضية - أزله ثم أعد المحاولة."
  [desktop_run]="الشاشة الافتراضية تعمل بالفعل لهذا الجهاز (%s)."
  [desktop_user]="تُستخدم قيمة --new-display الموجودة في ADBC_SCRCPY_ARGS."
  [desktop_pick]="حدد الجهاز أو أبقِ جهازًا واحدًا متصلًا."
  [desktop_failed]="لم تظهر الشاشة الافتراضية - خطأ scrcpy: %s"
  [upd_check]="التحقق من آخر إصدار على GitHub..."
  [upd_latest]="لديك أحدث إصدار (%s)."
  [upd_done]="تم التحديث من %s إلى %s. أعد تشغيل الأيقونة لتطبيقه عليها."
  [upd_nogit]="هذه النسخة ليست مستنسخة عبر git - نزّل الإصدار الجديد من صفحة الإصدارات على GitHub."
  [upd_dirty]="في النسخة تعديلات محلية - احفظها أو تراجع عنها ثم أعد المحاولة."
  [upd_branch]="النسخة ليست على الفرع main - انتقل إليه ثم أعد المحاولة."
  [upd_fetch]="تعذر الوصول إلى GitHub - تحقق من الإنترنت."
  [upd_diverged]="النسخة المحلية تختلف عن الإصدار - حدّثها يدويًا عبر git."
  [hdmi_card]="بطاقة الالتقاط: %s"
  [hdmi_nocard]="لم يُعثر على بطاقة التقاط HDMI. أجهزة الفيديو الموجودة: %s - وصّل البطاقة، أو حدّدها بـ ADBC_CAPTURE_DEVICE=/dev/videoN"
  [hdmi_viewer_failed]="لم تبدأ صورة بطاقة الالتقاط: %s"
  [hdmi_on]="DeX عبر HDMI يعمل على %s: الصورة في نافذة AWM DeX HDMI. انقر نافذة الإدخال الصغيرة لإرسال الماوس والكيبورد إلى DeX، وAlt يحررهما. شغّل dex-hdmi مجددًا للإيقاف."
  [hdmi_noinput]="الصورة فقط: لا يوجد هاتف متصل عبر adb (أو scrcpy أقدم من 2.4)، فلا ماوس ولا كيبورد ولا صوت من اللابتوب."
  [hdmi_off]="أُغلق DeX عبر HDMI."
  [desktop_noid]="لم تظهر الشاشة الافتراضية في الوقت المحدد - راجع السجل: %s"
  [dex_absent]="لا يعمل DeX على هذه الشاشة: إصدار One UI في هذا الهاتف لا يشغّل DeX على الشاشات الافتراضية (يعمل على One UI 9). شغّل التطبيقات بخيار --start-app."
  [dex_freeform]="DeX جاهز: التطبيقات تفتح في نوافذ قابلة لتغيير الحجم (الشاشة %s)."
  [dex_nofreeform]="تعذر ضبط وضع النوافذ للشاشة %s (نسخة أندرويد هذه قد لا تدعمه) - ستفتح التطبيقات بملء الشاشة."
  [desktop_hint]="على هواتف سامسونج يظهر DeX تلقائيًا: النقر الأيمن = قائمة السياق، وShift+نقر أيمن = رجوع، وإغلاق النافذة ينقل التطبيقات إلى الهاتف."
  [summary]="الخلاصة"
  [none_conn]="لا توجد اتصالات لاسلكية حالياً."
  [cache_empty]="لا توجد أجهزة محفوظة. وصّل الجهاز بـ USB ونفّذ السكربت مرة واحدة."
  [recon]="إعادة اتصال بالمحفوظ: %s (%s)"
  [mdns]="جهاز مقترن ظهر عبر mDNS: %s - جارٍ الاتصال..."
  [already]="متصل مسبقاً: %s"
  [disc]="تم فصل: %s"
  [pair_scan]="جارٍ البحث عن أجهزة الاقتران (mDNS)..."
  [pair_none]="لم يتم العثور على جهاز في وضع الاقتران. الهاتف: إعدادات المطوّر > تصحيح لاسلكي > الإقران برمز."
  [pair_found]="تم العثور على: %s"
  [pair_ask]="أدخل رمز الاقتران المكوّن من 6 أرقام: "
  [pair_ok]="تم الاقتران بنجاح مع %s"
  [pair_fail]="فشل الاقتران. تأكد من الرمز وأن نافذة الاقتران ما زالت مفتوحة."
  [qr_show]="على الهاتف: خيارات المطوّر > التصحيح اللاسلكي > «إقران الجهاز برمز QR»، ثم امسح هذا الرمز:"
  [qr_wait]="بانتظار مسح الرمز (حتى %s ثانية، Ctrl+C للإلغاء)..."
  [qr_timeout]="انتهى الوقت ولم يمسح الهاتف الرمز. أعد تشغيل الأمر لرمز جديد."
  [qr_stale]="الهاتف ما زال على شاشة اقتران قديمة (%s): اضغط «إلغاء» على الهاتف ثم امسح هذا الرمز."
  [qr_no_tool]="لا يمكن رسم رمز QR في الطرفية: ثبّت qrencode (مثلًا: sudo apt install qrencode) أو حزمة بايثون qrcode، أو استخدم: pair"
  [watch]="مراقبة مستمرة كل %s ثانية (Ctrl+C للإيقاف)..."
  [watch_lost]="انقطع %s - إعادة اتصال..."
  [kept_off]="الجهاز %s مفصول بطلبك - أُبقي مفصولًا (أعده بأمر reconnect)."
  [doctor]="تشخيص البيئة"
  [bye]="تم."
)
declare -A T_EN=(
  [banner]="Wireless ADB Manager"
  [need]="Missing required tool: %s"
  [locked]="Another operation is still running after waiting %ss. Stop the watch service and retry: systemctl --user stop adbwatch.service"
  [no_usb]="No USB devices detected (or authorization denied)."
  [dev]="Device: %s %s"
  [unauth]="Unauthorized - accept the RSA prompt on the phone screen."
  [offline_usb]="Device state not ready: %s"
  [port]="Assigned port: %s"
  [tcpip]="Enabling TCP/IP mode..."
  [tcpip_fail]="tcpip command failed: %s"
  [no_ip]="No WiFi IP address found. Check the phone's connection."
  [try]="Attempt %s/%s -> %s"
  [unreachable]="%s is not reachable (ping) - make sure both are on the same LAN."
  [ok]="Connected and verified: %s"
  [zombie]="Linked but the device answers no commands - healing..."
  [dev_offline]="Transport stuck offline - healing..."
  [reset]="Clearing the transport on the host side..."
  [wrong_dev]="%s belongs to a different device (%s) - connection dropped."
  [no_serial]="Could not verify the identity of %s (serial unreadable) - connection dropped."
  [refused]="Nothing is listening on %s - wireless debugging is off or the port changed."
  [no_answer]="No answer from %s within the timeout - the address is unreachable."
  [wireless_on]="Turning wireless debugging on over the cable..."
  [await_mdns]="Waiting for the wireless-debugging mDNS advert..."
  [via_mdns]="Connected through wireless debugging: %s"
  [legacy]="No wireless debugging available - falling back to tcpip (this restarts adbd on the phone)."
  [wifi_restored]="Wireless debugging toggle switched back on."
  [wifi_not_restored]="The system left wireless debugging off - turn it back on in Developer options."
  [wireless_denied]="The system refused to enable wireless debugging - turn it on in Developer options."
  [failed_dev]="All attempts failed for this device. See log: %s"
  [unplug]="You can unplug the USB cable now - the wireless link is live."
  [scrcpy_run]="Scrcpy already running for this device."
  [scrcpy_go]="Launching scrcpy..."
  [screen_off]="Turning screen off for %s (laptop only)..."
  [screen_already]="Screen already off: %s"
  [screen_on_ok]="Screen on: %s"
  [screen_fail]="Could not turn screen on for %s - check the connection"
  [input_on]="Input-only mode: mouse and keyboard on the phone, no screen (%s)"
  [input_on_hint]="Alt or Super frees the mouse; click the small AWM input window to re-capture it; Ctrl+Alt+K stops input mode. On the phone, left Alt/Super and media keys are reserved - use right Alt."
  [input_off]="Control is back on the computer - input mode closed."
  [input_pick]="Name a device, keep exactly one connected, or set ADBC_INPUT_TARGET."
  [input_old]="Input-only mode needs scrcpy 2.4 or newer."
  [input_otg]="OTG mode over USB: real keyboard and mouse device (%s)"
  [input_otg_off]="OTG mode closed."
  [via_usb_dual]="Video over USB (%s) - wireless link %s stays connected as the fallback for when the cable is pulled."
  [via_usb]="Video over USB (%s)."
  [via_wifi]="Video over the wireless link (%s)."
  [transport_missing]="Forced transport '%s' is not available for %s - check the cable or the wireless link, or change ADBC_TRANSPORT / --transport."
  [transport_bad]="Unknown transport '%s' - use auto, usb or wifi."
  [failover]="Cable of %s unplugged - moving the video to the wireless link %s..."
  [failover_none]="Cable unplugged and no live wireless link (%s) - video stopped."
  [links_row]="%s  |  USB: %s  |  Wi-Fi: %s  ->  video: %s (%s)"
  [desktop_on]="Virtual display %s on %s (a separate screen; the phone screen stays as it is)."
  [desktop_old]="The virtual display needs scrcpy 3.0 or newer."
  [desktop_bad]="Invalid display size '%s' - use WxH within 320-7680 and a DPI of 72-640, e.g. 1920x1080/160"
  [desktop_conflict]="%s in ADBC_SCRCPY_ARGS cannot be combined with a virtual display - remove it and retry."
  [desktop_run]="A virtual display is already open for this device (%s)."
  [desktop_user]="Using the --new-display value from ADBC_SCRCPY_ARGS."
  [desktop_pick]="Name a device or keep exactly one connected."
  [desktop_failed]="The virtual display did not appear - scrcpy error: %s"
  [upd_check]="Checking GitHub for the newest release..."
  [upd_latest]="You have the latest version (%s)."
  [upd_done]="Updated from %s to %s. Restart the tray to apply it there."
  [upd_nogit]="This copy is not a git clone - download the new release from the GitHub releases page."
  [upd_dirty]="This copy has local edits - commit or revert them, then retry."
  [upd_branch]="This copy is not on the main branch - switch to it, then retry."
  [upd_fetch]="Could not reach GitHub - check the internet connection."
  [upd_diverged]="This copy has diverged from the release - update it by hand with git."
  [hdmi_card]="Capture card: %s"
  [hdmi_nocard]="No HDMI capture card found. Video devices: %s - plug the card in, or name it with ADBC_CAPTURE_DEVICE=/dev/videoN"
  [hdmi_viewer_failed]="The capture card picture did not start: %s"
  [hdmi_on]="DeX over HDMI is running on %s: the picture is in the AWM DeX HDMI window. Click the small input pad to send mouse and keyboard to DeX; Alt releases them. Run dex-hdmi again to stop."
  [hdmi_noinput]="Picture only: no phone over adb (or scrcpy older than 2.4), so no laptop mouse, keyboard or sound."
  [hdmi_off]="DeX over HDMI closed."
  [desktop_noid]="The virtual display did not show up in time - see the log: %s"
  [dex_absent]="No DeX on this display: this phone's One UI does not start DeX on virtual displays (it works on One UI 9). Start apps with --start-app."
  [dex_freeform]="DeX ready: apps open in resizable windows (display %s)."
  [dex_nofreeform]="Window mode could not be set for display %s (this Android version may lack it) - apps will open full screen."
  [desktop_hint]="On Samsung phones DeX takes over by itself: right click = context menu, Shift+right click = Back, closing the window moves the apps to the phone."
  [summary]="Summary"
  [none_conn]="No wireless connections right now."
  [cache_empty]="No saved devices. Plug in USB and run once."
  [recon]="Reconnecting saved device: %s (%s)"
  [mdns]="Paired device discovered via mDNS: %s - connecting..."
  [already]="Already connected: %s"
  [disc]="Disconnected: %s"
  [pair_scan]="Scanning for pairing devices (mDNS)..."
  [pair_none]="No device in pairing mode. On phone: Developer options -> Wireless debugging -> Pair with code."
  [pair_found]="Found: %s"
  [pair_ask]="Enter the 6-digit pairing code: "
  [pair_ok]="Paired successfully with %s"
  [pair_fail]="Pairing failed. Check the code and keep the pairing dialog open."
  [qr_show]="On the phone: Developer options > Wireless debugging > 'Pair device with QR code', then scan this:"
  [qr_wait]="Waiting for the phone to scan (up to %ss, Ctrl+C to cancel)..."
  [qr_timeout]="Time is up and the phone did not scan the code. Run the command again for a new one."
  [qr_stale]="The phone is still on an old pairing screen (%s): tap Cancel on the phone, then scan this code."
  [qr_no_tool]="Cannot draw a QR code in this terminal: install qrencode (e.g. sudo apt install qrencode) or the Python qrcode package, or use: pair"
  [watch]="Watching every %ss (Ctrl+C to stop)..."
  [watch_lost]="%s dropped - reconnecting..."
  [kept_off]="%s was disconnected by you - kept off (bring it back with reconnect)."
  [doctor]="Environment diagnostics"
  [bye]="Done."
)

t() { # t <key> [printf args...]
    local key="$1"; shift
    local fmt
    if [[ "$LANG_CODE" == "ar" ]]; then fmt="${T_AR[$key]-$key}"; else fmt="${T_EN[$key]-$key}"; fi
    # shellcheck disable=SC2059
    printf "$fmt" "$@"
}

# ------------------------------------------------------------------------------
# 3) LOGGING
# ------------------------------------------------------------------------------
init_log() {
    mkdir -p "$(dirname "$LOG_FILE")" "$XDG_DATA" "$XDG_CONF" 2>/dev/null
    if [[ -f "$LOG_FILE" ]]; then
        local kb=$(( $(wc -c <"$LOG_FILE" 2>/dev/null || echo 0) / 1024 ))
        (( kb > LOG_MAX_KB )) && mv -f "$LOG_FILE" "$LOG_FILE.1"
    fi
    printf '\n===== v%s | %s | %s =====\n' "$VERSION" "$(date '+%F %T')" "$*" >>"$LOG_FILE"
}

log() { # log <INFO|OK|WARN|ERR|DEBUG> <message>
    local lvl="$1"; shift
    local msg="$*" color="$NC" icon="[    ]"
    case "$lvl" in
        INFO)  color="$BLUE";   icon="[INFO]" ;;
        OK)    color="$GREEN";  icon="[ OK ]" ;;
        WARN)  color="$YELLOW"; icon="[WARN]" ;;
        ERR)   color="$RED";    icon="[FAIL]" ;;
        DEBUG) color="$DIM";    icon="[ .. ]" ;;
    esac
    printf '[%s] [%-5s] %s\n' "$(date '+%H:%M:%S')" "$lvl" "$msg" >>"$LOG_FILE"
    # launched from the app menu there is no terminal to read: results and
    # errors go to a desktop notification as well (opt-in, never the watch
    # loop, which would flood the desktop)
    if [[ "$NOTIFY" == true && ( "$lvl" == ERR || "$lvl" == OK ) ]] \
            && have notify-send; then
        notify-send -a "ADB Wireless" \
            -u "$([[ $lvl == ERR ]] && echo critical || echo normal)" \
            "ADB Wireless" "$msg" >/dev/null 2>&1 9>&- &
    fi
    [[ "$lvl" == "DEBUG" && "$VERBOSE" != true ]] && return 0
    [[ "$QUIET" == true && "$lvl" != "ERR" ]] && return 0
    printf '   %s%s %s%s\n' "$color" "$icon" "$msg" "$NC"
}

die() { log ERR "$*"; exit 1; }

# ------------------------------------------------------------------------------
# 4) LOW-LEVEL HELPERS
# ------------------------------------------------------------------------------
have() { command -v "$1" >/dev/null 2>&1; }

# Every adb invocation closes fd 9, the lock descriptor. An adb server that
# gets daemonized while fd 9 is inherited would hold the lock for as long as it
# lives and block every later command with "another operation is running".
run_to() { # run_to <seconds> <cmd...>  (portable timeout)
    local s="$1"; shift
    if   have timeout;  then timeout --foreground "$s" "$@" 9>&-
    elif have gtimeout; then gtimeout --foreground "$s" "$@" 9>&-
    else "$@" 9>&-; fi
}

adbc() { command adb "$@" 9>&-; }

# stdin is closed: `adb shell` forwards stdin to the phone, and inside a
# `while read` loop it would swallow the rest of the list being read.
adbq() { run_to "$SHELL_TIMEOUT" adb "$@" 2>>"$LOG_FILE" </dev/null; }

port_busy() { # host-side only
    local p="$1"
    if   have ss;      then ss -Htuln 2>/dev/null    | grep -qE "[:.]${p}([[:space:]]|$)"
    elif have netstat; then netstat -tuln 2>/dev/null | grep -qE "[:.]${p}([[:space:]]|$)"
    else return 1; fi
}

next_free_port() {
    local p="$1"
    while port_busy "$p" && (( p < 5700 )); do ((p++)); done
    printf '%s' "$p"
}

reachable_host() { # network-level pre-check (avoids long adb hangs)
    local ip="$1"
    have ping || return 0
    run_to 3 ping -c1 -W1 "$ip" >/dev/null 2>&1
}

avahi_to_adb_rows() { # `avahi-browse -rpt` lines -> `adb mdns services` rows
    # Resolved IPv4 records only: an IPv6 link-local address needs a scope
    # id adb does not accept. avahi writes \032 (decimal) for a space.
    awk -F';' '
        function unesc(s,   o) {
            o = ""
            while (s != "") {
                if (s ~ /^\\[0-9][0-9][0-9]/) {
                    o = o sprintf("%c", substr(s, 2, 3) + 0); s = substr(s, 5)
                } else if (s ~ /^\\./) {
                    o = o substr(s, 2, 1); s = substr(s, 3)
                } else {
                    o = o substr(s, 1, 1); s = substr(s, 2)
                }
            }
            return o
        }
        $1 == "=" && NF >= 9 && $8 !~ /:/ && $9 ~ /^[0-9]+$/ {
            row = unesc($4) "." $5 "\t" $8 ":" $9
            if (!seen[row]++) print row
        }'
}

mdns_rows() { # [service-type...] -> what `adb mdns services` would print
    # Debian's adb is built with the Bonjour backend, which needs an mdnsd
    # nothing installs, so it lists nothing: the phone scanned the QR code
    # and sat on "Pairing device..." forever. avahi sees the same adverts.
    local out t
    out=$(run_to 8 adb mdns services 2>/dev/null)
    if [[ "$out" == *_adb-tls-* || "$out" == *_adb._tcp* ]] \
       || ! have avahi-browse; then
        printf '%s\n' "$out"; return 0
    fi
    (( $# )) || set -- _adb-tls-connect._tcp _adb-tls-pairing._tcp
    for t in "$@"; do
        run_to 6 avahi-browse -rptk "$t" 2>/dev/null
    done | avahi_to_adb_rows
}

mdns_entries() { # "serial<TAB>ip:port" for each discovered paired device
    mdns_rows _adb-tls-connect._tcp | awk '
        /_adb-tls-connect/ && !seen[$NF]++ {
            name=$1; s=""
            if (match(name, /adb-[A-Za-z0-9]+-/))
                s=toupper(substr(name, RSTART+4, RLENGTH-5))
            print s "\t" $NF
        }'
}

# ------------------------------------------------------------------------------
# 5) DEVICE LAYER
# ------------------------------------------------------------------------------
adb_rows() { # -> "name<TAB>state" per transport
    # Plain `adb devices` separates the two with a TAB, and a name can hold a
    # space ("adb-SERIAL-xyz (2)._adb-tls-connect._tcp"): splitting on blanks
    # turned that into a second, offline device. Never split on blanks.
    adbc devices 2>>"$LOG_FILE" | awk -F'\t' 'NR>1 && NF>=2 && $1 != "" {print $1"\t"$2}'
}

ready_targets() { # -> names of transports in state "device"
    adb_rows | awk -F'\t' '$2 == "device" {print $1}'
}

usb_serials() {
    adb_rows | awk -F'\t' '$1 !~ /:|_adb-tls-/ {print $1"\t"$2}'
}

resolve_label() { # target fallback -> the device's real model when it answers
    local target="$1" fallback="${2:-}" model
    model=$(adbq -s "$target" shell getprop ro.product.model 2>/dev/null \
        | tr -d '\r\n' | tr '_' ' ')
    if [[ -n "$model" ]]; then printf '%s' "$model"
    else printf '%s' "$fallback"; fi
}

device_label() { # model / product for nicer output
    local s="$1" label
    # `devices -l` pads with blanks: the state word ends the (maybe spaced) name
    label=$(adbc devices -l 2>>"$LOG_FILE" | awk -v s="$s" '
        NR > 1 {
            for (i = 2; i <= NF; i++)
                if ($i ~ /^(device|offline|unauthorized|bootloader|recovery|sideload|rescue|authorizing|connecting|host|unknown)$/) break
            name = $1
            for (j = 2; j < i; j++) name = name " " $j
            if (name != s) next
            for (; i <= NF; i++)
                if ($i ~ /^model:/) { sub("model:", "", $i); print $i; exit }
        }')
    printf '%s' "${label:-unknown}"
}

state_of() { # exact adb state string for a serial/target
    adb_rows | awk -F'\t' -v s="$1" '$1 == s {print $2; exit}'
}

is_ready() { # adb lists the target as usable (says nothing about responsiveness)
    [[ "$(state_of "$1")" == "device" ]]
}

is_live() { # listed as usable AND actually answering commands
    is_ready "$1" && alive "$1"
}

alive() { # real command round-trip, not just list presence
    [[ "$(adbq -s "$1" shell echo ok 2>/dev/null | tr -d '\r\n')" == "ok" ]]
}

device_sdk() { # target -> API level, empty when unknown
    adbq -s "$1" shell getprop ro.build.version.sdk 2>/dev/null \
        | tr -dc '0-9'
}

wireless_debugging_on() { # target -> 0 when the Android 11+ toggle is on
    [[ "$(adbq -s "$1" shell settings get global adb_wifi_enabled \
        2>/dev/null | tr -d '\r\n')" == "1" ]]
}

enable_wireless_debugging() { # target -> 0 only when the toggle really went on
    # Best effort, and the result is read back rather than assumed. `settings
    # put` exits 0 even when the framework discards the write, and several
    # vendors (Samsung among them) do exactly that: the toggle is meant to be
    # user-controlled and Android offers no sanctioned adb command for it.
    adbq -s "$1" shell settings put global adb_wifi_enabled 1 >/dev/null 2>&1
    sleep 2
    wireless_debugging_on "$1"
}

restore_wireless_debugging() { # target was_on
    [[ "${2:-false}" == true ]] || return 0
    if enable_wireless_debugging "$1"; then
        log OK "$(t wifi_restored)"
    else
        log WARN "$(t wifi_not_restored)"
    fi
}

mdns_target_for_serial() { # serial -> ip:port advertised for that serial
    local want
    want=$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]')
    [[ -z "$want" ]] && return 0
    mdns_entries | awk -F'\t' -v s="$want" '$1==s {print $2; exit}'
}

mdns_connect_for_host() { # host [entries] -> the connect advert of that host
    # The connect service uses a different port than pairing and is published
    # a moment later. Taking the first line of `adb mdns services` connected
    # whichever paired phone answered first; the pairing target already told
    # us the host, so only that host's advert is ours.
    local host="${1:-}" rows="${2:-}"
    [[ -z "$host" ]] && return 1
    [[ -n "$rows" ]] || rows=$(mdns_entries)
    awk -F'\t' -v h="$host" '
        index($2, h ":") == 1 {print $2; found = 1; exit}
        END {exit !found}' <<<"$rows"
}

wait_for_mdns_target() { # serial [seconds] -> ip:port once advertised
    local serial="$1" limit="${2:-$MDNS_WAIT}" waited=0 hit
    while (( waited < limit )); do
        hit=$(mdns_target_for_serial "$serial")
        [[ -n "$hit" ]] && { printf '%s' "$hit"; return 0; }
        sleep 2; waited=$(( waited + 2 ))
    done
    return 1
}

device_ips() { # ordered: preferred interfaces first
    local serial="$1" raw pref out=""
    raw=$(adbq -s "$serial" shell ip -o -4 addr show scope global 2>/dev/null | tr -d '\r')
    [[ -z "$raw" ]] && return 0
    IFS=',' read -ra pref <<< "$PREFER_IFACES"
    local p line ip
    for p in "${pref[@]}"; do
        while IFS= read -r line; do
            [[ "$line" == *"$p"* ]] || continue
            ip=$(awk '{print $4}' <<< "$line" | cut -d/ -f1)
            [[ -n "$ip" && "$out" != *"$ip"* ]] && out+="$ip"$'\n'
        done <<< "$raw"
    done
    while IFS= read -r line; do            # fallback: anything else, skip mobile data
        [[ "$line" == *rmnet* || "$line" == *"ccmni"* || "$line" == *"tun"* ]] && continue
        ip=$(awk '{print $4}' <<< "$line" | cut -d/ -f1)
        [[ -n "$ip" && "$out" != *"$ip"* ]] && out+="$ip"$'\n'
    done <<< "$raw"
    printf '%s' "$out"
}

# ------------------------------------------------------------------------------
# 6) CACHE (remember devices -> reconnect later without a cable)
# ------------------------------------------------------------------------------
cache_put() { # serial ip port label
    # One row per device. Matching is case-insensitive on the serial and also
    # drops any row holding the same address, so a phone whose wireless port
    # rotated replaces its old row instead of adding a duplicate.
    local serial="$1" ip="$2" port="$3" label="$4" tmp
    serial=$(printf '%s' "$serial" | tr '[:lower:]' '[:upper:]')
    mkdir -p "$XDG_DATA"; touch "$CACHE_FILE"
    tmp=$(mktemp) || return 0
    awk -F'\t' -v s="$serial" -v h="$ip" '
        toupper($1) != s && $2 != h' "$CACHE_FILE" >"$tmp" 2>/dev/null
    printf '%s\t%s\t%s\t%s\t%s\n' "$serial" "$ip" "$port" "$label" "$(date +%s)" >>"$tmp"
    mv -f "$tmp" "$CACHE_FILE"
}

cache_rows() { [[ -s "$CACHE_FILE" ]] && cat "$CACHE_FILE"; }

# ------------------------------------------------------------------------------
# 6b) SUSPEND LIST (devices the user disconnected on purpose stay offline)
#     Columns: serial<TAB>timestamp
# ------------------------------------------------------------------------------
suspended_serials() {
    [[ -r "$SUSPENDED_FILE" ]] && cut -f1 "$SUSPENDED_FILE" | grep -v '^$'
    return 0
}

is_suspended() { # case-insensitive: cache and adb disagree on serial casing
    local want
    want=$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]')
    [[ -z "$want" ]] && return 1
    suspended_serials | tr '[:lower:]' '[:upper:]' | grep -qxFe "$want"
}

suspend_add() { # serial
    local serial="$1"
    [[ -z "$serial" ]] && return 0
    mkdir -p "$XDG_DATA"; touch "$SUSPENDED_FILE"
    awk -F'\t' 'tolower($1)!=tolower(s)' s="$serial" \
        "$SUSPENDED_FILE" >"$SUSPENDED_FILE.tmp" 2>/dev/null || true
    mv -f "$SUSPENDED_FILE.tmp" "$SUSPENDED_FILE"
    printf '%s\t%s\n' "$serial" "$(date +%s)" >>"$SUSPENDED_FILE"
}

suspend_del() { # serial
    local serial="$1"
    [[ -r "$SUSPENDED_FILE" ]] || return 0
    awk -F'\t' 'tolower($1)!=tolower(s)' s="$serial" \
        "$SUSPENDED_FILE" >"$SUSPENDED_FILE.tmp" 2>/dev/null || true
    mv -f "$SUSPENDED_FILE.tmp" "$SUSPENDED_FILE"
}

# ------------------------------------------------------------------------------
# 7) CONNECTION LOGIC
# ------------------------------------------------------------------------------
heal_transport() { # ip port
    # Clears a half-open transport on the HOST only. `adb usb` / `adb tcpip`
    # restart adbd on the phone, which on Android 11+ tears down the
    # Wireless-debugging session and leaves the toggle switched off, so
    # neither belongs in a healing path.
    local ip="$1" port="$2"
    log WARN "$(t reset)"
    adbc disconnect "$ip:$port" >>"$LOG_FILE" 2>&1
    run_to 8 adb reconnect offline >>"$LOG_FILE" 2>&1
}

is_hard_connect_failure() { # adb connect output -> 0 when retrying is pointless
    local out
    out=$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')
    [[ "$out" == *refused* || "$out" == *"no route to host"* \
       || "$out" == *"network is unreachable"* \
       || "$out" == *"host is unreachable"* \
       || "$out" == *"unknown host"* ]]
}

serial_of_target() { # target -> hardware serial (uppercase) or empty
    adbq -s "$1" shell getprop ro.serialno 2>/dev/null \
        | tr -d '\r\n' | tr '[:lower:]' '[:upper:]'
}

connect_target() { # expected_serial ip port -> 0 on verified success
    local want ip="$2" port="$3" attempt out got tries="$MAX_RETRIES"
    want=$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]')
    local target="$ip:$port"
    if ! reachable_host "$ip"; then
        # ICMP may simply be filtered, so this is not fatal - but spending the
        # full retry budget on a host that does not answer at all is what makes
        # a healing pass drag on for a minute.
        log WARN "$(t unreachable "$ip")"
        tries=1
    fi
    for ((attempt = 1; attempt <= tries; attempt++)); do
        log INFO "$(t try "$attempt" "$tries" "$target")"
        out=$(run_to "$CONNECT_TIMEOUT" adb connect "$target" 2>&1)
        log DEBUG "adb connect: ${out//$'\n'/ }"
        sleep 1
        case "$(state_of "$target")" in
            device)
                if alive "$target"; then
                    got=$(serial_of_target "$target")
                    # identity check: refuse a phone that merely inherited
                    # this address from the one we were looking for
                    if [[ -n "$want" ]]; then
                        # fail closed: an unreadable serial must not pass as
                        # a match, or a healed link could adopt a stranger
                        if [[ -z "$got" ]]; then
                            adbc disconnect "$target" >/dev/null 2>&1
                            log ERR "$(t no_serial "$target")"
                            return 1
                        fi
                        if [[ "$want" != "$got" ]]; then
                            adbc disconnect "$target" >/dev/null 2>&1
                            log ERR "$(t wrong_dev "$target" "$got")"
                            return 1
                        fi
                    fi
                    log OK "$(t ok "$target")"
                    return 0
                fi
                log WARN "$(t zombie)"
                heal_transport "$ip" "$port"
                ;;
            offline)
                log WARN "$(t dev_offline)"
                heal_transport "$ip" "$port"
                ;;
            *)
                adbc disconnect "$target" >/dev/null 2>&1
                # Retrying a refused or unroutable address cannot help: a
                # stale mDNS advert or a wireless toggle that went off needs
                # the NEXT candidate address, not another attempt at this one.
                if is_hard_connect_failure "$out"; then
                    log WARN "$(t refused "$target")"
                    return 1
                fi
                if [[ -z "${out// }" ]]; then
                    # killed by our own timeout before printing: that is what
                    # an unroutable address looks like from here
                    log WARN "$(t no_answer "$target")"
                    return 1
                fi
                (( attempt < tries )) && sleep $(( attempt ))  # linear backoff
                ;;
        esac
    done
    return 1
}

# ------------------------------------------------------------------------------
# 7b) DUAL TRANSPORT: one phone, two adb links (USB + wireless) at once.
#     The wireless link is never dropped when the cable is up; video goes over
#     whichever link the policy picks (USB by default: <5 ms against a 45 ms
#     average / 122 ms peak measured over Wi-Fi), and the wireless link stays
#     connected as the fallback for when the cable is pulled.
# ------------------------------------------------------------------------------
is_net_transport() { # target -> 0 for a wireless adb transport name
    [[ "$1" == *:* || "$1" == *_adb-tls-* ]]
}

valid_transport_mode() { # mode -> 0 for auto | usb | wifi
    [[ "$1" == auto || "$1" == usb || "$1" == wifi ]]
}

pick_transport() { # mode usb wifi -> the link video should use (pure)
    #   auto : USB when the cable is up, else wireless, else nothing
    #   usb  : USB only  - a forced choice never falls back silently
    #   wifi : wireless only
    local mode="${1:-auto}" usb="${2:-}" wifi="${3:-}"
    case "$mode" in
        usb)  [[ -n "$usb" ]] && { printf '%s' "$usb"; return 0; } ;;
        wifi) [[ -n "$wifi" ]] && { printf '%s' "$wifi"; return 0; } ;;
        *)
            if [[ -n "$usb" ]]; then printf '%s' "$usb"; return 0; fi
            if [[ -n "$wifi" ]]; then printf '%s' "$wifi"; return 0; fi
            ;;
    esac
    return 1
}

device_links() { # target -> "usb<TAB>wifi" of the same physical phone
    # Both links of one phone answer with the same ro.serialno. Only links in
    # state "device" count, so an unplugged cable or an offline wireless
    # transport left behind by a stale mDNS advert is never picked.
    local target="$1" hw t s usb="" wifi=""
    if is_ready "$target"; then
        if is_net_transport "$target"; then wifi="$target"; else usb="$target"; fi
    fi
    hw=$(serial_of_target "$target")
    if [[ -n "$hw" ]]; then
        while IFS= read -r t; do
            [[ -z "$t" || "$t" == "$target" ]] && continue
            if is_net_transport "$t"; then
                [[ -n "$wifi" ]] && continue
            else
                [[ -n "$usb" ]] && continue
            fi
            s=$(serial_of_target "$t")
            [[ "$s" == "$hw" ]] || continue
            if is_net_transport "$t"; then wifi="$t"; else usb="$t"; fi
        done < <(ready_targets)
    fi
    printf '%s\t%s' "$usb" "$wifi"
}

resolve_links() { # target -> sets LINK_USB LINK_WIFI LINK_PICK (no subshell)
    # 1 only when a forced transport (usb|wifi) is not available.
    local links
    links=$(device_links "$1")
    LINK_USB="${links%%$'\t'*}"
    LINK_WIFI="${links#*$'\t'}"
    if LINK_PICK=$(pick_transport "$TRANSPORT" "$LINK_USB" "$LINK_WIFI"); then
        return 0
    fi
    if [[ "$TRANSPORT" == auto ]]; then
        # the phone does not answer the link query: keep the old behaviour
        # and hand the target to scrcpy unchanged, which reports the error
        LINK_PICK="$1"
        return 0
    fi
    log ERR "$(t transport_missing "$TRANSPORT" "$1")"
    return 1
}

log_transport() { # report which link carries the video (uses LINK_*)
    if [[ -n "$LINK_USB" && "$LINK_PICK" == "$LINK_USB" ]]; then
        if [[ -n "$LINK_WIFI" ]]; then
            log INFO "$(t via_usb_dual "$LINK_USB" "$LINK_WIFI")"
        else
            log INFO "$(t via_usb "$LINK_USB")"
        fi
    elif is_net_transport "$LINK_PICK"; then
        log INFO "$(t via_wifi "$LINK_PICK")"
    else
        log INFO "$(t via_usb "$LINK_PICK")"
    fi
}

prefer_usb_target() { # target - USB serial of the same phone when the cable is up
    # scrcpy over the cable is steadier and faster than over Wi-Fi: when a
    # wireless target is asked for but the same phone also answers on USB,
    # use the USB transport instead. The wireless link is left connected.
    local target="$1" links usb
    is_net_transport "$target" || { printf '%s' "$target"; return 0; }
    links=$(device_links "$target")
    usb="${links%%$'\t'*}"
    printf '%s' "${usb:-$target}"
}

low_latency_flags() { # target - scrcpy flags for the smallest practical delay
    # A 120 Hz phone feed overruns a laptop CPU, the renderer falls behind
    # and the picture drifts: cap at 60 fps, trim the audio buffer (video
    # playback is clocked to audio) and give the encoder bitrate headroom.
    # Flags the user set themselves always win.
    [[ "$LOW_LATENCY" == true ]] || return 0
    local t="$1" args=" ${SCRCPY_ARGS:-} " major
    major=$(scrcpy --version 2>/dev/null 9>&- | awk 'NR==1 {print $2}' \
        | cut -d. -f1)
    [[ "$major" =~ ^[0-9]+$ ]] || major=99
    if (( major >= 2 )); then
        [[ "$args" == *"--max-fps"* ]] || printf '%s ' "--max-fps=60"
        [[ "$args" == *"--audio-buffer"* ]] || printf '%s ' "--audio-buffer=20"
    fi
    if [[ "$t" == *:* ]]; then
        [[ "$args" == *"--video-bit-rate"* || "$args" == *" -b "* ]] \
            || printf '%s ' "--video-bit-rate=12M"
    else
        [[ "$args" == *"--video-bit-rate"* || "$args" == *" -b "* ]] \
            || printf '%s ' "--video-bit-rate=24M"
    fi
}

scrcpy_at_least() { # major minor - true when the local scrcpy is >= that
    scrcpy --version 2>/dev/null 9>&- | awk -v maj="$1" -v min="$2" 'NR==1 {
        split($2, v, ".")
        exit ((v[1] > maj) || (v[1] == maj && v[2] >= min)) ? 0 : 1
    }'
}

bg() { # command... - run fully detached from this terminal
    # Own session (setsid) on top of nohup, so neither closing the terminal
    # nor the parent process group going away ever kills a mirror or an
    # input session. fd 9 (the lock) is closed in the child too.
    if have setsid; then
        setsid nohup "$@" >>"$LOG_FILE" 2>&1 9>&- </dev/null & disown
    else
        nohup "$@" >>"$LOG_FILE" 2>&1 9>&- </dev/null & disown
    fi
}

hid_flags() { # target - UHID keyboard, as if plugged in by cable
    # UHID simulates a real USB keyboard on the phone (scrcpy 2.4+),
    # exactly like an OTG cable. The mouse is left untouched on purpose:
    # scrcpy's default (sdk) keeps the pointer free on the computer,
    # never captured, and a click inside the mirror window works like a
    # touch - exactly like plain scrcpy. For a real mouse on the phone
    # use: adbconnect.sh input. Flags the user set themselves win.
    [[ "$HID_MODE" == true ]] || return 0
    local args=" ${SCRCPY_ARGS:-} "
    [[ "$args" == *"--otg"* ]] && return 0
    scrcpy_at_least 2 4 || return 0
    [[ "$args" == *"--keyboard"* || "$args" == *" -K "* ]] \
        || printf '%s ' "--keyboard=uhid"
}

# ------------------------------------------------------------------------------
# 7c) SCRCPY SESSIONS: one argv builder for every mode, one session of each
#     kind per PHYSICAL phone (its USB and wireless names count as one).
#     Kinds: mirror | input (--no-video) | desktop (--new-display).
# ------------------------------------------------------------------------------
rows_for_targets() { # target... ; stdin "pid command" -> rows whose -s matches
    # Exact token match on the value after -s, so 10.0.0.1:5555 never
    # matches a session for 10.0.0.1:55551. Empty names are ignored.
    awk -v list="$(printf '%s ' "$@")" '
        BEGIN { n = split(list, a, " ")
                for (i = 1; i <= n; i++) if (a[i] != "") want[a[i]] = 1 }
        { for (i = 2; i < NF; i++)
              if ($i == "-s" && ($(i + 1) in want)) { print; next } }'
}

session_kind_filter() { # "kind..." ; stdin rows -> only rows of those kinds
    awk -v kinds=" $1 " '
        { d = 0; v = 0
          for (i = 2; i <= NF; i++) {
              if ($i ~ /^--new-display(=|$)/) d = 1
              if ($i == "--no-video") v = 1
          }
          k = d ? "desktop" : (v ? "input" : "mirror")
          if (index(kinds, " " k " ")) print }'
}

phone_sessions() { # "kinds" - sessions of the phone in LINK_* (any name)
    scrcpy_session_rows \
        | rows_for_targets "$LINK_USB" "$LINK_WIFI" "$LINK_PICK" \
        | session_kind_filter "$1"
}

user_has_option() { # name ; SCRCPY_ARGS holds --name or --name=value
    local a
    local -a user=()
    IFS=' ' read -r -a user <<<"$SCRCPY_ARGS"
    for a in "${user[@]}"; do
        [[ "${a%%=*}" == "$1" ]] && return 0
    done
    return 1
}

display_spec() { # size dpi -> "WxH/DPI" for --new-display, 1 when invalid
    # scrcpy does not validate this string itself (it fails later, on the
    # phone), so it is checked here: 320-7680 px per side, 72-640 dpi.
    local size="$1" dpi="$2" w h
    [[ "$size" =~ ^([0-9]{3,5})x([0-9]{3,5})$ ]] || return 1
    w=$((10#${BASH_REMATCH[1]})); h=$((10#${BASH_REMATCH[2]}))
    [[ "$dpi" =~ ^[0-9]{2,3}$ ]] || return 1
    dpi=$((10#$dpi))
    if (( w < 320 || w > 7680 || h < 320 || h > 7680 )); then return 1; fi
    if (( dpi < 72 || dpi > 640 )); then return 1; fi
    printf '%sx%s/%s' "$w" "$h" "$dpi"
}

desktop_conflict() { # user-args -> first flag that cannot go with --new-display
    # Verified against scrcpy 3.3.3: --display-id and --no-video are refused
    # next to --new-display; --otg has no video at all; a camera source has
    # no display to create.
    local a
    local -a user=()
    IFS=' ' read -r -a user <<<"${1:-}"
    for a in "${user[@]}"; do
        case "$a" in
            --display-id|--display-id=*|--no-video|--otg|--video-source=camera)
                printf '%s' "$a"; return 0 ;;
        esac
    done
    return 1
}

dex_flags() { # - DeX-style flags for a virtual display, minus the user's own
    # Verified live on an SM-S928U1 (One UI 9): Samsung DeX ships inside
    # One UI Home and takes over any virtual display by itself, freeform
    # windows included. These flags make the laptop side behave like DeX:
    #   right click goes to the phone (DeX context menus); Shift+right
    #   click stays BACK, Shift+middle HOME          scrcpy 2.5+
    #   closing the window moves apps to the phone   scrcpy 3.1+
    #   the on-screen keyboard opens on the desktop  scrcpy 3.2+
    [[ "$DEX_PROFILE" == true ]] || return 0
    user_has_option --mouse-bind || printf '%s ' "--mouse-bind=++++:bhsn"
    if scrcpy_at_least 3 1 && ! user_has_option --no-vd-destroy-content; then
        printf '%s ' "--no-vd-destroy-content"
    fi
    if scrcpy_at_least 3 2 && ! user_has_option --display-ime-policy; then
        printf '%s ' "--display-ime-policy=local"
    fi
}

scrcpy_display_ids() { # target -> ids of the displays scrcpy created there
    # Android 13 indents these lines, Android 17 does not: accept both
    adbq -s "$1" shell cmd display get-displays 2>/dev/null \
        | sed -n 's/^[[:space:]]*Display id \([0-9][0-9]*\): DisplayInfo{"scrcpy".*/\1/p'
}

new_display_id() { # "ids before" "ids after" -> newest id only in after (pure)
    awk -v b="$1" '
        BEGIN { n = split(b, x, /[[:space:]]+/)
                for (i = 1; i <= n; i++) if (x[i] != "") old[x[i]] = 1 }
        $1 ~ /^[0-9]+$/ && !($1 in old) && (!found || $1 + 0 > best + 0) {
            best = $1; found = 1 }
        END { if (found) print best; else exit 1 }' <<<"$2"
}

log_size() { wc -c <"$LOG_FILE" 2>/dev/null | tr -dc '0-9'; }

first_scrcpy_error() { # [byte offset] -> first "ERROR:" line logged since
    # the first one names the cause; later ones are its consequences
    tail -c +"$(( ${1:-0} + 1 ))" "$LOG_FILE" 2>/dev/null \
        | grep -E '^ERROR: ' | head -n 1 | cut -c8-
}

dex_on_display() { # display-id ; stdin `dumpsys activity activities` (pure)
    # 0 when Samsung's DeX launcher runs on that display. One UI 9 starts it
    # on any virtual display; older One UI (5.1 tested) leaves it black.
    awk -v d="$1" '
        /^Display #[0-9]+/ { split($2, a, "#"); on = (a[2] + 0 == d + 0) }
        on && /dexservice/ { hit = 1 }
        END { exit hit ? 0 : 1 }'
}

finish_desktop() { # target ids-before log-offset - verify, make it DeX-like
    # scrcpy runs detached, so its failures (server push, encoder, refused
    # flags) never reach this terminal by themselves: wait for the display
    # to appear on the phone and report the scrcpy error when it does not.
    # Samsung starts DeX on the new display, but the display is created in
    # fullscreen windowing mode, so every app opened from the DeX taskbar
    # filled the screen - unlike DeX on a real monitor. Freeform (5) makes
    # them open as resizable windows. Runtime state of this display only:
    # no phone setting is changed.
    local target="$1" before="$2" mark="${3:-0}" id="" i mode err
    for ((i = 0; i < 24; i++)); do          # up to ~12 s
        id=$(new_display_id "$before" "$(scrcpy_display_ids "$target")") \
            && break
        # scrcpy already gone: no point waiting out the timeout
        if (( i >= 2 )) && [[ -z "$(scrcpy_session_rows \
                | rows_for_targets "$target" \
                | session_kind_filter desktop)" ]]; then
            break
        fi
        sleep 0.5
    done
    if [[ -z "$id" ]]; then
        err=$(first_scrcpy_error "$mark")
        if [[ -n "$err" ]]; then
            log ERR "$(t desktop_failed "$err")"
        else
            log ERR "$(t desktop_noid "$LOG_FILE")"
        fi
        return 1
    fi
    [[ "$DEX_PROFILE" == true ]] || return 0
    adbq -s "$target" shell cmd window set-display-windowing-mode \
        -d "$id" 5 >/dev/null 2>&1
    mode=$(adbq -s "$target" shell cmd window get-display-windowing-mode \
        -d "$id" 2>/dev/null)
    if [[ "$mode" == *freeform* ]]; then
        log OK "$(t dex_freeform "$id")"
    else
        log WARN "$(t dex_nofreeform "$id")"
    fi
    for ((i = 0; i < 6; i++)); do           # the launcher needs a moment
        adbq -s "$target" shell dumpsys activity activities 2>/dev/null \
            | dex_on_display "$id" && return 0
        sleep 0.5
    done
    log WARN "$(t dex_absent)"
    return 0
}

build_scrcpy_argv() { # kind target label [spec] -> fills the SCRCPY_ARGV array
    # Order: our flags first, the user's ADBC_SCRCPY_ARGS last, so scrcpy's
    # last-wins parsing lets the user override anything. The script runs
    # with IFS=$'\n\t', so flag strings are split explicitly on spaces.
    local kind="$1" target="$2" label="$3" spec="${4:-}" ll hid
    local -a flags=() user=()
    ll=$(low_latency_flags "$target")
    hid=$(hid_flags "$target")
    IFS=' ' read -r -a flags <<<"$ll $hid"
    IFS=' ' read -r -a user <<<"$SCRCPY_ARGS"
    SCRCPY_ARGV=(scrcpy -s "$target")
    case "$kind" in
        screen-off)
            SCRCPY_ARGV+=(--window-title "$label ($target)" "${flags[@]}"
                -S -w --power-off-on-close --disable-screensaver) ;;
        desktop)
            local -a dex=()
            IFS=' ' read -r -a dex <<<"$(dex_flags)"
            SCRCPY_ARGV+=(--window-title "$label desktop ($target)"
                "${flags[@]}" "${dex[@]}")
            user_has_option --new-display \
                || SCRCPY_ARGV+=("--new-display=$spec") ;;
        *)
            SCRCPY_ARGV+=(--window-title "$label ($target)" "${flags[@]}") ;;
    esac
    SCRCPY_ARGV+=("${user[@]}")
}

should_failover() { # rc usb_ready wifi_live -> 0 when video must move to Wi-Fi
    # 2 is scrcpy's "device disconnected" exit code. A window the user
    # closed exits 0 and a killed session 143: neither is a cable pull. A
    # USB link still listed as ready means a real error, not an unplug.
    [[ "$1" == 2 && "$2" != true && "$3" == true ]]
}

supervise_session() { # kind usb wifi label [spec] - USB first, Wi-Fi on unplug
    local kind="$1" usb="$2" wifi="$3" label="$4" spec="${5:-}" rc
    local usb_ready=true wifi_live=false
    build_scrcpy_argv "$kind" "$usb" "$label" "$spec"
    "${SCRCPY_ARGV[@]}" 9>&- </dev/null
    rc=$?
    if [[ "$rc" == 2 ]]; then
        for _ in 1 2 3; do       # adb needs a moment to drop the transport
            is_ready "$usb" || { usb_ready=false; break; }
            sleep 1
        done
        is_live "$wifi" && wifi_live=true
    fi
    if ! should_failover "$rc" "$usb_ready" "$wifi_live"; then
        [[ "$rc" == 2 && "$usb_ready" != true ]] \
            && log WARN "$(t failover_none "$wifi")"
        return "$rc"
    fi
    log WARN "$(t failover "$usb" "$wifi")"
    build_scrcpy_argv "$kind" "$wifi" "$label" "$spec"
    if [[ "$kind" == desktop ]]; then
        # the new display is created after exec: finish it from a child
        local before mark
        before=$(scrcpy_display_ids "$wifi"); mark=$(log_size)
        ( finish_desktop "$wifi" "$before" "$mark" ) 9>&- </dev/null &
    fi
    # exec: the supervisor becomes the Wi-Fi session, nothing is left behind
    exec "${SCRCPY_ARGV[@]}" 9>&- </dev/null
}

spawn_session() { # kind label [spec] - start on LINK_PICK, detached
    local kind="$1" label="$2" spec="${3:-}"
    log_transport
    if [[ "$FAILOVER" == true && -n "$LINK_USB" && -n "$LINK_WIFI" \
          && "$LINK_PICK" == "$LINK_USB" ]]; then
        bg "$BASH" "$SCRIPT_PATH" -q --lang "$LANG_CODE" __supervise -- \
            "$kind" "$LINK_USB" "$LINK_WIFI" "$label" "$spec"
        return 0
    fi
    build_scrcpy_argv "$kind" "$LINK_PICK" "$label" "$spec"
    bg "${SCRCPY_ARGV[@]}"
}

launch_scrcpy() { # target label
    [[ "$AUTO_SCRCPY" == true ]] || return 0
    have scrcpy || return 0
    local target="$1" label="$2"
    resolve_links "$target" || return 1
    if [[ -n "$(phone_sessions "mirror input")" ]]; then
        log INFO "$(t scrcpy_run)"; return 0
    fi
    log INFO "$(t scrcpy_go)"
    spawn_session mirror "$label"
}

scrcpy_screen_off() { # target label - mirror with the physical screen off
    have scrcpy || { log ERR "$(t need scrcpy)"; return 1; }
    local target="$1" label="${2:-$1}" pid rows
    resolve_links "$target" || return 1
    rows=$(phone_sessions mirror)
    if [[ -n "$rows" ]]; then
        if grep -E -q -- '(^| )-S($| )|--turn-screen-off' <<<"$rows"; then
            log INFO "$(t screen_already "$LINK_PICK")"; return 0
        fi
        while read -r pid _; do
            [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null
        done <<<"$rows"
        sleep 1
    fi
    log INFO "$(t screen_off "$LINK_PICK")"
    spawn_session screen-off "$label"
}

# ------------------------------------------------------------------------------
# 7d) VIRTUAL DISPLAY ("desktop"): a separate screen created by scrcpy 3.0+
#     with --new-display, for phones without Samsung DeX. Apps opened there
#     run beside the phone's own screen, which stays as it is.
# ------------------------------------------------------------------------------
action_desktop() { # [target] [WxH[/DPI]] - open a virtual display
    have scrcpy || { log ERR "$(t need scrcpy)"; return 1; }
    scrcpy_at_least 3 0 || { log ERR "$(t desktop_old)"; return 1; }
    local want="" size="$DESKTOP_SIZE" dpi="$DESKTOP_DPI" a spec bad label
    for a in "$@"; do
        if [[ "$a" =~ ^[0-9]+x[0-9]+(/[0-9]+)?$ ]]; then
            size="${a%%/*}"
            [[ "$a" == */* ]] && dpi="${a#*/}"
        elif [[ -n "$a" ]]; then
            want="$a"
        fi
    done
    if ! spec=$(display_spec "$size" "$dpi"); then
        log ERR "$(t desktop_bad "$size/$dpi")"; return 1
    fi
    if bad=$(desktop_conflict "$SCRCPY_ARGS"); then
        log ERR "$(t desktop_conflict "$bad")"; return 1
    fi
    if [[ -z "$want" ]]; then
        want=$(input_target auto) || { log ERR "$(t desktop_pick)"; return 1; }
    fi
    resolve_links "$want" || return 1
    if [[ -n "$(phone_sessions desktop)" ]]; then
        log OK "$(t desktop_run "$LINK_PICK")"; return 0
    fi
    user_has_option --new-display && log INFO "$(t desktop_user)"
    label=$(resolve_label "$LINK_PICK" "$LINK_PICK")
    log INFO "$(t desktop_on "$spec" "$LINK_PICK")"
    local before mark
    before=$(scrcpy_display_ids "$LINK_PICK"); mark=$(log_size)
    spawn_session desktop "$label" "$spec"
    finish_desktop "$LINK_PICK" "$before" "$mark" || return 1
    [[ "$DEX_PROFILE" == true ]] && log INFO "$(t desktop_hint)"
    return 0
}

# ------------------------------------------------------------------------------
# 7e) DEX OVER HDMI: the complete DeX. A virtual display never gets One UI's
#     desktop window manager (title bars, running apps in the taskbar, desks);
#     a physical monitor does. A USB-C to HDMI adapter into a USB HDMI capture
#     card shows that real DeX in a window here, and a control-only scrcpy
#     session drives it with this computer's mouse and keyboard (UHID) and
#     brings the sound back (HDMI audio would otherwise go to the card).
# ------------------------------------------------------------------------------
v4l2_devices() { # -> "dev<TAB>name<TAB>index" per V4L2 node (Linux sysfs)
    local d name idx
    for d in /sys/class/video4linux/video*; do
        [[ -r "$d/name" ]] || continue
        name=$(tr -d '\n' <"$d/name")
        idx=$(cat "$d/index" 2>/dev/null || echo 0)
        printf '/dev/%s\t%s\t%s\n' "${d##*/}" "$name" "$idx"
    done
}

pick_capture_device() { # wanted ; stdin device rows -> capture card node (pure)
    # A webcam must never be picked by itself: only primary nodes (index 0)
    # whose name looks like an HDMI capture card count. A device the user
    # named is taken as is.
    awk -F'\t' -v want="$1" '
        want != "" && want != "auto" {
            if ($1 == want) { print $1; ok = 1; exit }
            next }
        $3 != "0" { next }
        { n = tolower($2) }
        n ~ /camera|webcam|facetime|integrated|infrared/ { next }
        n ~ /capture|hdmi|usb video|ms21[0-9][0-9]|cam link|elgato|avermedia|ugreen|grabber|hd60/ {
            print $1; ok = 1; exit }
        END { exit ok ? 0 : 1 }'
}

hdmi_viewer_argv() { # attempt dev size fps -> fills HDMI_ARGV
    # Shortest path from the card to the screen: no input buffering, no
    # probing, late frames dropped. Attempts, best first:
    #   0 MJPEG at size/fps (how 1080p60 cards stream)
    #   1 size/fps in the card's default format   2 the card's defaults
    local n="$1" dev="$2" size="$3" fps="$4"
    HDMI_ARGV=(ffplay -hide_banner -loglevel error -fflags nobuffer
        -flags low_delay -framedrop -sync ext -probesize 32
        -analyzeduration 0 -window_title "$HDMI_TITLE" -f v4l2)
    case "$n" in
        0) HDMI_ARGV+=(-input_format mjpeg -video_size "$size"
               -framerate "$fps") ;;
        1) HDMI_ARGV+=(-video_size "$size" -framerate "$fps") ;;
    esac
    HDMI_ARGV+=(-i "$dev")
}

hdmi_session_pids() { # pids of the HDMI viewer and its input session
    ps -eo pid=,command= 2>/dev/null | awk -v t="$HDMI_TITLE" '
        ($2 ~ /(^|\/)(ffplay|scrcpy)$/) && index($0, t) { print $1 }'
}

capture_summary() { # -> "dev (name) ..." of the primary video nodes
    v4l2_devices | awk -F'\t' '$3 == "0" { printf "%s%s (%s)", sep, $1, $2; sep = ", " }'
}

action_dex_hdmi() { # [target] - toggle real DeX through an HDMI capture card
    local want="" a pids pid dev n mark started=false err
    for a in "$@"; do [[ -n "$a" ]] && want="$a"; done
    pids=$(hdmi_session_pids)
    if [[ -n "$pids" ]]; then
        while IFS= read -r pid; do
            [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null
        done <<<"$pids"
        log OK "$(t hdmi_off)"
        return 0
    fi
    have ffplay || { log ERR "$(t need ffplay)"; return 1; }
    if ! dev=$(v4l2_devices | pick_capture_device "$CAPTURE_DEVICE"); then
        log ERR "$(t hdmi_nocard "$(capture_summary)")"
        return 1
    fi
    log INFO "$(t hdmi_card "$dev")"
    mark=$(log_size)
    for n in 0 1 2; do
        hdmi_viewer_argv "$n" "$dev" "$CAPTURE_SIZE" "$CAPTURE_FPS"
        bg "${HDMI_ARGV[@]}"
        sleep 1.5                       # a refused format exits at once
        if [[ -n "$(hdmi_session_pids)" ]]; then started=true; break; fi
    done
    if [[ "$started" != true ]]; then
        err=$(tail -c +"$(( ${mark:-0} + 1 ))" "$LOG_FILE" 2>/dev/null \
            | grep -v '^[[:space:]]*$' | tail -n 1)
        log ERR "$(t hdmi_viewer_failed "${err:-$LOG_FILE}")"
        return 1
    fi
    # the laptop mouse/keyboard (UHID) and the sound, over adb
    if [[ -z "$want" ]] && ! want=$(input_target auto); then
        log WARN "$(t hdmi_noinput)"; return 0
    fi
    if ! have scrcpy || ! scrcpy_at_least 2 4; then
        log WARN "$(t hdmi_noinput)"; return 0
    fi
    resolve_links "$want" || { log WARN "$(t hdmi_noinput)"; return 0; }
    bg scrcpy -s "$LINK_PICK" --no-video --keyboard=uhid --mouse=uhid \
        --audio-buffer=20 --window-width=320 --window-height=120 \
        --always-on-top --window-title "$HDMI_TITLE input ($LINK_PICK)"
    focus_input_window "^$HDMI_TITLE input"
    log OK "$(t hdmi_on "$LINK_PICK")"
}

# ------------------------------------------------------------------------------
# 7f) UPDATE: a clone follows the release tags. Fast-forward only, never over
#     local edits or another branch; anything else is reported, not forced.
# ------------------------------------------------------------------------------
newest_release_tag() { # stdin `git tag -l` -> highest vX.Y.Z (pure)
    grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -t. -k1.2,1n -k2,2n -k3,3n \
        | tail -n 1
}

action_update() { # bring this clone to the newest release
    local root tag new
    root=$(cd "$(dirname "$SCRIPT_PATH")/.." 2>/dev/null && pwd -P)
    if [[ -z "$root" || ! -d "$root/.git" ]] || ! have git; then
        log ERR "$(t upd_nogit)"; return 1
    fi
    if [[ -n "$(git -C "$root" status --porcelain --untracked-files=no)" ]]; then
        log ERR "$(t upd_dirty)"; return 1
    fi
    if [[ "$(git -C "$root" rev-parse --abbrev-ref HEAD)" != main ]]; then
        log ERR "$(t upd_branch)"; return 1
    fi
    log INFO "$(t upd_check)"
    if ! run_to 60 git -C "$root" fetch --tags origin >>"$LOG_FILE" 2>&1; then
        log ERR "$(t upd_fetch)"; return 1
    fi
    tag=$(git -C "$root" tag -l 'v*' | newest_release_tag)
    if [[ -z "$tag" ]]; then log ERR "$(t upd_fetch)"; return 1; fi
    if git -C "$root" merge-base --is-ancestor "$tag" HEAD 2>/dev/null; then
        log OK "$(t upd_latest "$VERSION")"; return 0
    fi
    if ! git -C "$root" merge --ff-only "$tag" >>"$LOG_FILE" 2>&1; then
        log ERR "$(t upd_diverged)"; return 1
    fi
    new=$(sed -n 's/^readonly VERSION="\(.*\)"/\1/p' "$root/scripts/adbconnect.sh")
    log OK "$(t upd_done "$VERSION" "${new:-$tag}")"
}

action_links() { # one row per physical phone: its USB and wireless links
    local t hw seen=" " links usb wifi pick n=0
    while IFS= read -r t; do
        [[ -z "$t" ]] && continue
        hw=$(serial_of_target "$t")
        [[ -n "$hw" && "$seen" == *" $hw "* ]] && continue
        seen+="$hw "
        links=$(device_links "$t")
        usb="${links%%$'\t'*}"; wifi="${links#*$'\t'}"
        pick=$(pick_transport "$TRANSPORT" "$usb" "$wifi") || pick="-"
        log INFO "$(t links_row "$(resolve_label "$t" "$t")" "${usb:--}" \
            "${wifi:--}" "$pick" "$TRANSPORT")"
        n=$((n + 1))
    done < <(ready_targets)
    (( n > 0 )) || { log WARN "$(t none_conn)"; return 1; }
}

# ------------------------------------------------------------------------------
# Input-only mode: no mirroring at all. The PC mouse/keyboard become real HID
# devices on the phone (scrcpy "control only" over UHID, or --otg over USB).
# The only UI is a small always-on-top pad window - it must be focused for
# scrcpy to capture the mouse and receive keys, so it is focused on launch
# and one click on it re-captures after Alt/Super. `input` again toggles off.
# ------------------------------------------------------------------------------
scrcpy_session_rows() { # "pid command" rows - only real scrcpy processes
    # Matching on the command name (never on a raw pattern in the tool's own
    # command line) keeps shells that merely mention scrcpy out of the list.
    ps -eo pid=,command= 2>/dev/null \
        | awk '$2 == "scrcpy" || $2 ~ /\/scrcpy$/ \
               {print $1, substr($0, index($0, $2))}'
}

input_session_pids() { # [target] - pids of control-only sessions
    local target="${1:-}"
    scrcpy_session_rows | grep -F -- "--no-video" \
        | { if [[ -n "$target" ]]; then grep -F -- "-s $target"; else cat; fi; } \
        | awk '{print $1}'
}

input_target() { # [want] -> the device the toggle should use
    local want="${1:-}"
    if [[ -n "$want" && "$want" != auto && "$want" != all && "$want" != "" ]]; then
        printf '%s' "$want"; return 0
    fi
    if [[ -n "${ADBC_INPUT_TARGET:-}" ]]; then
        printf '%s' "$ADBC_INPUT_TARGET"; return 0
    fi
    local devs
    devs=$(ready_targets)
    # one wireless device wins, so a cable on the same phone never confuses it
    if [[ "$(grep -c ':' <<<"$devs" || true)" == 1 ]]; then
        grep ':' <<<"$devs"; return 0
    fi
    if [[ "$(grep -c -v ':' <<<"$devs" || true)" == 1 ]]; then
        grep -v ':' <<<"$devs"; return 0
    fi
    return 1
}

focus_input_window() { # search-prefix - X11: focus the pad so capture starts
    # scrcpy only captures the relative mouse (and receives keys) while
    # its window is focused; spawned in the background the pad starts
    # unfocused, so nudge the window manager. The mutter WM frame matches
    # the title search too and cannot hold input focus, so only windows
    # owned by a scrcpy process are tried. Best-effort, never fails.
    have xdotool || return 0
    [[ -n "${DISPLAY:-}" ]] || return 0
    local wid pid
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        while IFS= read -r wid; do
            pid=$(xdotool getwindowpid "$wid" 2>/dev/null) || continue
            pgrep -x scrcpy 2>/dev/null | grep -qx "$pid" || continue
            if xdotool windowactivate --sync "$wid" 2>/dev/null &&
                    [[ "$(xdotool getwindowfocus 2>/dev/null)" == "$wid" ]]; then
                return 0
            fi
            xdotool windowfocus --sync "$wid" 2>/dev/null
            [[ "$(xdotool getwindowfocus 2>/dev/null)" == "$wid" ]] && return 0
        done < <(xdotool search --name "$1" 2>/dev/null)
        sleep 0.3
    done
    return 0
}

launch_input() { # target - PC mouse/keyboard to the phone, zero mirroring
    have scrcpy || { log ERR "$(t need scrcpy)"; return 1; }
    scrcpy_at_least 2 4 || { log ERR "$(t input_old)"; return 1; }
    local target="$1"
    log INFO "$(t input_on "$target")"
    # a small always-on-top pad window: scrcpy captures the relative mouse
    # (and receives keys) only while it is focused, and one click on the
    # pad re-captures it at any time after Alt/Super frees it.
    bg scrcpy --no-video --no-audio --keyboard=uhid --mouse=uhid \
        --window-width=320 --window-height=120 --always-on-top \
        --window-title "AWM input ($target)" -s "$target"
    focus_input_window "^AWM input"
    log INFO "$(t input_on_hint)"
}

stop_input() { # [target] - kill running control-only sessions
    local pids pid stopped=false
    pids=$(input_session_pids "${1:-}")
    [[ -z "$pids" ]] && return 1
    while IFS= read -r pid; do
        [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null && stopped=true
    done <<<"$pids"
    [[ "$stopped" == true ]] || return 1
    log OK "$(t input_off)"
}

otg_session_pids() { # pids of running scrcpy --otg sessions
    scrcpy_session_rows | grep -F -- "--otg" | awk '{print $1}'
}

launch_otg() { # [serial] - keyboard/mouse as real USB devices via AOA
    have scrcpy || { log ERR "$(t need scrcpy)"; return 1; }
    local serial="${1:-}" args=(--otg)
    [[ -n "$serial" ]] && args+=(-s "$serial")
    log INFO "$(t input_otg "${serial:-auto}")"
    bg scrcpy "${args[@]}"
    log INFO "$(t input_on_hint)"
}

action_input() { # [target] [otg] - toggle input-only mode
    local want="${1:-}" otg="${2:-false}" pids pid
    if [[ "$otg" == true ]]; then
        if [[ -n "$(otg_session_pids)" ]]; then
            while IFS= read -r pid; do
                [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null
            done < <(otg_session_pids)
            log OK "$(t input_otg_off)"
        else
            launch_otg "$want"
        fi
        return 0
    fi
    if [[ -n "$want" && "$want" != auto && "$want" != all ]]; then
        resolve_links "$want" || return 1
        # the toggle sees the phone, not one of its names: a session
        # started over Wi-Fi is stopped even when the cable is up now
        pids=$(phone_sessions input | awk '{print $1}')
        if [[ -n "$pids" ]]; then
            while IFS= read -r pid; do
                [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null
            done <<<"$pids"
            log OK "$(t input_off)"
            return 0
        fi
        want="$LINK_PICK"
    else
        # no device named: stop whatever input session runs, else pick one
        stop_input "" && return 0   # "" = every device
        want=$(input_target auto) || { log ERR "$(t input_pick)"; return 1; }
        resolve_links "$want" || return 1
        want="$LINK_PICK"
    fi
    launch_input "$want"
}

screen_on() { # target - wake the physical screen, mirroring continues
    local target
    target=$(prefer_usb_target "$1")   # same phone, quickest link
    if ! adbc -s "$target" shell input keyevent KEYCODE_WAKEUP \
        >>"$LOG_FILE" 2>&1; then
        log ERR "$(t screen_fail "$target")"; return 1
    fi
    sleep 1
    adbc -s "$target" shell input keyevent 82 >>"$LOG_FILE" 2>&1
    log OK "$(t screen_on_ok "$target")"
}

action_screen() { # mode [target|all] - screen off/on for one or all devices
    local mode="$1" what="${2:-all}" target
    if [[ "$what" == "all" ]]; then
        local targets
        targets=$(ready_targets)
        [[ -z "$targets" ]] && { log WARN "$(t none_conn)"; return 1; }
        while IFS= read -r target; do
            [[ -z "$target" ]] && continue
            if [[ "$mode" == "off" ]]; then
                scrcpy_screen_off "$target" "$target"
            else
                screen_on "$target"
            fi
        done <<< "$targets"
    else
        if [[ "$mode" == "off" ]]; then
            scrcpy_screen_off "$what" "$what"
        else
            screen_on "$what"
        fi
    fi
}

# ------------------------------------------------------------------------------
# 8) ACTIONS
# ------------------------------------------------------------------------------
wireless_via_mdns() { # usb_serial ident label -> 0 when connected
    # Preferred path on Android 11+: the phone already advertises a TLS
    # wireless-debugging port, so we connect to it and never restart adbd.
    local usb="$1" ident="$2" label="$3" target
    target=$(mdns_target_for_serial "$ident")
    if [[ -z "$target" ]]; then
        if ! wireless_debugging_on "$usb"; then
            log INFO "$(t wireless_on)"
            if ! enable_wireless_debugging "$usb"; then
                # The vendor discarded the write; the user has to flip the
                # toggle by hand. Say so instead of degrading silently.
                log WARN "$(t wireless_denied)"
                return 1
            fi
        fi
        log INFO "$(t await_mdns)"
        target=$(wait_for_mdns_target "$ident") || return 1
    fi
    if connect_target "$ident" "${target%:*}" "${target##*:}"; then
        log OK "$(t via_mdns "$target")"
        cache_put "$ident" "${target%:*}" "${target##*:}" "$label"
        suspend_del "$ident"
        launch_scrcpy "$target" "$label"
        return 0
    fi
    return 1
}

wireless_via_tcpip() { # usb_serial ident label port -> 0 when connected
    # Last resort. `adb tcpip` restarts adbd, which is what switches the
    # Android 11+ wireless-debugging toggle off, so the toggle is restored
    # afterwards if the user had it on.
    local usb="$1" ident="$2" label="$3" port="$4" ips ip out
    local wifi_was_on=false
    wireless_debugging_on "$usb" && wifi_was_on=true
    log WARN "$(t legacy)"
    log INFO "$(t port "$port")"
    log INFO "$(t tcpip)"
    if ! out=$(run_to "$CONNECT_TIMEOUT" adb -s "$usb" tcpip "$port" 2>&1); then
        log WARN "$(t tcpip_fail "${out//$'\n'/ }")"
    fi
    log DEBUG "tcpip: ${out//$'\n'/ }"
    sleep "$TCPIP_SETTLE"

    ips=$(device_ips "$usb")
    if [[ -z "$ips" ]]; then
        log ERR "$(t no_ip)"
        restore_wireless_debugging "$usb" "$wifi_was_on"
        return 1
    fi
    while IFS= read -r ip; do
        [[ -z "$ip" ]] && continue
        if connect_target "$ident" "$ip" "$port"; then
            cache_put "$ident" "$ip" "$port" "$label"
            suspend_del "$ident"
            launch_scrcpy "$ip:$port" "$label"
            restore_wireless_debugging "$usb" "$wifi_was_on"
            return 0
        fi
    done <<< "$ips"
    restore_wireless_debugging "$usb" "$wifi_was_on"
    return 1
}

action_connect() { # main flow over USB devices
    local rows serial state label port ident sdk ok done_n=0
    rows=$(usb_serials)
    [[ -z "$rows" ]] && { log WARN "$(t no_usb)"; return 1; }

    local next_port; next_port=$(next_free_port "$START_PORT")

    while IFS=$'\t' read -r serial state; do
        [[ -z "$serial" ]] && continue
        label=$(device_label "$serial")
        printf '\n%s%s%s\n' "$BOLD" "$(t dev "$serial" "[$label]")" "$NC"

        if [[ "$state" == "unauthorized" ]]; then log ERR "$(t unauth)"; continue; fi
        if [[ "$state" != "device" ]]; then log ERR "$(t offline_usb "$state")"; continue; fi

        ident=$(serial_of_target "$serial")
        [[ -z "$ident" ]] && ident=$(printf '%s' "$serial" | tr '[:lower:]' '[:upper:]')
        sdk=$(device_sdk "$serial")

        ok=false
        if [[ -n "$sdk" ]] && (( sdk >= WIRELESS_SDK )); then
            wireless_via_mdns "$serial" "$ident" "$label" && ok=true
        fi
        if [[ "$ok" != true ]]; then
            port="$next_port"; next_port=$(next_free_port $((port + 1)))
            wireless_via_tcpip "$serial" "$ident" "$label" "$port" && ok=true
        fi

        if [[ "$ok" == true ]]; then
            ((done_n++))
            log INFO "$(t unplug)"
        else
            log ERR "$(t failed_dev "$LOG_FILE")"
        fi
    done <<< "$rows"

    (( done_n > 0 )) && return 0 || return 1
}

known_devices() {
    # One line per device: serial<TAB>target<TAB>label
    # A fresh mDNS advert wins over the saved port, because Android rotates
    # the wireless-debugging port on every reboot and Wi-Fi toggle. Merging
    # on the serial here is what keeps the same phone from being visited
    # twice in one pass.
    { mdns_entries | awk -F'\t' '$1!="" {print $1"\t"$2"\tmDNS\t1"}'
      cache_rows  | awk -F'\t' 'NF>=4 {print toupper($1)"\t"$2":"$3"\t"$4"\t2"}'
    } | sort -t$'\t' -k1,1 -k4,4n \
      | awk -F'\t' '{ key = ($1 != "" ? $1 : $2) }
                    !seen[key]++ { print $1"\t"$2"\t"$3 }'
}

candidate_targets() { # serial target -> one address per line, best first
    # A fresh mDNS advert beats a saved port, because Android rotates the
    # wireless-debugging port on every reboot and Wi-Fi toggle.
    #
    # An mDNS advert also outlives the service it describes, so a refused
    # advert does not mean the phone is gone: a device taken wireless through
    # the legacy path still listens on the fixed port. Every host we know
    # about therefore gets the fixed port tried too before we give up.
    local serial="$1" target="$2" fresh cand host
    fresh=$(mdns_target_for_serial "$serial")
    { for cand in "$fresh" "$target"; do
          [[ -n "$cand" ]] && printf '%s\n' "$cand"
      done
      for cand in "$fresh" "$target"; do
          host="${cand%:*}"
          [[ -n "$host" ]] && printf '%s:%s\n' "$host" "$START_PORT"
      done
    } | awk 'NF && !seen[$0]++'
}

attach_known() { # serial target label -> 0 when connected and verified
    local serial="$1" target="$2" label="$3" cand
    if is_live "$target"; then
        log OK "$(t already "$target [$label]")"
        suspend_del "$serial"
        return 0
    fi
    while IFS= read -r cand; do
        [[ -z "$cand" ]] && continue
        log INFO "$(t recon "$cand" "$label")"
        if connect_target "$serial" "${cand%:*}" "${cand##*:}"; then
            suspend_del "$serial"
            # Now that the device answers, store its real model instead of
            # whatever placeholder the discovery source supplied.
            label=$(resolve_label "$cand" "$label")
            cache_put "$serial" "${cand%:*}" "${cand##*:}" "$label"
            launch_scrcpy "$cand" "$label"
            return 0
        fi
    done <<< "$(candidate_targets "$serial" "$target")"
    return 1
}

known_device_matches() { # want serial target -> 0 when `want` names this phone
    local want="$1" serial="$2" target="$3"
    [[ -z "$want" ]] && return 0
    [[ "$(printf '%s' "$want" | tr '[:lower:]' '[:upper:]')" \
        == "$(printf '%s' "$serial" | tr '[:lower:]' '[:upper:]')" ]] && return 0
    [[ "$want" == "$target" || "$want" == "${target%:*}" ]]
}

action_reconnect() { # [serial|ip|ip:port] - explicit user action
    # Overrides and clears the pause - of the named phone only when one is
    # given, so bringing one phone back never revives another the user paused.
    local want="${1:-}" serial target label rows ok=false
    rows=$(known_devices)
    [[ -z "$rows" ]] && { log WARN "$(t cache_empty)"; return 1; }
    while IFS=$'\t' read -r serial target label; do
        [[ -z "${target:-}" ]] && continue
        known_device_matches "$want" "$serial" "$target" || continue
        attach_known "$serial" "$target" "$label" && ok=true
    done <<< "$rows"
    [[ "$ok" == true ]]
}

action_list() {
    printf '\n%s%s%s\n' "$BOLD" "$(t summary)" "$NC"
    local out
    out=$(adbc devices -l 2>/dev/null | awk 'NR>1 && NF>=2 {print}')
    [[ -z "$out" ]] && { log INFO "$(t none_conn)"; return 0; }
    printf '%s\n' "$out" | sed 's/^/   /'
}

wireless_links_of() { # serial -> every live wireless transport of that phone
    # A phone can hold several at once: an ip:port link and adb's own mDNS
    # link ("adb-SERIAL-xyz._adb-tls-connect._tcp", serial in the name).
    local want t up
    want=$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]')
    [[ -z "$want" ]] && return 0
    while IFS= read -r t; do
        is_net_transport "$t" || continue
        up=$(printf '%s' "$t" | tr '[:lower:]' '[:upper:]')
        if [[ "$up" == "ADB-$want-"* || "$(serial_of_target "$t")" == "$want" ]]; then
            printf '%s\n' "$t"
        fi
    done < <(ready_targets)
}

drop_links() { # serial [extra target] - disconnect every wireless link
    local t
    while IFS= read -r t; do
        [[ -n "$t" ]] && adbc disconnect "$t" >/dev/null 2>&1
    done < <({ wireless_links_of "$1"; [[ -n "${2:-}" ]] && printf '%s\n' "$2"; } \
             | awk 'NF && !seen[$0]++')
}

action_disconnect() { # suspends affected devices until the user reconnects
    # Host-side only. The phone keeps its Wireless-debugging toggle exactly
    # as the user left it: no `adb usb`, no `adb tcpip`, no adbd restart.
    # Every wireless link of the phone goes, not just the one named: with
    # two links up, dropping one used to leave the phone connected.
    local what="${1:-all}" target serial
    if [[ "$what" == "all" ]]; then
        while IFS= read -r target; do
            is_net_transport "$target" || continue
            serial=$(serial_of_target "$target")
            [[ -n "$serial" ]] && suspend_add "$serial"
        done < <(ready_targets)
        adbc disconnect >/dev/null 2>&1
        log OK "$(t disc "all")"
    else
        serial=$(serial_of_target "$what")
        if [[ -n "$serial" ]]; then
            suspend_add "$serial"
            drop_links "$serial" "$what"
        else
            adbc disconnect "$what" >/dev/null 2>&1
        fi
        log OK "$(t disc "$what")"
    fi
}

action_pair() { # Android 11+ wireless debugging
    local target="${1:-}" code="${2:-}" svc
    if [[ -z "$target" ]]; then
        log INFO "$(t pair_scan)"
        svc=$(mdns_rows _adb-tls-pairing._tcp | awk '/_adb-tls-pairing/ {print $NF; exit}')
        [[ -z "$svc" ]] && { log ERR "$(t pair_none)"; return 1; }
        target="$svc"
        log OK "$(t pair_found "$target")"
    fi
    if [[ -z "$code" ]]; then
        printf '   %s' "$(t pair_ask)"; read -r code
    fi
    [[ "$code" =~ ^[0-9]{6}$ ]] || { log ERR "$(t pair_fail)"; return 1; }
    if run_to 25 adb pair "$target" "$code" >>"$LOG_FILE" 2>&1; then
        log OK "$(t pair_ok "$target")"
        pair_connect_host "${target%:*}"
        return
    fi
    log ERR "$(t pair_fail)"; return 1
}

pair_connect_host() { # host - connect, verify and save the phone that paired
    # The connect service runs on a different port than the pairing one and
    # is published a moment later, so give the advert time to appear. Match
    # on the pairing host: another paired phone's advert is not us.
    local host="$1" conn waited=0 ident label
    log INFO "$(t await_mdns)"
    while (( waited < MDNS_WAIT )); do
        conn=$(mdns_connect_for_host "$host")
        [[ -n "${conn:-}" ]] && break
        sleep 2; waited=$(( waited + 2 ))
    done
    [[ -z "${conn:-}" ]] && { log ERR "$(t pair_none)"; return 1; }
    connect_target "" "${conn%:*}" "${conn##*:}" || return 1
    ident=$(serial_of_target "$conn")
    label=$(device_label "$conn")
    if [[ -n "$ident" ]]; then
        # saved like any other phone, so watch and reconnect bring it back;
        # pairing is an explicit "I want this phone", so an earlier pause
        # must not make the watch loop drop it again
        cache_put "$ident" "${conn%:*}" "${conn##*:}" "$label"
        suspend_del "$ident"
    fi
    launch_scrcpy "$conn" "$label"
    return 0
}

qr_pair_payload() { # name password -> what Android's "Pair device with QR
    printf 'WIFI:T:ADB;S:%s;P:%s;;' "$1" "$2"   # code" scanner expects
}

qr_random() { # length -> random [A-Z0-9] string
    local s=""
    while (( ${#s} < $1 )); do
        s+=$(head -c 256 /dev/urandom | LC_ALL=C tr -dc 'A-Z0-9')
    done
    printf '%s' "${s:0:$1}"
}

pairing_service_for_name() { # name [rows] -> ip:port of that pairing advert
    # adb prints "name._adb-tls-pairing._tcp<TAB>ip:port"; some builds put
    # the service type in its own column. Only our name counts: another
    # phone in pairing mode on the same network is not the one scanning.
    local name="${1:-}" rows="${2:-}"
    [[ -z "$name" ]] && return 1
    [[ -n "$rows" ]] || rows=$(mdns_rows _adb-tls-pairing._tcp)
    awk -v n="$name" '
        ($1 == n "._adb-tls-pairing._tcp" ||
         ($1 == n && $2 ~ /^_adb-tls-pairing\./)) && $NF ~ /:[0-9]+$/ {
            print $NF; found = 1; exit }
        END { exit !found }' <<<"$rows"
}

stale_pairing_name() { # our-name rows -> another awm-* pairing advert
    # Our own names start with awm-; a phone advertising one that is not
    # the code on screen is still waiting on a code we showed earlier.
    awk -v n="$1" '
        /_adb-tls-pairing/ {
            split($1, a, "._adb-tls-pairing")
            if (a[1] ~ /^awm-/ && a[1] != n) { print a[1]; found = 1; exit }
        }
        END { exit !found }' <<<"${2:-}"
}

qr_render() { # text -> a scannable QR in the terminal, best tool available
    if command -v qrencode >/dev/null 2>&1; then
        qrencode -t ansiutf8 -m 2 -- "$1" && return 0
    fi
    command -v python3 >/dev/null 2>&1 || return 1
    python3 - "$1" 2>/dev/null <<'PY'
import sys
import qrcode
q = qrcode.QRCode(border=2)
q.add_data(sys.argv[1])
q.make(fit=True)
q.print_ascii(invert=True)
PY
}

action_pair_qr() { # Android 11+: scan from the terminal, nothing to type
    local name pwd svc rows stale="" limit=180 deadline
    name="awm-$(qr_random 6)"
    pwd=$(qr_random 8)
    log INFO "$(t qr_show)"
    if ! qr_render "$(qr_pair_payload "$name" "$pwd")"; then
        log ERR "$(t qr_no_tool)"; return 1
    fi
    log INFO "$(t qr_wait "$limit")"
    deadline=$(( SECONDS + limit ))
    while (( SECONDS < deadline )); do
        rows=$(mdns_rows _adb-tls-pairing._tcp)
        svc=$(pairing_service_for_name "$name" "$rows") && break
        # a phone stuck on "Pairing device..." from an earlier code cannot
        # scan a new one, and nothing on screen says why: say it, once
        if [[ -z "$stale" ]]; then
            stale=$(stale_pairing_name "$name" "$rows") \
                && log WARN "$(t qr_stale "$stale")"
        fi
        sleep 1
    done
    [[ -z "${svc:-}" ]] && { log ERR "$(t qr_timeout)"; return 1; }
    log OK "$(t pair_found "$svc")"
    if run_to 25 adb pair "$svc" "$pwd" >>"$LOG_FILE" 2>&1; then
        log OK "$(t pair_ok "$svc")"
        pair_connect_host "${svc%:*}"
        return
    fi
    log ERR "$(t pair_fail)"; return 1
}

heal_one() { # serial target label - restore one dropped link, quietly
    local serial="$1" target="$2" label="$3" cand
    is_live "$target" && return 0
    # already reachable over another of its own links (adb's mDNS link, a
    # new port): adding a second link would only duplicate the phone
    [[ -n "$(wireless_links_of "$serial")" ]] && return 0
    log WARN "$(t watch_lost "$target")"
    # scrcpy stays on-demand here: popping a mirror window out of a background
    # loop is intrusive.
    while IFS= read -r cand; do
        [[ -z "$cand" ]] && continue
        if connect_target "$serial" "${cand%:*}" "${cand##*:}"; then
            cache_put "$serial" "${cand%:*}" "${cand##*:}" \
                "$(resolve_label "$cand" "$label")"
            return 0
        fi
    done <<< "$(candidate_targets "$serial" "$target")"
    return 1
}

keep_paused_off() { # a phone the user disconnected stays disconnected
    # adb re-attaches a paired phone by itself when it re-advertises (Wi-Fi
    # rejoin, reboot), which used to undo the user's disconnect.
    local serial t
    while IFS= read -r serial; do
        [[ -z "$serial" ]] && continue
        while IFS= read -r t; do
            [[ -z "$t" ]] && continue
            adbc disconnect "$t" >/dev/null 2>&1
            log INFO "$(t kept_off "$serial")"
        done < <(wireless_links_of "$serial")
    done < <(suspended_serials)
}

watch_pass() { # one healing sweep; NEVER reconnects user-suspended devices
    local serial target label
    ( flock -w "$LOCK_WAIT" 9 || exit 0
      keep_paused_off ) 9>"$LOCK_FILE"
    while IFS=$'\t' read -r serial target label; do
        [[ -z "${target:-}" ]] && continue
        is_suspended "$serial" && continue
        # The lock is taken per device, not per pass. A manual command then
        # waits for one device's worth of work at most, instead of for a whole
        # sweep that can outlast the poll interval.
        ( flock -w "$LOCK_WAIT" 9 || exit 0
          heal_one "$serial" "$target" "$label" ) 9>"$LOCK_FILE"
    done <<< "$(known_devices)"
}

action_watch() {
    log INFO "$(t watch "$WATCH_INTERVAL")"
    while true; do
        watch_pass
        sleep "$WATCH_INTERVAL"
    done
}

action_doctor() {
    printf '\n%s%s%s\n' "$BOLD" "$(t doctor)" "$NC"
    local tool
    for tool in adb scrcpy ffplay ss ping timeout jq; do
        if have "$tool"; then log OK "$tool -> $(command -v "$tool")"
        else log WARN "$tool -> missing"; fi
    done
    log INFO "adb: $(adbc version 2>/dev/null | head -1)"
    log INFO "mdns : $(run_to 6 adb mdns check 2>&1 | tr -d '\r' | head -1)"
    have avahi-browse && log INFO "mdns : avahi-browse -> $(command -v avahi-browse) (fallback)"
    log INFO "config: $CONFIG_FILE $( [[ -r $CONFIG_FILE ]] && echo '(loaded)' || echo '(defaults)')"
    log INFO "cache : $CACHE_FILE ($(cache_rows | grep -c . || true) devices)"
    log INFO "known : $(known_devices | grep -c . || true) unique devices"
    log INFO "log   : $LOG_FILE"
    log INFO "video : $(capture_summary)"
    log INFO "lan   : $(ip -o -4 addr show scope global 2>/dev/null | awk '{printf "%s(%s) ", $2, $4}')"
    action_list
}

usage() {
cat <<EOF
${BOLD}ADB Wireless Manager v$VERSION${NC}

Usage: $SCRIPT_NAME [command] [options]

Commands:
  connect            (default) take USB-attached devices wireless and verify
  reconnect, r [t]   reconnect known devices without a cable (mDNS + cache);
                     name one (serial, ip or ip:port) to bring back only it
  pair [host:port] [code]
                     Android 11+ wireless pairing (auto mDNS discovery)
  qr                 pair by scanning a QR code shown in the terminal:
                     pairs, connects and saves the phone in one step
  watch, w           keep known devices connected (healing loop)
  list, l            show current adb devices
  disconnect [t|all] drop wireless links on this machine
  screen-off [t|all] mirror with the physical screen off (laptop only)
  screen-on [t|all]  wake the physical screen, mirroring continues
  input [t] [--otg]  mouse+keyboard only on the phone, no screen (toggle)
  desktop|dex [t] [WxH[/DPI]]
                     separate virtual display (scrcpy 3.0+); Samsung
                     phones run real DeX on it
  dex-hdmi [t]       the complete DeX through an HDMI capture card, driven
                     by this computer's mouse and keyboard (toggle)
  links              each phone's USB and wireless links, and the video link
  update             bring this copy to the newest GitHub release
  doctor             environment + config diagnostics
  help               this screen

Options:
  -p, --port N       start port for the tcpip fallback (default $START_PORT)
  -r, --retries N    attempts per address (default $MAX_RETRIES)
  -s, --scrcpy       force scrcpy launch
  -S, --no-scrcpy    disable scrcpy
      --otg          input mode over USB via AOA (no adb needed)
      --transport M  video link: auto (USB first) | usb | wifi (default $TRANSPORT)
      --no-failover  do not move USB video to Wi-Fi when the cable is pulled
      --notify       also show results and errors as desktop notifications
      --size WxH     virtual display size (default $DESKTOP_SIZE)
      --dpi N        virtual display density (default $DESKTOP_DPI)
      --capture DEV  HDMI capture card for dex-hdmi (default $CAPTURE_DEVICE)
  -v, --verbose      debug output
  -q, --quiet        errors only
      --lang ar|en   force language
      --version

On Android 11 and newer, connect uses the phone's wireless-debugging service
discovered over mDNS. The classic 'adb tcpip' path is only used when that is
unavailable, because it restarts adbd and switches the phone's
Wireless-debugging toggle off.

Config file: $CONFIG_FILE  (KEY=VALUE, e.g. AUTO_SCRCPY=false)
Log file   : $LOG_FILE
EOF
}

# Sourced (tests, other scripts): define everything above, run nothing.
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
    return 0
fi

# ------------------------------------------------------------------------------
# 9) ARG PARSING
# ------------------------------------------------------------------------------
CMD=""
ARGS=()
INPUT_OTG=false
while (($#)); do
    case "$1" in
        connect|reconnect|r|pair|qr|pair-qr|watch|w|list|l|disconnect|doctor|help|screen-off|screen-on|input|desktop|dex|dex-hdmi|hdmi|links|update|__supervise)
            [[ -z "$CMD" ]] && CMD="$1" || ARGS+=("$1") ;;
        -p|--port)      START_PORT="${2:?}"; shift ;;
        -r|--retries)   MAX_RETRIES="${2:?}"; shift ;;
        -s|--scrcpy)    AUTO_SCRCPY=true ;;
        -S|--no-scrcpy) AUTO_SCRCPY=false ;;
        --otg)          INPUT_OTG=true ;;
        --transport)    TRANSPORT="${2:?}"; shift ;;
        --no-failover)  FAILOVER=false ;;
        --notify)       NOTIFY=true ;;
        --size)         DESKTOP_SIZE="${2:?}"; shift ;;
        --dpi)          DESKTOP_DPI="${2:?}"; shift ;;
        --capture)      CAPTURE_DEVICE="${2:?}"; shift ;;
        --)             shift; ARGS+=("$@"); break ;;
        -v|--verbose)   VERBOSE=true ;;
        -q|--quiet)     QUIET=true ;;
        --lang)         LANG_CODE="${2:?}"; shift ;;
        --version)      printf '%s\n' "$VERSION"; exit 0 ;;
        -h|--help)      CMD="help" ;;
        *)              ARGS+=("$1") ;;
    esac
    shift
done
CMD="${CMD:-connect}"
[[ "$CMD" == "help" ]] && { usage; exit 0; }

# ------------------------------------------------------------------------------
# 10) BOOTSTRAP
# ------------------------------------------------------------------------------
init_log "$CMD ${ARGS[*]:-}"
have adb || die "$(t need adb)"
valid_transport_mode "$TRANSPORT" || die "$(t transport_bad "$TRANSPORT")"

# seed a documented config template once (never overwrite user edits)
if [[ ! -e "$CONFIG_FILE" ]]; then
    cat >"$CONFIG_FILE" <<'TPL' 2>/dev/null
# adbconnect config - single source of truth. Uncomment to override.
#START_PORT=5555
#MAX_RETRIES=3
#CONNECT_TIMEOUT=6
#SHELL_TIMEOUT=4
#TCPIP_SETTLE=3
#AUTO_SCRCPY=true
#SCRCPY_ARGS="--video-bit-rate 8M --max-fps 60 --turn-screen-off"
#WATCH_INTERVAL=20
#PREFER_IFACES="wlan,wifi,eth,ap"
#LANG_CODE=auto      # ar | en | auto
#ADBC_INPUT_TARGET=  # device for `input` mode when several are connected
#TRANSPORT=auto      # video link: auto (USB first) | usb | wifi
#FAILOVER=true       # USB video moves to Wi-Fi when the cable is pulled
#DESKTOP_SIZE=1920x1080
#DESKTOP_DPI=160
#CAPTURE_DEVICE=auto # HDMI capture card for dex-hdmi, e.g. /dev/video2
#DEX_PROFILE=true    # DeX-style right click, app hand-back, on-screen keyboard
#LOG_FILE=/tmp/adbconnect.log
TPL
fi

# Mutual exclusion between connecting commands. The watch loop takes the lock
# per pass (see action_watch) rather than for its whole lifetime, so a manual
# `connect` or `reconnect` only ever waits for the current pass to finish
# instead of being refused outright.
case "$CMD" in
    list|l|disconnect|doctor|help|watch|w|screen-off|screen-on|input|desktop|dex|dex-hdmi|hdmi|links|update|__supervise)
        LOCK_REQUIRED=false ;;
    *)                                     LOCK_REQUIRED=true ;;
esac

# start adb server BEFORE taking the lock (a daemonized server would otherwise
# inherit fd 9 and hold the lock forever)
adbc start-server >>"$LOG_FILE" 2>&1

if $LOCK_REQUIRED; then
    exec 9>"$LOCK_FILE"
    if ! flock -w "$LOCK_WAIT" 9 2>/dev/null; then
        die "$(t locked "$LOCK_WAIT")"
    fi
fi

# invoked through `trap cleanup EXIT`, which shellcheck cannot follow
# shellcheck disable=SC2317,SC2329
cleanup() { printf '%s' "$NC"; }
trap cleanup EXIT
trap 'printf "\n"; log WARN "interrupted"; exit 130' INT TERM

if [[ "$QUIET" != true ]]; then
    printf '%s==============================================%s\n' "$BLUE" "$NC"
    printf '%s  %s  v%s%s\n' "$BOLD" "$(t banner)" "$VERSION" "$NC"
    printf '%s==============================================%s\n' "$BLUE" "$NC"
fi

RC=0
case "$CMD" in
    connect)      action_connect || RC=$?; action_list ;;
    reconnect|r)  action_reconnect "${ARGS[0]:-}" || RC=$?; action_list ;;
    pair)         action_pair "${ARGS[0]:-}" "${ARGS[1]:-}" || RC=$? ;;
    qr|pair-qr)   action_pair_qr || RC=$? ;;
    watch|w)      action_watch ;;
    list|l)       action_list ;;
    disconnect)   action_disconnect "${ARGS[0]:-all}" ;;
    screen-off)   action_screen off "${ARGS[0]:-all}" ;;
    screen-on)    action_screen on "${ARGS[0]:-all}" ;;
    input)        action_input "${ARGS[0]:-}" "$INPUT_OTG" ;;
    desktop|dex)  action_desktop "${ARGS[@]+"${ARGS[@]}"}" || RC=$? ;;
    dex-hdmi|hdmi) action_dex_hdmi "${ARGS[@]+"${ARGS[@]}"}" || RC=$? ;;
    links)        action_links || RC=$? ;;
    update)       action_update || RC=$? ;;
    __supervise)  supervise_session "${ARGS[@]+"${ARGS[@]}"}" || RC=$? ;;
    doctor)       action_doctor ;;
    *)            usage; RC=1 ;;
esac

[[ "$QUIET" != true ]] && printf '\n%s%s%s\n' "$DIM" "$(t bye)" "$NC"
exit "$RC"
