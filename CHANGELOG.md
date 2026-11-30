# Changelog

Every release is listed here, newest first. The section for a version is
also the text of its GitHub release, so the tray's "What's new" shows it.

## 15.3.2 - 2026-11-30

### Fixed: QR pairing hung on "Pairing device..." on Debian and Ubuntu

- The phone scanned the code and waited forever, because the computer never
  saw it. Debian's adb (`34.0.4-debian`) is built with a discovery backend
  that needs a daemon nothing installs, so `adb mdns services` lists nothing.
  When adb finds no phone, the tray and the CLI now ask avahi, which every
  desktop already runs. This also brings back automatic discovery of paired
  phones and the connect step after pairing by code.
- The readiness check shows "mDNS: via avahi" instead of "unsupported".
- A phone still on an old "Pairing device..." screen cannot scan a new code.
  The QR window and `adbconnect.sh qr` now say so: tap Cancel on the phone,
  then scan.
- The tray logs every QR step (waiting, phone found, pair, connect), so a
  failure can be traced.
- The tests no longer write into the real log file.

### بالعربية

- إصلاح الاقتران بالـ QR الذي كان يعلق على «جارٍ إقران الجهاز» في ديبيان
  وأوبونتو: adb هناك لا يرى الهواتف على الشبكة، فصار البرنامج يسأل avahi.
- تنبيه واضح إذا كان الهاتف عالقًا على شاشة اقتران قديمة.
- سجلّ لكل خطوة في الاقتران بالـ QR.

## 15.3.1 - 2026-11-30

### Fixed: what the new screenshots showed

- Settings: checkbox labels span the whole row, so long ones are no longer
  cut off ("Reconnect automatically when..."), and the window is wide enough
  for all four tab titles in English.
- Pairing, in Arabic: the readiness checklist reads right-to-left. Each line
  starts with the Latin "[ OK ]", so Qt laid the paragraph out left-to-right.
- About, in Arabic: the install path is no longer mirrored ("home/user/.../").

### QR pairing: one scan, from the tray or the terminal

- New CLI command `adbconnect.sh qr`: draws the pairing QR in the terminal,
  pairs with that exact mDNS advert, connects the same host, verifies and
  saves the phone like a USB connect does.
- The tray lists `Scan a QR code (fastest)` first under `Add a device`.
- Pairing a phone you had disconnected by hand resumes it; before, the watch
  loop dropped it again within seconds (tray and CLI).
- The pairing advert is recognised in both `adb mdns services` layouts.

### Docs

- New README screenshots in English and Arabic (tray menu, pairing, settings,
  About), rendered from the real tray code with fake phones by
  `docs/demo/render_demo.py`. The Arabic README gets its own screenshots.

### ملخص عربي

- خانات الإعدادات تمتد على عرض الصف فلا يُقص نصها، والنافذة أعرض لتظهر
  التبويبات الأربعة كاملة.
- قائمة فحص الجاهزية في نافذة الاقتران تُقرأ من اليمين لليسار بالعربية، ومسار
  التثبيت في نافذة «حول» لم يعد معكوسًا.
- أمر جديد `adbconnect.sh qr` يرسم رمز الاقتران في الطرفية، ويقترن ويتصل
  ويحفظ الهاتف بمسحة واحدة. وفي الأيقونة صار «مسح رمز QR (الأسرع)» أول خيار.
- اقتران هاتف كنت فصلته يدويًا يستأنفه، بدل أن تفصله حلقة المراقبة من جديد.
- صور جديدة للملف التعريفي بالعربية والإنجليزية، تولّدها
  `docs/demo/render_demo.py` من كود الأيقونة الحقيقي بأجهزة وهمية.

## 15.3.0 - 2026-11-30

This release also includes the 15.2.0 tray icon fix and new look, which
were never published separately.

### Pairing: the phone you paired is the phone you get

- QR auto-pairing connected whichever paired phone advertised first. It now
  waits for the connect service of the phone that just paired, verifies the
  link with a real command round-trip, saves its real serial and model (never
  "?"), refreshes the tray, and closes only on success. A crash in the scan
  thread used to leave the dialog on "pairing..." forever; a failure now says
  what adb said, with **Try again**.
- Code pairing had the same wrong-phone pick and closed the dialog before
  pairing even started. It now keeps the dialog open, disables the inputs, and
  shows the real result: connected to X, or the adb reason.
- The CLI `pair` matches the connect advert by the pairing host too.
- The QR scan starts when the **Scan QR** tab is opened (once), with a visible
  countdown and a retry that regenerates the credentials.
- The unusable **Manual QR** tab (`P:<code>@<addr>`, which no phone accepts)
  is gone. The pairing QR is rendered on an integer module grid with the
  spec's 4-module quiet zone, in memory, so cameras read it reliably.

### The tray never freezes and never hides a crash

- The readiness check and **Doctor** run in workers and deliver their results
  through signals; neither blocks the menu on `adb` or `systemctl`.
- Uncaught exceptions in the GUI or any worker thread are written to the log
  with their traceback, while the default stderr output stays.

### Settings, Arabic and first run

- Settings is rebuilt as tabs - General, Connection, Mirror and DeX, HDMI
  capture (Linux) - and exposes every user-facing setting, including
  auto-reconnect, transport, failover, connect timeout, DeX profile and the
  capture card. An invalid virtual-display size blocks saving with an inline
  message; unsafe scrcpy flags get a warning; a changed watch interval offers
  to restart `adbwatch` in a worker.
- Arabic switches the whole app - menus and every dialog - to right-to-left.
- New **Tools → About**: version, install kind, path, tool versions, and links
  to Releases, Changelog and Issues.
- With no devices, the menu offers an enabled **Add a device...** that opens
  the QR pairing tab.

### Windows and the release pipeline

- The Windows CLI disconnects every wireless link of the phone, not just the
  named one, and `watch` keeps paused phones off like the bash loop.
- `install.ps1` adds a Start Menu shortcut; the new `uninstall.ps1` removes
  both shortcuts and stops the tray.
- Dependabot keeps dependency floors instead of raising them
  (`increase-if-necessary`), which would have broken apt's PyQt5 5.15.10.
- The release workflow has a `workflow_dispatch` dry run that builds all three
  binaries as artifacts and never publishes, so action upgrades can be
  validated before a tag.

### ملخص عربي

- يتضمن هذا الإصدار أيضًا إصلاح أيقونة 15.2.0 ومظهرها الجديد، اللذين لم
  يُنشرا منفصلين.
- الاقتران يتصل بالهاتف الذي اقترنته فعلًا: يطابق المضيف، ويتحقق من الاتصال،
  ويحفظ الرقم التسلسلي والطراز الحقيقيين. فشل المسح يعرض السبب وزر إعادة
  المحاولة بدل نافذة معلّقة، والاقتران بالرمز يبقي النافذة مفتوحة حتى النتيجة.
- رمز QR واضح بهوامش المواصفة، وتبويب QR اليدوي غير القابل للاستخدام حُذف.
- فحص الجاهزية و«فحص النظام» يعملان في الخلفية، وأي انهيار في أي خيط يُسجَّل
  مع أثره.
- الإعدادات صارت تبويبات وتضم كل الخيارات، والعربية من اليمين إلى اليسار،
  ومعها نافذة «حول البرنامج» وزر «إضافة جهاز» عند عدم وجود أجهزة.
- سطر أوامر ويندوز يفصل كل اتصالات الهاتف ويحافظ على الموقوف، والمثبّت يضيف
  مدخل قائمة ابدأ مع `uninstall.ps1`، وتحديثات الاعتماديات تحافظ على الحدود
  الدنيا، والإصدار له تشغيل تجريبي دون نشر.

## 15.2.0 - 2026-11-30

### Fixed: the tray icon vanished after an update (Linux)

- The update restart replaced the program inside the same process. The
  same process id re-registered the very same panel name the panel had just
  seen vanish, and GNOME's AppIndicator host dropped it - the tray kept
  running with no icon. Updates now start the new version as a separate
  process and the old one quits.

### A clearer tray

- New panel icon: a phone with a status badge - green with the number of
  connected phones, amber while working, red with none, grey when adb is
  missing. Sharp on high-DPI panels, readable on light and dark ones.
- The menu header sums the state up ("2 connected · 1 paused").
- Every phone has a status dot (connected, waiting, paused, offline) and a
  clear title: name · battery · "USB + Wi-Fi"; a phone on USB whose wireless
  you paused says so and offers "Resume wireless".
- Every menu item has its system icon. The tray now adopts the desktop's
  icon theme when Qt has none (qt5ct without a theme gave no icons at all).
- Offline phones say they are reconnecting automatically.

### إصلاح وتحسين الأيقونة

- إصلاح اختفاء الأيقونة من الشريط بعد التحديث على لينكس: صار التحديث يشغّل
  النسخة الجديدة كعملية مستقلة.
- أيقونة جديدة: هاتف مع شارة حالة (أخضر بعدد الأجهزة المتصلة، كهرماني أثناء
  العمل، أحمر عند عدم وجود أجهزة، رمادي عند غياب adb).
- رأس القائمة يلخّص الحالة، ولكل هاتف نقطة حالة وعنوان واضح (الاسم · البطارية
  · نوع الاتصال)، ولكل عنصر أيقونته من سمة سطح المكتب.

## 15.1.0 - 2026-11-30

### Always reconnects - unless you disconnected it

- **The tray heals by itself** on every system: a dropped wireless link
  comes back within seconds, with no question asked (it used to only offer
  "Reconnect now?"). Retries back off from 5 s to 60 s while a phone is away,
  and you are told when it is lost and when it is back.
- **Your disconnect is respected everywhere.** Disconnecting a phone (tray
  or CLI) now drops every wireless link it has - with two links up, one
  used to stay - and the phone stays off even when adb re-attaches it by
  itself after a Wi-Fi rejoin or a reboot, until you reconnect it.
- Wireless debugging switched off by Android while the cable is in: the tray
  switches it back on and reconnects (never `adb tcpip`).
- `reconnect <serial|ip>` brings back one phone without unpausing the others.
- The watch service restarts after anything (`Restart=always`) and no longer
  takes the adb server down with it on a restart or an update
  (`KillMode=process`) - before, every phone and mirror dropped.
- The tray and the watch service share one lock and never race for a phone;
  a phone already reachable over another of its links is not linked twice.

Verified live: a dropped link came back in 7 s, a killed adb server in 17 s,
a crashed watch service in 10 s with every phone still connected; a phone
disconnected from the tray or the CLI stayed off for 45-60 s and came back
in 1-6 s when reconnected.

### دائمًا يعود الاتصال - إلا إذا فصلته أنت

- الأيقونة تعيد الاتصال بنفسها على كل الأنظمة خلال ثوانٍ دون سؤال، وتخبرك عند
  الانقطاع وعند العودة.
- الفصل من الأيقونة أو سطر الأوامر يقطع كل اتصالات الهاتف اللاسلكية، ويبقى
  مفصولًا حتى لو أعاد adb ربطه بنفسه، إلى أن تعيده أنت.
- `reconnect <serial|ip>` يعيد هاتفًا واحدًا دون إلغاء إيقاف الآخرين.
- خدمة المراقبة تعود بعد أي توقف، ولم تعد تُسقط خادم adb وكل الأجهزة عند
  إعادة تشغيلها أو تحديثها.

## 15.0.1 - 2026-11-30

- Fixed: a phone could appear twice in the tray, once of them offline. adb
  can name a re-advertised wireless link with a space
  (`adb-SERIAL-xyz (2)._adb-tls-connect._tcp`); every device-list parser
  (tray, bash and Windows CLI) split rows on blanks and turned that into a
  second, offline device. Rows are now cut at the state word, so the link is
  recognised as the same phone - which also lets dual transport see it.
- إصلاح: كان الهاتف قد يظهر مرتين في الأيقونة إحداهما «غير متصل»، لأن adb
  يعطي أحيانًا اسم الاتصال اللاسلكي مسافة في وسطه. الآن يُقرأ الاسم كاملًا
  ويُعرَف أنه الهاتف نفسه.

## 15.0.0 - 2026-11-29

### Samsung DeX on the laptop

- **DeX desktop in a window** (`dex`, tray: *DeX desktop (virtual display)*):
  scrcpy 3.0+ creates a separate display and Samsung phones run their own DeX
  on it. Apps opened from the DeX taskbar open as resizable windows, right
  click reaches DeX menus, closing the window hands apps back to the phone.
- **Full DeX through an HDMI capture card** (`dex-hdmi`, tray: *Full DeX via
  HDMI capture*, Linux): title bars, running apps in the taskbar and desks,
  exactly as on a monitor, driven by the laptop's mouse and keyboard, with the
  phone's sound. A webcam is never picked as the capture card.
- Launches are checked, not assumed: scrcpy's own error, a phone whose One UI
  does not start DeX on a virtual display, or a missing window mode are all
  reported.

### Connections

- **Dual transport**: a phone on USB keeps its wireless link. Video goes over
  USB by default (`--transport auto|usb|wifi`), one mirror per physical phone,
  and pulling the cable moves the mirror to Wi-Fi (CLI).
- `links` shows every phone's USB and wireless links and which one carries
  video.
- Fixed: `adb shell` inside a loop swallowed the rest of the device list, so
  some phones were skipped.
- Identity checks fail closed when a phone's serial cannot be read.

### Control

- Input only: the laptop's mouse and keyboard on the phone, no mirror
  (`input`, `input --otg`).
- Low-latency mirror profile (60 fps, short audio buffer, bitrate per link)
  and a UHID keyboard option.

### The app

- **In-app updates**: the tray offers new releases with *Update now*. A git
  clone fast-forwards to the release tag, a release build downloads and checks
  its new binary, then the app restarts itself. `adbconnect.sh update` does
  the same for the command line.
- Tray menu rebuilt in fixed groups: devices (online, waiting, offline),
  connect, apps, tools. Device menus are grouped into screen, control,
  capture and device.
- App-menu entries for the tray and for DeX, results shown as notifications.

### التغييرات بالعربي

- **سامسونج DeX على اللابتوب**: الأمر `dex` يفتح DeX الحقيقي في نافذة، والتطبيقات
  تفتح في نوافذ قابلة لتغيير الحجم. والأمر `dex-hdmi` يعطي DeX الكامل عبر بطاقة
  التقاط HDMI (أزرار النوافذ، التطبيقات المفتوحة في شريط المهام، تعدد أسطح المكتب)
  مع ماوس وكيبورد وصوت اللابتوب.
- **نقل مزدوج**: USB واللاسلكي معًا، والفيديو عبر USB، وسحب الكابل ينقل العرض إلى
  اللاسلكي تلقائيًا.
- **تحديثات من داخل التطبيق**: الأيقونة تعرض الإصدار الجديد بزر «تحديث الآن»
  وتعيد تشغيل نفسها، والأمر `adbconnect.sh update` لسطر الأوامر.
- قائمة الأيقونة مرتبة في مجموعات ثابتة، ومدخلات في قائمة التطبيقات، وإصلاح تخطي
  بعض الأجهزة أثناء الاتصال.

## 14.0.1 - 2026-08-29

Recovery from stale mDNS adverts; the wireless toggle is no longer reported
as restored when the phone kept it off. See the GitHub release for earlier
versions.
