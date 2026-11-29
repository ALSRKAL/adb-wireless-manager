# Changelog

Every release is listed here, newest first. The section for a version is
also the text of its GitHub release, so the tray's "What's new" shows it.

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
